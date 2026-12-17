
"""
Indian CPCB PM2.5 to AQI sub-index calculation.

Pure Python implementation.
No external dependencies.
"""

import math
from typing import Tuple


# CPCB PM2.5 breakpoints:
# (concentration_low, concentration_high,
#  aqi_low, aqi_high, category)

CPCB_PM25_BREAKPOINTS = [
    (0.0, 30.0, 0, 50, "Good"),
    (31.0, 60.0, 51, 100, "Satisfactory"),
    (61.0, 90.0, 101, 200, "Moderate"),
    (91.0, 120.0, 201, 300, "Poor"),
    (121.0, 250.0, 301, 400, "Very Poor"),
]


def pm25_to_cpcb_aqi(pm25: float) -> Tuple[int, str]:
    """
    Convert PM2.5 concentration (µg/m³) into
    an estimated CPCB AQI sub-index.

    Returns:
        Tuple[int, str]: AQI value and category.

    Note:
        CPCB defines Severe as PM2.5 above 250 µg/m³.
        Its PM2.5 breakpoint table does not define an
        upper concentration/AQI interpolation endpoint.
        Therefore, values above 250 are reported as
        Severe with an AQI of 401 (lower-bound indicator).

        Hourly forecast concentrations produce estimates,
        not official 24-hour regulatory AQI values.
    """

    if not isinstance(pm25, (int, float)) or isinstance(pm25, bool):
        raise TypeError("PM2.5 concentration must be a number.")

    if not math.isfinite(pm25):
        raise ValueError("PM2.5 concentration must be finite.")

    if pm25 < 0:
        raise ValueError("PM2.5 concentration cannot be negative.")

    # Severe category: CPCB defines PM2.5 above 250.
    if pm25 > 250.0:
        return 401, "Severe"

    for c_low, c_high, i_low, i_high, category in CPCB_PM25_BREAKPOINTS:

        if c_low <= pm25 <= c_high:
            aqi = (
                (i_high - i_low)
                / (c_high - c_low)
            ) * (pm25 - c_low) + i_low

            return round(aqi), category

    # Handle fractional concentrations between integer
    # breakpoint intervals using the next category's range.
    if pm25 <= 30:
        return round((50 / 30) * pm25), "Good"

    if pm25 <= 60:
        return round(51 + (49 / 30) * (pm25 - 30)), "Satisfactory"

    if pm25 <= 90:
        return round(101 + (99 / 30) * (pm25 - 60)), "Moderate"

    if pm25 <= 120:
        return round(201 + (99 / 30) * (pm25 - 90)), "Poor"

    return round(301 + (99 / 130) * (pm25 - 120)), "Very Poor"
