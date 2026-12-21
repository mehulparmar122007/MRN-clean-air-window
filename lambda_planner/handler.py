"""DynamoDB-backed Clear Air Window planner Function URL handler."""

import hashlib
import json
import logging
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as day_time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from shared import (
    compute_blended_bias_ratio, compute_cpcb_aqi, correct_pm25_for_hour,
    evaluate_trust, forecast_cell_id, geo_bucket, haversine_km, neighbor_geo_buckets,
    pm25_to_cpcb_aqi, raw_practice_score, score_practice_window, sports_advisory,
)

logger = logging.getLogger()
logger.setLevel(logging.INFO)
IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
MAX_GROUNDS = 5
MAX_STATIONS = 100
MAX_REQUESTS_PER_MINUTE = 30
MAX_GLOBAL_REQUESTS_PER_MINUTE = 300
FORECAST_CACHE_SECONDS = 1800
FORECAST_CACHE_MAX_ENTRIES = 200
# This product only supports India (frontend searches are limited to India too)
INDIA_LAT_RANGE = (6.0, 37.5)
INDIA_LON_RANGE = (68.0, 98.0)
_FORECAST_CACHE = {}  # cell_id -> (fetched_epoch, rows); lives only inside a warm Lambda container


def _json_default(value):
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def _ddb_safe(value):
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_ddb_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: _ddb_safe(item) for key, item in value.items() if item is not None}
    return value


ALLOWED_ORIGINS = {
    o.strip()
    for o in os.environ.get(
        "ALLOWED_ORIGINS",
        "https://mrn-clean-air-window.amplify.app,http://localhost:5173",
    ).split(",")
    if o.strip()
}


def _response(status, payload, origin=None):
    allow_origin = origin if origin in ALLOWED_ORIGINS else next(iter(ALLOWED_ORIGINS), "*")
    return {"statusCode": status, "headers": {
        "Content-Type": "application/json",
        "Access-Control-Allow-Origin": allow_origin,
        "Vary": "Origin",
        "Access-Control-Allow-Methods": "POST,OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }, "body": json.dumps(payload, default=_json_default)}


def _table(env_name, default):
    import boto3
    return boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "ap-south-1")).Table(
        os.environ.get(env_name, default)
    )


def _number(value, name, low=None, high=None):
    result = float(value)
    if not math.isfinite(result) or (low is not None and result < low) or (high is not None and result > high):
        raise ValueError(f"{name} is out of range.")
    return result


def _slug(name):
    cleaned = str(name or "").strip()
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        raise ValueError("college_name must contain letters or numbers.")
    slug = re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")
    if slug:
        return slug
    # H8: Support Gujarati, Hindi, and other Unicode college names via deterministic hash
    return "college-" + hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]


def _clean_text(value, name, max_len):
    text = re.sub(r"[\x00-\x1f\x7f]", "", str(value or "")).strip()
    if not text:
        raise ValueError(f"{name} is required.")
    if len(text) > max_len:
        raise ValueError(f"{name} must be at most {max_len} characters.")
    return text


def _india_point(lat, lon, label):
    lat = _number(lat, f"{label} lat", *INDIA_LAT_RANGE)
    lon = _number(lon, f"{label} lon", *INDIA_LON_RANGE)
    return lat, lon


