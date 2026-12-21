"""Exact trust-weighted bias correction & horizon decay for Open-Meteo forecasts."""

import math
from typing import Dict, List

MODEL_PRIOR_WEIGHT = 0.25
HORIZON_DECAY_HOURS = 12.0
MIN_MODEL_FLOOR = 5.0
MIN_RATIO_CLAMP = 0.5
MAX_RATIO_CLAMP = 2.5


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def compute_blended_bias_ratio(
    model_now_pm25: float,
    station_observations: List[Dict[str, float]],
) -> float:
    """
    Blend high-, medium-, and low-trust stations with a model prior.

    Each item in `station_observations` must provide:
      - `pm25`: real station PM2.5 reading (ug/m3)
      - `weight`: continuous trust weight w_i in [0, 1] from shared.trust

    Formula:
      r_i = clamp(R_i / max(M_0, 5.0), 0.5, 2.5)
      r_blend = (w_model * 1.0 + sum(w_i * r_i)) / (w_model + sum(w_i))
    """
    safe_model = max(model_now_pm25, MIN_MODEL_FLOOR)
    weighted_sum = MODEL_PRIOR_WEIGHT * 1.0
    total_weight = MODEL_PRIOR_WEIGHT

    for obs in station_observations:
        weight = float(obs.get("weight", 0.0))
        pm25 = obs.get("pm25")
        if weight <= 0.0 or pm25 is None or pm25 < 0:
            continue
        ratio = _clamp(float(pm25) / safe_model, MIN_RATIO_CLAMP, MAX_RATIO_CLAMP)
        weighted_sum += weight * ratio
        total_weight += weight

    return round(weighted_sum / total_weight, 4)


def correct_pm25_for_hour(
    model_pm25: float,
    blended_ratio: float,
    hours_ahead: float,
) -> float:
    """
    Apply forecast-horizon decay to the blended bias ratio:
      alpha(dh) = exp(-max(dh, 0) / 12.0)
      r(dh) = 1.0 + alpha(dh) * (r_blend - 1.0)
      corrected_pm25 = model_pm25 * r(dh)
    """
    dh = max(0.0, hours_ahead)
    alpha = math.exp(-dh / HORIZON_DECAY_HOURS)
    effective_ratio = 1.0 + alpha * (blended_ratio - 1.0)
    return round(max(0.0, model_pm25) * effective_ratio, 2)


def raw_practice_score(
    predicted_aqi: float,
    college_distance_km: float,
    trust_weight: float,
) -> float:
    """
    Unclamped practice score (can go below 0). Use this for RANKING so that bad hours
    never tie at 0 and lose their order.

      raw = 100 - 0.25 * predicted_aqi - 2.0 * college_distance_km - 12.0 * (1 - w)
    """
    w = _clamp(float(trust_weight), 0.0, 1.0)
    return round(
        100.0
        - 0.25 * max(0.0, float(predicted_aqi))
        - 2.0 * max(0.0, float(college_distance_km))
        - 12.0 * (1.0 - w),
        2,
    )


def score_practice_window(
    predicted_aqi: float,
    college_distance_km: float,
    trust_weight: float,
) -> float:
    """Display score on a 0..100 scale (higher = better). Do NOT sort on this; use raw_practice_score."""
    return round(
        _clamp(raw_practice_score(predicted_aqi, college_distance_km, trust_weight), 0.0, 100.0),
        2,
    )

