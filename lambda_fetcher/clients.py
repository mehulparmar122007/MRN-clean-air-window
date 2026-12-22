"""Resilient HTTP clients for OpenAQ v3 and Open-Meteo APIs (pure stdlib)."""

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

OPENAQ_BASE = "https://api.openaq.org/v3"
OPENMETEO_WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
OPENMETEO_AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"

DEFAULT_TIMEOUT_SEC = 8
MAX_RETRIES = 3
SUPPORTED_PARAMETERS = {"pm25", "pm10", "no2", "o3", "so2", "co"}
PM25_PARAMETER_ID = 2  # OpenAQ parameter id for PM2.5


def fetch_json(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    retries: int = MAX_RETRIES,
) -> Dict[str, Any]:
    """GET JSON with timeout and exponential backoff on HTTP 429 / 5xx / network errors."""
    retries = max(1, int(retries))
    req_headers = {"Accept": "application/json", "User-Agent": "clear-air-window/1.0"}
    if headers:
        req_headers.update(headers)

    last_exc: Optional[Exception] = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=req_headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            if retry_after and retry_after.isdigit():
                delay = min(float(retry_after), 10.0)
            else:
                delay = (2 ** attempt) + random.uniform(0.1, 0.5)
            time.sleep(delay)
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = exc
            if attempt == retries - 1:
                raise
            time.sleep((2 ** attempt) + random.uniform(0.1, 0.5))

    raise RuntimeError(f"Failed to fetch {url}: {last_exc}")