def _parse_request(event):
    body = event.get("body")
    if not body:
        raise ValueError("Request body is missing.")
    if event.get("isBase64Encoded"):
        import base64
        body = base64.b64decode(body).decode("utf-8")
    data = json.loads(body) if isinstance(body, str) else body
    if not isinstance(data, dict):
        raise ValueError("Request body must be a JSON object.")
    name = _clean_text(data.get("college_name"), "college_name", 120)
    data["college_name"] = name
    data["college_id"] = _slug(str(data.get("college_id") or name))[:80]
    data["college_lat"], data["college_lon"] = _india_point(
        data.get("college_lat"), data.get("college_lon"), "college")
    if data.get("timezone", "Asia/Kolkata") != "Asia/Kolkata":
        raise ValueError("timezone must be Asia/Kolkata.")
    today_ist = datetime.now(IST).date()
    practice_date = date.fromisoformat(data.get("practice_date") or today_ist.isoformat())
    # M7: Limit practice_date to [today, today + 3 days] to prevent year-9999 / bad range errors
    if practice_date < today_ist or practice_date > today_ist + timedelta(days=3):
        raise ValueError("practice_date must be between today and 3 days ahead.")
    data["practice_date"] = practice_date
    data["window_start_hour"] = int(data.get("window_start_hour", 14))
    data["window_end_hour"] = int(data.get("window_end_hour", 18))
    if not (0 <= data["window_start_hour"] < data["window_end_hour"] <= 24):
        raise ValueError("Window hours must satisfy 0 <= start < end <= 24.")
    data["max_travel_km"] = _number(data.get("max_travel_km", 10), "max_travel_km", 0, 1000)
    # AQI above this is not offered as a recommendation (frontend sends the practice-mode limit)
    data["max_safe_aqi"] = _number(data.get("max_safe_aqi", 200), "max_safe_aqi", 50, 500)
    grounds = data.get("grounds") or []
    if not isinstance(grounds, list):
        raise ValueError("grounds must be an array.")
    if len(grounds) > MAX_GROUNDS:
        raise ValueError(f"At most {MAX_GROUNDS} grounds may be requested.")
    clean = []
    seen = set()
    for ground in grounds:
        if not isinstance(ground, dict):
            raise ValueError("Each ground must be an object.")
        gid = re.sub(r"[^A-Za-z0-9_.:-]", "", str(ground.get("ground_id", "")))[:64]
        gname = _clean_text(ground.get("ground_name"), "ground_name", 120)
        if not gid:
            raise ValueError("Each ground requires a valid ground_id.")
        if gid in seen:
            raise ValueError(f"Duplicate ground_id: {gid}.")
        seen.add(gid)
        lat, lon = _india_point(ground.get("lat"), ground.get("lon"), "ground")
        distance = haversine_km(data["college_lat"], data["college_lon"], lat, lon)
        clean.append({"ground_id": gid, "ground_name": gname, "lat": lat, "lon": lon,
                      "college_distance_km": distance})
    data["grounds"] = clean
    return data


