"""Pure helpers for finding OpenAQ stations around a point (bounding box + candidate ranking)."""

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .geo import haversine_km

KM_PER_DEG_LAT = 111.32
MAX_CANDIDATE_AGE_HOURS = 12.0


def bbox_for_radius(lat: float, lon: float, radius_km: float) -> Tuple[float, float, float, float]:
    """Return (min_lon, min_lat, max_lon, max_lat) covering radius_km around a point."""
    d_lat = radius_km / KM_PER_DEG_LAT
    cos_lat = max(0.05, math.cos(math.radians(lat)))
    d_lon = radius_km / (KM_PER_DEG_LAT * cos_lat)
    return (
        max(-180.0, lon - d_lon),
        max(-90.0, lat - d_lat),
        min(180.0, lon + d_lon),
        min(90.0, lat + d_lat),
    )


def _parse_iso(value: Any) -> Optional[datetime]:
    if isinstance(value, dict):
        value = value.get("utc")
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def has_pm25_sensor(location: Dict[str, Any]) -> bool:
    for sensor in location.get("sensors") or []:
        name = ((sensor.get("parameter") or {}).get("name") or "").lower()
        if name == "pm25":
            return True
    return False


def select_station_candidates(
    locations: List[Dict[str, Any]],
    lat: float,
    lon: float,
    radius_km: float,
    now_utc: datetime,
    max_age_hours: float = MAX_CANDIDATE_AGE_HOURS,
) -> List[Dict[str, Any]]:
    """Rank OpenAQ locations: PM2.5-capable, inside radius_km, nearest first.

    Each item: {"id", "location", "distance_km", "fresh"} where fresh is True/False when
    OpenAQ tells us when the station last reported (datetimeLast), else None (unknown).
    """
    out: List[Dict[str, Any]] = []
    for loc in locations or []:
        loc_id = loc.get("id")
        coords = loc.get("coordinates") or {}
        c_lat, c_lon = coords.get("latitude"), coords.get("longitude")
        if loc_id is None or c_lat is None or c_lon is None or not has_pm25_sensor(loc):
            continue
        try:
            distance = haversine_km(lat, lon, float(c_lat), float(c_lon))
        except (ValueError, TypeError):
            continue
        if distance > radius_km:
            continue
        last = _parse_iso(loc.get("datetimeLast"))
        fresh = None if last is None else (now_utc - last).total_seconds() <= max_age_hours * 3600
        out.append({"id": int(loc_id), "location": loc, "distance_km": distance, "fresh": fresh})
    out.sort(key=lambda c: c["distance_km"])
    return out