def fetch_openaq_locations(
    lat: float,
    lon: float,
    api_key: str,
    radius_m: int = 25000,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    retries: int = MAX_RETRIES,
    parameters_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Fetch OpenAQ v3 locations within radius_m (<= 25000) of (lat, lon)."""
    query: Dict[str, Any] = {
        "coordinates": f"{lat:.4f},{lon:.4f}",
        "radius": min(int(radius_m), 25000),
        "limit": 100,
    }
    if parameters_id:
        query["parameters_id"] = parameters_id
    params = urllib.parse.urlencode(query)
    url = f"{OPENAQ_BASE}/locations?{params}"
    payload = fetch_json(url, headers={"X-API-Key": api_key}, timeout=timeout, retries=retries)
    return payload.get("results", [])


def fetch_openaq_locations_bbox(
    bbox: Tuple[float, float, float, float],
    api_key: str,
    parameters_id: Optional[int] = PM25_PARAMETER_ID,
    limit: int = 1000,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    retries: int = MAX_RETRIES,
) -> List[Dict[str, Any]]:
    """Fetch OpenAQ v3 locations inside bbox=(min_lon, min_lat, max_lon, max_lat).

    Unlike `radius` (hard limit 25 km), a bounding box can cover hundreds of km, which lets us
    widen the search when no station is nearby. Filtering to PM2.5 on the server stops
    stations that only measure other gases from crowding out useful ones.
    """
    base = {"bbox": ",".join(f"{v:.4f}" for v in bbox), "limit": int(limit)}
    attempts = [dict(base, parameters_id=parameters_id)] if parameters_id else []
    attempts.append(base)  # fallback without the parameter filter if the API rejects it
    last_exc: Optional[Exception] = None
    for params in attempts:
        url = f"{OPENAQ_BASE}/locations?{urllib.parse.urlencode(params)}"
        try:
            payload = fetch_json(url, headers={"X-API-Key": api_key}, timeout=timeout, retries=retries)
            return payload.get("results", [])
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in (400, 422):
                raise
    raise last_exc if last_exc else RuntimeError("OpenAQ bbox search failed")


def fetch_openaq_latest(
    location_id: int,
    api_key: str,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    retries: int = MAX_RETRIES,
) -> List[Dict[str, Any]]:
    """Fetch latest sensor readings for an OpenAQ location ID."""
    url = f"{OPENAQ_BASE}/locations/{int(location_id)}/latest"
    payload = fetch_json(url, headers={"X-API-Key": api_key}, timeout=timeout, retries=retries)
    return payload.get("results", [])


def _normalize_value_to_cpcb_units(
    param_name: str,
    value: float,
    units: str,
) -> Optional[float]:
    """Normalize OpenAQ sensor units to CPCB units (mg/m3 for CO, ug/m3 for others)."""
    # OpenAQ spells micro as U+00B5 (µ) but other feeds use U+03BC (μ); treat both as "u".
    unit_clean = (
        (units or "").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u").replace("\u00b3", "3")
    )
    if param_name == "co":
        if unit_clean == "mg/m3":
            return value
        if unit_clean == "ug/m3":
            return value / 1000.0
        return None
    if unit_clean in ("ug/m3", ""):
        return value
    return None


def extract_station_pollutants(
    location_meta: Dict[str, Any],
    latest_rows: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Combine station metadata + latest sensor rows into a clean pollutant dict."""
    sensor_map: Dict[int, Dict[str, str]] = {}
    for sensor in location_meta.get("sensors", []):
        sid = sensor.get("id")
        param = sensor.get("parameter") or {}
        pname = (param.get("name") or "").lower()
        if sid is not None and pname in SUPPORTED_PARAMETERS:
            sensor_map[int(sid)] = {
                "name": pname,
                "units": param.get("units") or "",
            }

    pollutants: Dict[str, float] = {}
    latest_utc: Optional[str] = None
    pm_utc: Optional[str] = None

    for row in latest_rows:
        sid = row.get("sensorsId")
        val = row.get("value")
        dt_utc = (row.get("datetime") or {}).get("utc")
        if sid is None or val is None or not dt_utc:
            continue
        meta = sensor_map.get(int(sid))
        if not meta:
            continue
        normalized = _normalize_value_to_cpcb_units(meta["name"], float(val), meta["units"])
        if normalized is None:
            continue
        pollutants[meta["name"]] = normalized
        if latest_utc is None or dt_utc > latest_utc:
            latest_utc = dt_utc
        if meta["name"] in ("pm25", "pm10") and (pm_utc is None or dt_utc > pm_utc):
            pm_utc = dt_utc

    reported_at = pm_utc or latest_utc
    if not pollutants or not reported_at:
        return None

    coords = location_meta.get("coordinates") or {}
    lat = coords.get("latitude")
    lon = coords.get("longitude")
    if lat is None or lon is None:
        return None

    return {
        "station_id": str(location_meta["id"]),
        "station_name": location_meta.get("name") or f"Station {location_meta['id']}",
        "lat": float(lat),
        "lon": float(lon),
        "reported_at": reported_at,
        "pollutants": pollutants,
    }


def _to_iso_utc(hour_str: str) -> str:
    return hour_str if hour_str.endswith("Z") else f"{hour_str}:00Z"


def fetch_openmeteo_hourly(
    lat: float,
    lon: float,
    forecast_days: int = 3,
) -> List[Dict[str, Any]]:
    """Fetch and merge hourly weather + modelled PM2.5/PM10 from Open-Meteo (UTC)."""
    common = {"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "forecast_days": forecast_days, "timezone": "UTC"}
    weather_url = f"{OPENMETEO_WEATHER_URL}?{urllib.parse.urlencode({**common, 'hourly': 'temperature_2m,wind_speed_10m,relative_humidity_2m'})}"
    aq_url = f"{OPENMETEO_AQ_URL}?{urllib.parse.urlencode({**common, 'hourly': 'pm2_5,pm10'})}"

    weather = fetch_json(weather_url).get("hourly", {})
    aq = fetch_json(aq_url).get("hourly", {})

    aq_by_hour: Dict[str, Dict[str, Optional[float]]] = {}
    aq_times = aq.get("time", [])
    aq_pm25 = aq.get("pm2_5", [])
    aq_pm10 = aq.get("pm10", [])
    for idx, t_str in enumerate(aq_times):
        aq_by_hour[t_str] = {
            "model_pm25": aq_pm25[idx] if idx < len(aq_pm25) else None,
            "model_pm10": aq_pm10[idx] if idx < len(aq_pm10) else None,
        }

    merged: List[Dict[str, Any]] = []
    w_times = weather.get("time", [])
    temps = weather.get("temperature_2m", [])
    winds = weather.get("wind_speed_10m", [])
    hums = weather.get("relative_humidity_2m", [])

    for idx, t_str in enumerate(w_times):
        aq_row = aq_by_hour.get(t_str, {})
        pm25 = aq_row.get("model_pm25")
        if pm25 is None:
            continue
        merged.append(
            {
                "forecast_hour": _to_iso_utc(t_str),
                "model_pm25": float(pm25),
                "model_pm10": float(aq_row["model_pm10"]) if aq_row.get("model_pm10") is not None else None,
                "temp_c": float(temps[idx]) if idx < len(temps) and temps[idx] is not None else None,
                "wind_kmh": float(winds[idx]) if idx < len(winds) and winds[idx] is not None else None,
                "humidity_pct": float(hums[idx]) if idx < len(hums) and hums[idx] is not None else None,
            }
        )
    return merged