def _bump_counter(key_text, limit):
    """Atomically count one request for key_text this minute. Returns False when over the limit."""
    minute = int(time.time() // 60)
    key = hashlib.sha256(f"{key_text}:{minute}".encode()).hexdigest()
    try:
        _table("DYNAMODB_RATE_LIMITS_TABLE", "ClearAirRateLimits").update_item(
            Key={"rate_key": key}, UpdateExpression="ADD request_count :inc SET #ttl = :ttl",
            ExpressionAttributeNames={"#ttl": "ttl"},
            ExpressionAttributeValues={":inc": 1, ":ttl": minute * 60 + 120, ":limit": limit},
            ConditionExpression="attribute_not_exists(request_count) OR request_count < :limit",
        )
    except Exception as exc:
        if exc.__class__.__name__ == "ConditionalCheckFailedException":
            return False
        raise
    return True


def _rate_limit(event):
    ip = event.get("requestContext", {}).get("http", {}).get("sourceIp") or "unknown"
    # Per-IP limit, plus one global cap so many IPs together cannot flood OpenAQ / Open-Meteo / the database.
    return _bump_counter(f"ip:{ip}", MAX_REQUESTS_PER_MINUTE) and _bump_counter("global", MAX_GLOBAL_REQUESTS_PER_MINUTE)


def _resolve_grounds(data):
    """Grounds to evaluate. READ-ONLY: the public endpoint never writes ground records (C3)."""
    if data["grounds"]:
        return data["grounds"]
    table = _table("DYNAMODB_GROUNDS_TABLE", "ClearAirGrounds")
    response = table.query(KeyConditionExpression="college_id = :cid",
                           ExpressionAttributeValues={":cid": data["college_id"]})
    grounds = response.get("Items", [])
    while response.get("LastEvaluatedKey"):
        response = table.query(KeyConditionExpression="college_id = :cid",
                               ExpressionAttributeValues={":cid": data["college_id"]},
                               ExclusiveStartKey=response["LastEvaluatedKey"])
        grounds.extend(response.get("Items", []))
    for ground in grounds:
        ground["lat"], ground["lon"] = float(ground["lat"]), float(ground["lon"])
        ground["college_distance_km"] = haversine_km(data["college_lat"], data["college_lon"], ground["lat"], ground["lon"])
    return grounds[:MAX_GROUNDS]


def _query_stations(lat, lon):
    table = _table("DYNAMODB_STATIONS_TABLE", "ClearAirStations")
    stations = {}
    for bucket in neighbor_geo_buckets(lat, lon):
        response = table.query(KeyConditionExpression="geo_bucket = :bucket",
                               ExpressionAttributeValues={":bucket": bucket})
        for station in response.get("Items", []):
            stations[station["station_id"]] = station
            if len(stations) >= MAX_STATIONS:
                return list(stations.values())
    return list(stations.values())


def _latest_reading(station_id):
    response = _table("DYNAMODB_READINGS_TABLE", "ClearAirStationReadings").query(
        KeyConditionExpression="station_id = :sid", ExpressionAttributeValues={":sid": station_id},
        ScanIndexForward=False, Limit=1)
    items = response.get("Items", [])
    return items[0] if items else None


def _parse_utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _fetch_and_cache_stations(ground, now):
    api_key = os.environ.get("OPENAQ_API_KEY", "").strip()
    if not api_key:
        return False
    try:
        from lambda_fetcher.clients import (
            extract_station_pollutants, fetch_openaq_latest, fetch_openaq_locations,
        )
    except ImportError:
        from clients import (
            extract_station_pollutants, fetch_openaq_latest, fetch_openaq_locations,
        )
    fetched_at = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    stations_table = _table("DYNAMODB_STATIONS_TABLE", "ClearAirStations")
    readings_table = _table("DYNAMODB_READINGS_TABLE", "ClearAirStationReadings")
    locs = fetch_openaq_locations(ground["lat"], ground["lon"], api_key, radius_m=25000)
    # Sort closest first and cap to 8 stations fetched in parallel so dense cities (e.g. Delhi) finish in ~1-2s
    def _loc_dist(loc):
        c = loc.get("coordinates") or {}
        if c.get("latitude") is None or c.get("longitude") is None:
            return 9999.0
        return haversine_km(ground["lat"], ground["lon"], float(c["latitude"]), float(c["longitude"]))

    locs = [l for l in locs if l.get("id") is not None]
    locs.sort(key=_loc_dist)
    locs = locs[:8]

    def _fetch_one(loc):
        loc_id = int(loc["id"])
        latest_rows = fetch_openaq_latest(loc_id, api_key)
        parsed = extract_station_pollutants(loc, latest_rows)
        if not parsed:
            return None
        aqi_info = compute_cpcb_aqi(parsed["pollutants"])
        bucket = geo_bucket(parsed["lat"], parsed["lon"])
        return parsed, aqi_info, bucket

    saved_any = False
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(_fetch_one, loc): loc.get("id") for loc in locs}
        for fut in as_completed(futs):
            loc_id = futs[fut]
            try:
                res = fut.result()
                if not res:
                    continue
                parsed, aqi_info, bucket = res
                stations_table.put_item(Item=_ddb_safe({
                    "geo_bucket": bucket, "station_id": parsed["station_id"],
                    "station_name": parsed["station_name"], "lat": parsed["lat"],
                    "lon": parsed["lon"], "last_reported_at": parsed["reported_at"],
                }))
                reading_item = {
                    "station_id": parsed["station_id"], "reported_at": parsed["reported_at"],
                    "station_name": parsed["station_name"], "lat": parsed["lat"],
                    "lon": parsed["lon"], "aqi": aqi_info["aqi"],
                    "aqi_category": aqi_info["category"],
                    "dominant_pollutant": aqi_info["dominant_pollutant"],
                    "meets_cpcb_3_pollutant_rule": aqi_info["meets_cpcb_3_pollutant_rule"],
                    "aqi_basis": aqi_info["aqi_basis"], "fetched_at": fetched_at,
                    **parsed["pollutants"],
                }
                readings_table.put_item(Item=_ddb_safe(reading_item))
                saved_any = True
            except Exception:
                logger.warning("On-demand OpenAQ fetch failed for station %s", loc_id)
    return saved_any


