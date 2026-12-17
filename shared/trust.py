"""Trust scoring for comparing nearby/fresh vs distant/stale air readings."""

from typing import Dict


def evaluate_trust(distance_km: float, age_minutes: float) -> Dict[str, object]:
    """Return trust tier ('High', 'Medium', 'Low'), weight (0..1), and reason."""
    if distance_km <= 3.0 and age_minutes <= 60:
        return {
            "trust": "High",
            "weight": 1.0,
            "reason": "Station within 3 km and reported under 1 hour ago",
        }
    if distance_km <= 8.0 and age_minutes <= 180:
        return {
            "trust": "Medium",
            "weight": 0.5,
            "reason": (
                f"Station is {distance_km:.1f} km away and reported "
                f"{round(age_minutes / 60, 1)} hours ago"
            ),
        }
    return {
        "trust": "Low",
        "weight": 0.15,
        "reason": (
            f"Rough estimate: station is {distance_km:.1f} km away and "
            f"reported {round(age_minutes / 60, 1)} hours ago"
        ),
    }
