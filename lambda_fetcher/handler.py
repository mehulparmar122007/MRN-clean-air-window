"""EventBridge-triggered Lambda to ingest OpenAQ readings & Open-Meteo forecasts."""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

try:
    from lambda_fetcher.clients import (
        extract_station_pollutants,
        fetch_openaq_latest,
        fetch_openaq_locations,
        fetch_openmeteo_hourly,
    )
    from lambda_fetcher.storage import (
        load_grounds,
        save_forecasts,
        save_station_and_reading,
    )
except ImportError:
    from clients import (
        extract_station_pollutants,
        fetch_openaq_latest,
        fetch_openaq_locations,
        fetch_openmeteo_hourly,
    )
    from storage import (
        load_grounds,
        save_forecasts,
        save_station_and_reading,
    )

from shared import compute_cpcb_aqi, geo_bucket, haversine_km

CLUSTER_REUSE_KM = 5.0


def _cluster_search_centers(grounds: List[Dict[str, Any]]) -> List[Dict[str, float]]:
    """Reduce redundant OpenAQ /locations calls when grounds are within 5 km of each other."""
    centers: List[Dict[str, float]] = []
    for g in grounds:
        if any(haversine_km(g["lat"], g["lon"], c["lat"], c["lon"]) <= CLUSTER_REUSE_KM for c in centers):
            continue
        centers.append({"lat": g["lat"], "lon": g["lon"]})
    return centers


def _collect_station_readings(
    grounds: List[Dict[str, Any]],
    api_key: str,
    fetched_at: str,
    errors: List[str],
) -> List[Dict[str, Any]]:
    """Discover unique stations around grounds, fetch latest readings, and compute CPCB AQI."""
    if not api_key:
        errors.append("OPENAQ_API_KEY is not set; skipping OpenAQ ingestion.")
        return []

    unique_locations: Dict[int, Dict[str, Any]] = {}
    for center in _cluster_search_centers(grounds):
        try:
            for loc in fetch_openaq_locations(center["lat"], center["lon"], api_key, radius_m=25000):
                loc_id = loc.get("id")
                if loc_id is not None:
                    unique_locations[int(loc_id)] = loc
        except Exception as exc:
            errors.append(f"OpenAQ locations failed for ({center['lat']}, {center['lon']}): {exc}")

    records: List[Dict[str, Any]] = []
    for loc_id, loc_meta in unique_locations.items():
        try:
            latest_rows = fetch_openaq_latest(loc_id, api_key)
            parsed = extract_station_pollutants(loc_meta, latest_rows)
            if not parsed:
                continue
            aqi_info = compute_cpcb_aqi(parsed["pollutants"])
            records.append(
                {
                    **parsed,
                    "geo_bucket": geo_bucket(parsed["lat"], parsed["lon"]),
                    "aqi": aqi_info["aqi"],
                    "aqi_category": aqi_info["category"],
                    "dominant_pollutant": aqi_info["dominant_pollutant"],
                    "meets_cpcb_3_pollutant_rule": aqi_info["meets_cpcb_3_pollutant_rule"],
                    "aqi_basis": aqi_info["aqi_basis"],
                    "fetched_at": fetched_at,
                }
            )
        except Exception as exc:
            errors.append(f"OpenAQ latest failed for station {loc_id}: {exc}")

    return records


def run_ingestion(dry_run: bool = False) -> Dict[str, Any]:
    """Run full ingestion pipeline; when dry_run=True, skips DynamoDB writes and returns preview."""
    fetched_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    errors: List[str] = []
    grounds = load_grounds(dry_run=dry_run)

    if not grounds:
        return {"fetched_at": fetched_at, "grounds_count": 0, "stations_saved": 0, "forecasts_saved": 0, "errors": errors}

    api_key = os.environ.get("OPENAQ_API_KEY", "").strip()
    station_records = _collect_station_readings(grounds, api_key, fetched_at, errors)

    stations_saved = 0
    if not dry_run:
        for rec in station_records:
            try:
                save_station_and_reading(rec)
                stations_saved += 1
            except Exception as exc:
                errors.append(f"DynamoDB station write failed for {rec['station_id']}: {exc}")

    forecasts_saved = 0
    forecast_previews: List[Dict[str, Any]] = []
    for ground in grounds:
        try:
            hourly_rows = fetch_openmeteo_hourly(ground["lat"], ground["lon"], forecast_days=3)
            if dry_run:
                forecast_previews.append(
                    {
                        "ground_id": ground["ground_id"],
                        "hours_count": len(hourly_rows),
                        "sample_hour": hourly_rows[0] if hourly_rows else None,
                    }
                )
            else:
                forecasts_saved += save_forecasts(ground["ground_id"], hourly_rows)
        except Exception as exc:
            errors.append(f"Forecast failed for {ground['ground_id']}: {exc}")

    result: Dict[str, Any] = {
        "dry_run": dry_run,
        "fetched_at": fetched_at,
        "grounds_count": len(grounds),
        "stations_discovered": len(station_records),
        "stations_saved": stations_saved,
        "forecasts_saved": forecasts_saved,
        "errors": errors,
    }
    if dry_run:
        result["stations_preview"] = station_records
        result["forecasts_preview"] = forecast_previews
    return result


def lambda_handler(event, context):
    """Entrypoint triggered hourly by Amazon EventBridge."""
    dry_run = bool((event or {}).get("dry_run", False)) or os.environ.get("DRY_RUN") == "1"
    summary = run_ingestion(dry_run=dry_run)
    return {"statusCode": 200, "body": json.dumps(summary)}


def _load_local_env() -> None:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


if __name__ == "__main__":
    if "--dry-run" in sys.argv:
        os.environ["DRY_RUN"] = "1"
    _load_local_env()
    out = run_ingestion(dry_run=os.environ.get("DRY_RUN") == "1")
    print(json.dumps(out, indent=2))