def _collect_observations(ground, now, allow_on_demand=True):
    observations, station_views, stale_candidates = [], [], []
    for meta in _query_stations(ground["lat"], ground["lon"]):
        distance = haversine_km(ground["lat"], ground["lon"], float(meta["lat"]), float(meta["lon"]))
        if distance > 20:
            continue
        reading = _latest_reading(meta["station_id"])
        if not reading or reading.get("pm25") is None:
            continue
        try:
            reported_dt = _parse_utc(reading["reported_at"])
            delta_minutes = (now - reported_dt).total_seconds() / 60
            # H4: Reject future timestamps (>15 min clock skew) so bad clocks never look "0 min ago"
            if delta_minutes < -15:
                logger.warning("Ignoring future-dated reading for %s: %s", meta.get("station_id"), reading["reported_at"])
                continue
            age = max(0.0, delta_minutes)
            trust_result = evaluate_trust(distance, age)
            view = {**reading, **meta, "distance_km": distance,
                    "age_minutes": round(age), "trust": trust_result["trust"],
                    "trust_weight": trust_result["weight"], "trust_reason": trust_result["reason"]}
            if trust_result["weight"] <= 0:
                stale_candidates.append(view)
                continue
            obs = {"pm25": float(reading["pm25"]), "weight": trust_result["weight"]}
            observations.append(obs)
            station_views.append(view)
        except (ValueError, TypeError, KeyError):
            logger.warning("Ignoring invalid station reading for %s", meta.get("station_id"))
    if not station_views and allow_on_demand:
        try:
            if _fetch_and_cache_stations(ground, now):
                return _collect_observations(ground, now, allow_on_demand=False)
        except Exception:
            logger.exception("On-demand OpenAQ lookup failed for %s", ground["ground_id"])
    # H3: Sort active stations by highest trust weight first, then closest distance
    station_views.sort(key=lambda s: (-s["trust_weight"], s["distance_km"]))
    stale_candidates.sort(key=lambda s: s["distance_km"])
    return observations, station_views, stale_candidates


