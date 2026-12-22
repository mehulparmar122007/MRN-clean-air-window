"""Trust scoring for comparing nearby/fresh vs distant/stale air readings."""

import math
from typing import Dict, Optional

DISTANCE_SCALE_KM = 6.0
AGE_SCALE_HOURS = 3.0
MAX_DISTANCE_KM = 500
MAX_AGE_HOURS = 12.0
# Beyond this a station is only a "distant reference": shown to the user, but far too
# remote to meaningfully correct the weather-model forecast.
NEAR_RADIUS_KM = 25.0


def station_trust_weight(distance_km: float, age_minutes: float) -> float:
    """Compute continuous trust weight w in [0, 1] using exponential decay.

    The weight is rounded to 6 decimals (not 4) so a real but distant station is
    never rounded down to exactly 0 and mistaken for a stale one.
    """
    if distance_km < 0 or age_minutes < 0:
        raise ValueError("Distance and age must be non-negative.")
    age_hours = age_minutes / 60.0
    if distance_km > MAX_DISTANCE_KM or age_hours > MAX_AGE_HOURS:
        return 0.0
    return round(
        math.exp(-distance_km / DISTANCE_SCALE_KM) * math.exp(-age_hours / AGE_SCALE_HOURS),
        6,
    )


def _age_text(age_minutes: float) -> str:
    if age_minutes < 90:
        return f"{round(age_minutes)} min ago"
    return f"{age_minutes / 60.0:.1f} hours ago"


def evaluate_trust(
    distance_km: Optional[float],
    age_minutes: Optional[float],
    searched_km: Optional[float] = None,
) -> Dict[str, object]:
    """Return trust tier ('High', 'Medium', 'Low', 'Model Only'), weight, and reason."""
    if distance_km is None or age_minutes is None:
        where = f"within {searched_km:g} km" if searched_km else "nearby"
        return {
            "trust": "Model Only",
            "weight": 0.0,
            "reason": f"No reporting PM2.5 monitoring station found {where}; showing the uncalibrated weather-air model estimate.",
        }

    weight = station_trust_weight(distance_km, age_minutes)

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
            "reason": f"Station {distance_km:.1f} km away, reported {age_minutes / 60.0:.1f} hours ago.",
        }
    if distance_km > NEAR_RADIUS_KM:
        return {
            "trust": "Low",
            "weight": weight,
            "reason": (
                f"Distant reference: nearest reporting station is {distance_km:.0f} km away "
                f"(reported {_age_text(age_minutes)}). Shown so you can see regional air quality; "
                "too far to correct the forecast reliably."
            ),
        }
    return {
        "trust": "Low",
        "weight": weight,
        "reason": (
            f"Rough estimate: station is {distance_km:.1f} km away and "
            f"reported {age_minutes / 60.0:.1f} hours ago."
        ),
    }
