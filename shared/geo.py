"""Geographic distance and DynamoDB geo-bucket helpers (pure Python)."""

import math
from typing import List, Tuple

EARTH_RADIUS_KM = 6371.0088
GRID_STEP_DEG = 0.25  # ~27.7 km latitude step; 3x3 neighborhood covers >20 km radius


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return great-circle distance in kilometers between two coordinates."""
    coordinates = (lat1, lon1, lat2, lon2)

    #Added edge case checking
    if not all(math.isfinite(float(x)) for x in coordinates):
        raise ValueError("Coordinates must be finite numbers.")

    if not (-90 <= lat1 <= 90 and -90 <= lat2 <= 90):
        raise ValueError("Latitude must be between -90 and 90.")

    if not (-180 <= lon1 <= 180 and -180 <= lon2 <= 180):
        raise ValueError("Longitude must be between -180 and 180.")

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)

    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2)
        * math.sin(d_lambda / 2) ** 2
    )

    a = max(0.0, min(1.0, a))

    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return round(EARTH_RADIUS_KM * c, 2)


def forecast_cell_id(lat: float, lon: float) -> str:
    """Stable forecast cache key from coordinates rounded to 2 decimals (~1 km).

    Used instead of a caller-chosen ground_id so nobody can overwrite another user's
    forecast, and so nearby grounds share one cached forecast.
    """
    return f"cell-{round(float(lat), 2):.2f}_{round(float(lon), 2):.2f}"


def _cell_indices(lat: float, lon: float) -> Tuple[int, int]:
    return math.floor(lat / GRID_STEP_DEG), math.floor(lon / GRID_STEP_DEG)


def geo_bucket(lat: float, lon: float) -> str:
    """Return 0.25-degree grid cell key for fast DynamoDB station lookups."""
    lat_idx, lon_idx = _cell_indices(lat, lon)
    return f"{lat_idx * GRID_STEP_DEG:.2f}_{lon_idx * GRID_STEP_DEG:.2f}"


def neighbor_geo_buckets(lat: float, lon: float) -> List[str]:
    """Return the 3x3 neighboring geo_bucket keys, center cell (0, 0) first."""
    lat_idx, lon_idx = _cell_indices(lat, lon)
    offsets = sorted(
        [(d_lat, d_lon) for d_lat in (-1, 0, 1) for d_lon in (-1, 0, 1)],
        key=lambda pair: abs(pair[0]) + abs(pair[1]),
    )
    buckets: List[str] = []
    for d_lat, d_lon in offsets:
        b_lat = (lat_idx + d_lat) * GRID_STEP_DEG
        b_lon = (lon_idx + d_lon) * GRID_STEP_DEG
        buckets.append(f"{b_lat:.2f}_{b_lon:.2f}")
    return buckets