def _get_forecasts(ground, start_utc, end_utc):
    query_start = start_utc.replace(minute=0, second=0, microsecond=0)
    query_end = end_utc.replace(minute=0, second=0, microsecond=0)
    table = _table("DYNAMODB_FORECASTS_TABLE", "ClearAirForecasts")
    response = table.query(KeyConditionExpression="ground_id = :gid AND forecast_hour BETWEEN :start AND :end",
                           ExpressionAttributeValues={":gid": forecast_cell_id(ground["lat"], ground["lon"]),
                                                      ":start": query_start.isoformat().replace("+00:00", "Z"),
                                                      ":end": (query_end - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")})
    rows = response.get("Items", [])
    while response.get("LastEvaluatedKey"):
        response = table.query(KeyConditionExpression="ground_id = :gid AND forecast_hour BETWEEN :start AND :end",
                               ExpressionAttributeValues={":gid": forecast_cell_id(ground["lat"], ground["lon"]),
                                                          ":start": query_start.isoformat().replace("+00:00", "Z"),
                                                          ":end": (query_end - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")},
                               ExclusiveStartKey=response["LastEvaluatedKey"])
        rows.extend(response.get("Items", []))
    return {_parse_utc(row.get("forecast_hour", row.get("hour"))).replace(minute=0, second=0, microsecond=0): row for row in rows}


def _openmeteo_rows_cached(lat, lon):
    """Open-Meteo forecast for a coordinate cell, cached in memory only (no database writes)."""
    try:
        from lambda_fetcher.clients import fetch_openmeteo_hourly
    except ImportError:
        from clients import fetch_openmeteo_hourly
    cell = forecast_cell_id(lat, lon)
    cached = _FORECAST_CACHE.get(cell)
    if cached and time.time() - cached[0] < FORECAST_CACHE_SECONDS:
        return cached[1]
    rows = fetch_openmeteo_hourly(lat, lon, forecast_days=3)
    if len(_FORECAST_CACHE) >= FORECAST_CACHE_MAX_ENTRIES:
        oldest = min(_FORECAST_CACHE, key=lambda k: _FORECAST_CACHE[k][0])
        _FORECAST_CACHE.pop(oldest, None)
    _FORECAST_CACHE[cell] = (time.time(), rows)
    return rows


def _fetch_missing(ground, missing):
    if not missing:
        return {}
    rows = _openmeteo_rows_cached(ground["lat"], ground["lon"])
    result = {}
    for row in rows:
        hour = _parse_utc(row["forecast_hour"]).replace(minute=0, second=0, microsecond=0)
        for slot in missing:
            if slot.replace(minute=0, second=0, microsecond=0) == hour:
                result[slot] = row
    return result


def _plan_ground(ground, data, slots, now):
    observations, stations, stale_stations = _collect_observations(ground, now)
    total_weight = sum(item["weight"] for item in observations)
    trust_weight = min(1.0, total_weight)
    if stations:
        # H3: primary is highest-trust active station (stations already sorted by -trust_weight, distance_km)
        primary = stations[0]
        tier = primary["trust"]
        closest = min(stations, key=lambda s: s["distance_km"])
        reason = (
            f"{len(stations)} active station(s) within 20 km; "
            f"primary is {primary['station_name']} ({primary['distance_km']:.1f} km, "
            f"{primary['age_minutes']} min ago; closest {closest['distance_km']:.1f} km)."
        )
        station = {**primary, "pm25": float(primary["pm25"])}
    elif stale_stations:
        # H4: Surface stale nearby station honestly (weight=0, never used to bias forecast)
        nearest_stale = stale_stations[0]
        tier = "Model Only"
        hours_old = round(nearest_stale["age_minutes"] / 60, 1)
        reason = (
            f"Nearest station ({nearest_stale['station_name']}, {nearest_stale['distance_km']:.1f} km) "
            f"last reported {hours_old} hours ago (stale >12h); using uncalibrated model."
        )
        station = {**nearest_stale, "pm25": float(nearest_stale["pm25"]), "stale": True}
    else:
        trust_result = evaluate_trust(None, None)
        tier, reason, station = trust_result["trust"], trust_result["reason"], None
    now_hour = now.replace(minute=0, second=0, microsecond=0)
    start = min(now_hour, slots[0])
    end = max(now_hour + timedelta(hours=1), slots[-1] + timedelta(hours=1))
    stored = _get_forecasts(ground, start, end)
    forecasts = {slot: stored.get(slot.replace(minute=0, second=0, microsecond=0))
                 for slot in slots if stored.get(slot.replace(minute=0, second=0, microsecond=0)) is not None}
    missing = set(slots) - set(forecasts)
    need_now = observations and now_hour not in stored
    if missing or need_now:
        fetch_targets = set(missing) | ({now_hour} if need_now else set())
        try:
            fetched = _fetch_missing(ground, fetch_targets)
            if now_hour in fetched:
                stored[now_hour] = fetched[now_hour]
            for slot in missing:
                if slot in fetched:
                    forecasts[slot] = fetched[slot]
        except Exception:
            logger.exception("On-demand forecast fetch failed for %s", ground["ground_id"])
    missing = sorted(set(slots) - set(forecasts))
    now_forecast = stored.get(now_hour)
    model_now = None
    if now_forecast is not None and now_forecast.get("model_pm25") is not None:
        model_now = float(now_forecast["model_pm25"])
    hourly = []
    for slot in slots:
        forecast = forecasts.get(slot)
        if forecast is None:
            continue
        try:
            model = float(forecast["model_pm25"])
            if not math.isfinite(model) or model < 0:
                continue
            ref_model = model_now if (model_now is not None and math.isfinite(model_now) and model_now >= 0) else model
            blend = compute_blended_bias_ratio(ref_model, observations)
            pm25 = correct_pm25_for_hour(model, blend, max(0, (slot - now).total_seconds() / 3600))
            aqi, category = pm25_to_cpcb_aqi(pm25)
            score = score_practice_window(aqi, ground["college_distance_km"], trust_weight)
            score_raw = raw_practice_score(aqi, ground["college_distance_km"], trust_weight)
            advisory = sports_advisory(aqi)
            hourly.append({"hour": slot.isoformat().replace("+00:00", "Z"),
                           "hour_ist": slot.astimezone(IST).strftime("%H:%M IST"),
                           "model_pm25": round(model, 2), "corrected_pm25": pm25,
                           "predicted_aqi": aqi, "aqi_category": category,
                           "aqi_basis": "PM2.5-Only Sub-Index Estimate (incomplete for official CPCB AQI)",
                           "temp_c": forecast.get("temp_c"), "wind_kmh": forecast.get("wind_kmh"),
                           "humidity_pct": forecast.get("humidity_pct"), "r_blend": blend,
                           "trust_weight": round(trust_weight, 4), "score": score,
                           "score_raw": score_raw, "sports_advisory": advisory})
        except (ValueError, TypeError, KeyError):
            logger.warning("Skipping invalid forecast for %s at %s", ground["ground_id"], slot)
    status = "complete" if not missing else ("partial" if hourly else "unavailable")
    return {"ground_id": ground["ground_id"], "ground_name": ground.get("ground_name", ground["ground_id"]),
            "lat": float(ground["lat"]), "lon": float(ground["lon"]),
            "college_distance_km": ground["college_distance_km"], "forecast_status": status,
            "skipped_hours": [h.isoformat().replace("+00:00", "Z") for h in missing],
            "station": station, "stations": stations, "trust": tier,
            "trust_weight": round(trust_weight, 4), "trust_reason": reason,
            "sports_advisory": hourly[0]["sports_advisory"] if hourly else None,
            "hourly_forecast": hourly}


def lambda_handler(event, context):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    origin = headers.get("origin")
    method = event.get("requestContext", {}).get("http", {}).get("method", "POST")
    if method == "OPTIONS":
        return _response(200, {"ok": True}, origin)
    if method != "POST":
        return _response(405, {"error": "Method not allowed."}, origin)
    try:
        data = _parse_request(event)
        if not _rate_limit(event):
            return _response(429, {"error": "Rate limit exceeded. Try again in a minute."}, origin)
        grounds = _resolve_grounds(data)
        if not grounds:
            raise ValueError("No grounds supplied or saved for this college.")
        start_local = datetime.combine(data["practice_date"], day_time(data["window_start_hour"]), IST)
        end_local = datetime.combine(data["practice_date"], day_time(data["window_end_hour"] % 24), IST)
        if data["window_end_hour"] == 24:
            end_local = datetime.combine(data["practice_date"] + timedelta(days=1), day_time(0), IST)
        slots, slot = [], start_local.astimezone(UTC)
        end_utc = end_local.astimezone(UTC)
        while slot < end_utc:
            slots.append(slot)
            slot += timedelta(hours=1)
        if not slots:
            raise ValueError("The requested practice window contains no hourly slots.")
        now = datetime.now(UTC)
        # H1: Exclude practice slots that have already ended or have < 30 min remaining
        slots = [s for s in slots if (s + timedelta(minutes=30)) >= now]
        if not slots:
            raise ValueError(
                "All requested practice hours for this date have already passed. "
                "Choose a later time window or tomorrow's date."
            )
        results = [_plan_ground(g, data, slots, now) for g in grounds]
        eligible = [g for g in results if g["college_distance_km"] <= data["max_travel_km"]]
        rankings = []
        for ground in eligible:
            for hour in ground["hourly_forecast"]:
                rankings.append({"ground_id": ground["ground_id"], "ground_name": ground["ground_name"],
                                 "hour": hour["hour"], "hour_ist": hour["hour_ist"],
                                 "predicted_aqi": hour["predicted_aqi"], "aqi_category": hour["aqi_category"],
                                 "aqi_basis": hour["aqi_basis"], "trust": ground["trust"],
                                 "trust_weight": ground["trust_weight"], "score": hour["score"],
                                 "score_raw": hour["score_raw"],
                                 "within_limit": hour["predicted_aqi"] <= data["max_safe_aqi"],
                                 "sports_advisory": hour["sports_advisory"]})
        # C1: rank on the UNCLAMPED score; ties go to lower AQI, then earlier hour
        rankings.sort(key=lambda item: (-item["score_raw"], item["predicted_aqi"], item["hour"], item["ground_id"]))
        safe = [r for r in rankings if r["within_limit"]]
        best, no_safe_window, least_bad = None, False, None
        if safe:
            winner = safe[0]
            best = {**winner, "recommended_hour": winner["hour"],
                    "note": next(g["trust_reason"] for g in eligible if g["ground_id"] == winner["ground_id"])}
        elif rankings:
            # Every slot exceeds the limit: do NOT recommend one. Report the least bad for information only.
            no_safe_window = True
            least_bad = min(rankings, key=lambda r: (r["predicted_aqi"], r["hour"]))
        payload = {"generated_at": now.isoformat().replace("+00:00", "Z"), "college_id": data["college_id"],
                   "practice_date": data["practice_date"].isoformat(), "timezone": "Asia/Kolkata",
                   "window_hours_ist": [slot.astimezone(IST).hour for slot in slots],
                   "best_pick": best, "no_safe_window": no_safe_window,
                   "max_safe_aqi": data["max_safe_aqi"], "least_bad_option": least_bad,
                   "rankings": rankings, "grounds": results,
                   "forecast_status": "complete" if all(g["forecast_status"] == "complete" for g in results) else
                                     ("partial" if any(g["hourly_forecast"] for g in results) else "unavailable"),
                   "mode": "DYNAMODB"}
        return _response(200, payload, origin)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        return _response(400, {"error": str(exc)}, origin)
    except Exception:
        logger.exception("PLANNER_INTERNAL_ERROR")
        return _response(500, {"error": "Internal planner error."}, origin)
