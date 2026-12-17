"""Indian CPCB multi-pollutant AQI & outdoor cricket safety guidance (pure Python)."""

from typing import Dict, Optional, Tuple

# Breakpoints: (c_low, c_high, i_low, i_high, category)
# Units: CO in mg/m3; PM2.5, PM10, NO2, O3, SO2 in ug/m3
CPCB_BREAKPOINTS = {
    "pm25": [
        (0.0, 30.0, 0, 50, "Good"),
        (30.0, 60.0, 51, 100, "Satisfactory"),
        (60.0, 90.0, 101, 200, "Moderate"),
        (90.0, 120.0, 201, 300, "Poor"),
        (120.0, 250.0, 301, 400, "Very Poor"),
        (250.0, 380.0, 401, 500, "Severe"),
    ],
    "pm10": [
        (0.0, 50.0, 0, 50, "Good"),
        (50.0, 100.0, 51, 100, "Satisfactory"),
        (100.0, 250.0, 101, 200, "Moderate"),
        (250.0, 350.0, 201, 300, "Poor"),
        (350.0, 430.0, 301, 400, "Very Poor"),
        (430.0, 550.0, 401, 500, "Severe"),
    ],
    "no2": [
        (0.0, 40.0, 0, 50, "Good"),
        (40.0, 80.0, 51, 100, "Satisfactory"),
        (80.0, 180.0, 101, 200, "Moderate"),
        (180.0, 280.0, 201, 300, "Poor"),
        (280.0, 400.0, 301, 400, "Very Poor"),
        (400.0, 550.0, 401, 500, "Severe"),
    ],
    "o3": [
        (0.0, 50.0, 0, 50, "Good"),
        (50.0, 100.0, 51, 100, "Satisfactory"),
        (100.0, 168.0, 101, 200, "Moderate"),
        (168.0, 208.0, 201, 300, "Poor"),
        (208.0, 748.0, 301, 400, "Very Poor"),
        (748.0, 1000.0, 401, 500, "Severe"),
    ],
    "so2": [
        (0.0, 40.0, 0, 50, "Good"),
        (40.0, 80.0, 51, 100, "Satisfactory"),
        (80.0, 380.0, 101, 200, "Moderate"),
        (380.0, 800.0, 201, 300, "Poor"),
        (800.0, 1600.0, 301, 400, "Very Poor"),
        (1600.0, 2100.0, 401, 500, "Severe"),
    ],
    "co": [
        (0.0, 1.0, 0, 50, "Good"),
        (1.0, 2.0, 51, 100, "Satisfactory"),
        (2.0, 10.0, 101, 200, "Moderate"),
        (10.0, 17.0, 201, 300, "Poor"),
        (17.0, 34.0, 301, 400, "Very Poor"),
        (34.0, 50.0, 401, 500, "Severe"),
    ],
}

# Reasonable sensor sanity bounds to reject hardware glitches
MAX_VALID_CONCENTRATION = {
    "pm25": 1500.0,
    "pm10": 2500.0,
    "no2": 2000.0,
    "o3": 2000.0,
    "so2": 3000.0,
    "co": 100.0,
}


def pollutant_sub_index(pollutant: str, value: float) -> Tuple[int, str]:
    """Compute Indian CPCB sub-index and category for a single pollutant."""
    key = pollutant.lower()
    if key not in CPCB_BREAKPOINTS:
        raise ValueError(f"Unsupported pollutant: {pollutant}")
    if value < 0 or value > MAX_VALID_CONCENTRATION[key]:
        raise ValueError(f"Out-of-range {key} reading: {value}")

    for c_low, c_high, i_low, i_high, category in CPCB_BREAKPOINTS[key]:
        if value <= c_high:
            aqi = ((i_high - i_low) / (c_high - c_low)) * (value - c_low) + i_low
            return round(aqi), category

    return 500, "Severe"


def pm25_to_cpcb_aqi(pm25: float) -> Tuple[int, str]:
    """Convert PM2.5 concentration (ug/m3) to Indian CPCB AQI and category."""
    return pollutant_sub_index("pm25", pm25)


def sports_advisory(aqi: int) -> Dict[str, str]:
    """Return cricket-specific outdoor exertion guidance aligned with CPCB AQI."""
    if aqi <= 50:
        return {
            "level": "Green",
            "guidance": "Safe for full-intensity match play, sprinting, and long bowling spells.",
        }
    if aqi <= 100:
        return {
            "level": "Green-Yellow",
            "guidance": "Safe for normal practice; players with asthma should keep inhalers handy.",
        }
    if aqi <= 200:
        return {
            "level": "Amber",
            "guidance": "Moderate risk: shorten high-intensity fielding/sprint drills and schedule water breaks.",
        }
    if aqi <= 300:
        return {
            "level": "Orange",
            "guidance": "Poor air: avoid heavy aerobic exertion; limit to light skill/net sessions or reschedule.",
        }
    if aqi <= 400:
        return {
            "level": "Red",
            "guidance": "Very Poor: cancel outdoor vigorous practice; move to indoor nets or tactical review.",
        }
    return {
        "level": "Maroon",
        "guidance": "Severe air emergency: cancel all outdoor practice immediately.",
    }


def compute_cpcb_aqi(pollutants: Dict[str, Optional[float]]) -> Dict[str, object]:
    """Compute overall AQI as the worst valid sub-index across available pollutants."""
    sub_indices: Dict[str, int] = {}
    categories: Dict[str, str] = {}

    for name, raw_val in pollutants.items():
        key = name.lower()
        if raw_val is None or key not in CPCB_BREAKPOINTS:
            continue
        try:
            sub_aqi, cat = pollutant_sub_index(key, float(raw_val))
            sub_indices[key] = sub_aqi
            categories[key] = cat
        except ValueError:
            continue

    if not sub_indices:
        raise ValueError("No valid pollutant readings provided.")

    dominant = max(sub_indices, key=lambda k: sub_indices[k])
    overall_aqi = sub_indices[dominant]
    category = categories[dominant]
    advisory = sports_advisory(overall_aqi)
    meets_3_rule = len(sub_indices) >= 3 and ("pm25" in sub_indices or "pm10" in sub_indices)
    if meets_3_rule:
        aqi_basis = "Multi-Pollutant Latest Sub-Index (CPCB Breakpoints)"
    else:
        reported = "/".join(k.upper() for k in sorted(sub_indices))
        aqi_basis = f"{reported}-Only Sub-Index Estimate (incomplete for official CPCB AQI)"

    return {
        "aqi": overall_aqi,
        "category": category,
        "dominant_pollutant": dominant,
        "sub_indices": sub_indices,
        "pollutant_count": len(sub_indices),
        "meets_cpcb_3_pollutant_rule": meets_3_rule,
        "aqi_basis": aqi_basis,
        "sports_advisory": advisory,
    }
