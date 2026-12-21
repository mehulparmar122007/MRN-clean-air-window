"""Trust scoring for comparing nearby/fresh vs distant/stale air readings."""

import math
from typing import Dict, Optional

DISTANCE_SCALE_KM = 6.0
AGE_SCALE_HOURS = 3.0
MAX_DISTANCE_KM = 500
MAX_AGE_HOURS = 12.0


def station_trust_weight(distance_km: float, age_minutes: float) -> float:
    """Compute continuous trust weight w in [0, 1] using exponential decay."""
    if distance_km < 0 or age_minutes < 0:
        raise ValueError("Distance and age must be non-negative.")
    age_hours = age_minutes / 60.0
    if distance_km > MAX_DISTANCE_KM or age_hours > MAX_AGE_HOURS:
        return 0.0
    return round(
        math.exp(-distance_km / DISTANCE_SCALE_KM) * math.exp(-age_hours / AGE_SCALE_HOURS),
        4,
    )


def evaluate_trust(
    distance_km: Optional[float],
    age_minutes: Optional[float],
) -> Dict[str, object]:
    """Return trust tier ('High', 'Medium', 'Low', 'Model Only'), weight, and reason."""
    if distance_km is None or age_minutes is None:
        return {
            "trust": "Model Only",
            "weight": 0.0,
            "reason": "No active monitoring station within 20 km; using uncalibrated weather-air model.",
        }

    weight = station_trust_weight(distance_km, age_minutes)
    age_hours = age_minutes / 60.0

    if distance_km <= 3.0 and age_minutes <= 60:
        return {
            "trust": "High",
            "weight": weight,
            "reason": f"Station {distance_km:.1f} km away, reported {round(age_minutes)} min ago.",
        }
    if distance_km <= 8.0 and age_minutes <= 180:
        return {
            "trust": "Medium",
            "weight": weight,
            "reason": f"Station {distance_km:.1f} km away, reported {age_hours:.1f} hours ago.",
        }
    return {
        "trust": "Low",
        "weight": weight,
        "reason": (
            f"Rough estimate: station is {distance_km:.1f} km away and "
            f"reported {age_hours:.1f} hours ago."
        ),
    }
