"""Indian CPCB multi-pollutant AQI & outdoor cricket safety guidance (pure Python)."""

from typing import Tuple

# Breakpoints: (c_low, c_high, i_low, i_high, category)
CPCB_PM25_BREAKPOINTS = [
    (0.0, 30.0, 0, 50, "Good"),
    (30.0, 60.0, 51, 100, "Satisfactory"),
    (60.0, 90.0, 101, 200, "Moderate"),
    (90.0, 120.0, 201, 300, "Poor"),
    (120.0, 250.0, 301, 400, "Very Poor"),
    (250.0, 380.0, 401, 500, "Severe"),
]


def pm25_to_cpcb_aqi(pm25: float) -> Tuple[int, str]:
    """Convert PM2.5 concentration (ug/m3) to Indian CPCB AQI and category."""
    if pm25 < 0:
        raise ValueError("PM2.5 concentration cannot be negative.")

    for c_low, c_high, i_low, i_high, category in CPCB_PM25_BREAKPOINTS:
        if pm25 <= c_high:
            aqi = ((i_high - i_low) / (c_high - c_low)) * (pm25 - c_low) + i_low
            return round(aqi), category

    # Above 380 ug/m3 stays Severe (capped at 500 for standard index display)
    return 500, "Severe"
