"""DynamoDB-backed Clear Air Window planner Function URL handler."""

import hashlib
import json
import logging
import math
import os
import re
import time
from datetime import date, datetime, time as day_time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from shared import (
    compute_blended_bias_ratio, compute_cpcb_aqi, correct_pm25_for_hour,
    evaluate_trust, geo_bucket, haversine_km, neighbor_geo_buckets,
    pm25_to_cpcb_aqi, score_practice_window, sports_advisory,
)

logger = logging.getLogger()
logger.setLevel(logging.INFO)
IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
MAX_GROUNDS = 5
MAX_STATIONS = 100
MAX_REQUESTS_PER_MINUTE = 30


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


def _response(status, payload):
    return {"statusCode": status, "headers": {
        "Content-Type": "application/json", "Access-Control-Allow-Origin": "*",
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
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise ValueError("college_name must contain letters or numbers.")
    return slug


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
    name = str(data.get("college_name", "")).strip()
    if not name:
        raise ValueError("college_name is required.")
    data["college_name"] = name
    data["college_id"] = str(data.get("college_id") or _slug(name)).strip().lower()
    data["college_lat"] = _number(data.get("college_lat"), "college_lat", -90, 90)
    data["college_lon"] = _number(data.get("college_lon"), "college_lon", -180, 180)
    if data.get("timezone", "Asia/Kolkata") != "Asia/Kolkata":
        raise ValueError("timezone must be Asia/Kolkata.")
    data["practice_date"] = date.fromisoformat(data.get("practice_date") or datetime.now(IST).date().isoformat())
    data["window_start_hour"] = int(data.get("window_start_hour", 14))
    data["window_end_hour"] = int(data.get("window_end_hour", 18))
    if not (0 <= data["window_start_hour"] < data["window_end_hour"] <= 24):
        raise ValueError("Window hours must satisfy 0 <= start < end <= 24.")
    data["max_travel_km"] = _number(data.get("max_travel_km", 10), "max_travel_km", 0, 1000)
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
        gid, gname = str(ground.get("ground_id", "")).strip(), str(ground.get("ground_name", "")).strip()
        if not gid or not gname:
            raise ValueError("Each ground requires ground_id and ground_name.")
        if gid in seen:
            raise ValueError(f"Duplicate ground_id: {gid}.")
        seen.add(gid)
        lat = _number(ground.get("lat"), "ground lat", -90, 90)
        lon = _number(ground.get("lon"), "ground lon", -180, 180)
        distance = haversine_km(data["college_lat"], data["college_lon"], lat, lon)
        clean.append({"ground_id": gid, "ground_name": gname, "lat": lat, "lon": lon,
                      "college_distance_km": distance})
    data["grounds"] = clean
    return data


def _rate_limit(event):
    ip = event.get("requestContext", {}).get("http", {}).get("sourceIp") or "unknown"
    minute = int(time.time() // 60)
    key = hashlib.sha256(f"{ip}:{minute}".encode()).hexdigest()
    try:
        _table("DYNAMODB_RATE_LIMITS_TABLE", "ClearAirRateLimits").update_item(
            Key={"rate_key": key}, UpdateExpression="ADD request_count :inc SET #ttl = :ttl",
            ExpressionAttributeNames={"#ttl": "ttl"},
            ExpressionAttributeValues={":inc": 1, ":ttl": minute * 60 + 120, ":limit": MAX_REQUESTS_PER_MINUTE},
            ConditionExpression="attribute_not_exists(request_count) OR request_count < :limit",
        )
    except Exception as exc:
        if exc.__class__.__name__ == "ConditionalCheckFailedException":
            return False
        raise
    return True


def _upsert_grounds(data):
    table = _table("DYNAMODB_GROUNDS_TABLE", "ClearAirGrounds")
    if data["grounds"]:
        for ground in data["grounds"]:
            table.put_item(Item=_ddb_safe({"college_id": data["college_id"], **ground,
                                 "college_lat": data["college_lat"], "college_lon": data["college_lon"]}))
        return data["grounds"]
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
    saved_any = False
    for loc in fetch_openaq_locations(ground["lat"], ground["lon"], api_key, radius_m=25000):
        loc_id = loc.get("id")
        if loc_id is None:
            continue
        try:
            latest_rows = fetch_openaq_latest(int(loc_id), api_key)
            parsed = extract_station_pollutants(loc, latest_rows)
            if not parsed:
                continue
            aqi_info = compute_cpcb_aqi(parsed["pollutants"])
            bucket = geo_bucket(parsed["lat"], parsed["lon"])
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
    observations, station_views = [], []
    for meta in _query_stations(ground["lat"], ground["lon"]):
        distance = haversine_km(ground["lat"], ground["lon"], float(meta["lat"]), float(meta["lon"]))
        if distance > 20:
            continue
        reading = _latest_reading(meta["station_id"])
        if not reading or reading.get("pm25") is None:
            continue
        try:
            age = max(0.0, (now - _parse_utc(reading["reported_at"])).total_seconds() / 60)
            trust_result = evaluate_trust(distance, age)
            if trust_result["weight"] <= 0:
                continue
            obs = {"pm25": float(reading["pm25"]), "weight": trust_result["weight"]}
            observations.append(obs)
            station_views.append({**reading, **meta, "distance_km": distance,
                                  "age_minutes": round(age), "trust": trust_result["trust"],
                                  "trust_weight": trust_result["weight"], "trust_reason": trust_result["reason"]})
        except (ValueError, TypeError, KeyError):
            logger.warning("Ignoring invalid station reading for %s", meta.get("station_id"))
    if not station_views and allow_on_demand:
        try:
            if _fetch_and_cache_stations(ground, now):
                return _collect_observations(ground, now, allow_on_demand=False)
        except Exception:
            logger.exception("On-demand OpenAQ lookup failed for %s", ground["ground_id"])
    station_views.sort(key=lambda s: s["distance_km"])
    return observations, station_views


def _get_forecasts(ground, start_utc, end_utc):
    query_start = start_utc.replace(minute=0, second=0, microsecond=0)
    query_end = end_utc.replace(minute=0, second=0, microsecond=0)
    table = _table("DYNAMODB_FORECASTS_TABLE", "ClearAirForecasts")
    response = table.query(KeyConditionExpression="ground_id = :gid AND forecast_hour BETWEEN :start AND :end",
                           ExpressionAttributeValues={":gid": ground["ground_id"],
                                                      ":start": query_start.isoformat().replace("+00:00", "Z"),
                                                      ":end": (query_end - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")})
    rows = response.get("Items", [])
    while response.get("LastEvaluatedKey"):
        response = table.query(KeyConditionExpression="ground_id = :gid AND forecast_hour BETWEEN :start AND :end",
                               ExpressionAttributeValues={":gid": ground["ground_id"],
                                                          ":start": query_start.isoformat().replace("+00:00", "Z"),
                                                          ":end": (query_end - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")},
                               ExclusiveStartKey=response["LastEvaluatedKey"])
        rows.extend(response.get("Items", []))
    return {_parse_utc(row.get("forecast_hour", row.get("hour"))).replace(minute=0, second=0, microsecond=0): row for row in rows}


def _fetch_missing(ground, missing):
    if not missing:
        return {}
    try:
        from lambda_fetcher.clients import fetch_openmeteo_hourly
    except ImportError:
        from clients import fetch_openmeteo_hourly
    rows = fetch_openmeteo_hourly(ground["lat"], ground["lon"], forecast_days=3)
    result = {}
    for row in rows:
        hour = _parse_utc(row["forecast_hour"]).replace(minute=0, second=0, microsecond=0)
        matched = [slot for slot in missing if slot.replace(minute=0, second=0, microsecond=0) == hour]
        for slot in matched:
            result[slot] = row
        if matched:
            try:
                _table("DYNAMODB_FORECASTS_TABLE", "ClearAirForecasts").put_item(
                    Item=_ddb_safe({"ground_id": ground["ground_id"], **row}))
            except Exception:
                logger.exception("Could not cache on-demand forecast for %s", ground["ground_id"])
    return result


def _plan_ground(ground, data, slots, now):
    observations, stations = _collect_observations(ground, now)
    total_weight = sum(item["weight"] for item in observations)
    trust_weight = min(1.0, total_weight)
    if stations:
        primary = stations[0]
        tier = primary["trust"] if len(stations) == 1 else max(stations, key=lambda s: s["trust_weight"])["trust"]
        reason = f"{len(stations)} active station(s) within 20 km; closest is {primary['distance_km']:.1f} km away."
        station = {**primary, "pm25": float(primary["pm25"])}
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
            advisory = sports_advisory(aqi)
            hourly.append({"hour": slot.isoformat().replace("+00:00", "Z"),
                           "hour_ist": slot.astimezone(IST).strftime("%H:%M IST"),
                           "model_pm25": round(model, 2), "corrected_pm25": pm25,
                           "predicted_aqi": aqi, "aqi_category": category,
                           "aqi_basis": "PM2.5-Only Sub-Index Estimate (incomplete for official CPCB AQI)",
                           "temp_c": forecast.get("temp_c"), "wind_kmh": forecast.get("wind_kmh"),
                           "humidity_pct": forecast.get("humidity_pct"), "r_blend": blend,
                           "trust_weight": round(trust_weight, 4), "score": score,
                           "sports_advisory": advisory})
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
    method = event.get("requestContext", {}).get("http", {}).get("method", "POST")
    if method == "OPTIONS":
        return _response(200, {"ok": True})
    if method != "POST":
        return _response(405, {"error": "Method not allowed."})
    try:
        data = _parse_request(event)
        if not _rate_limit(event):
            return _response(429, {"error": "Rate limit exceeded. Try again in a minute."})
        grounds = _upsert_grounds(data)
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
                                 "sports_advisory": hour["sports_advisory"]})
        rankings.sort(key=lambda item: (-item["score"], item["hour"], item["ground_id"]))
        best = None
        if rankings:
            winner = rankings[0]
            best = {**winner, "recommended_hour": winner["hour"],
                    "note": next(g["trust_reason"] for g in eligible if g["ground_id"] == winner["ground_id"])}
        payload = {"generated_at": now.isoformat().replace("+00:00", "Z"), "college_id": data["college_id"],
                   "practice_date": data["practice_date"].isoformat(), "timezone": "Asia/Kolkata",
                   "window_hours_ist": [slot.astimezone(IST).hour for slot in slots],
                   "best_pick": best, "rankings": rankings, "grounds": results,
                   "forecast_status": "complete" if all(g["forecast_status"] == "complete" for g in results) else
                                     ("partial" if any(g["hourly_forecast"] for g in results) else "unavailable"),
                   "mode": "DYNAMODB"}
        return _response(200, payload)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        return _response(400, {"error": str(exc)})
    except Exception:
        logger.exception("PLANNER_INTERNAL_ERROR")
        return _response(500, {"error": "Internal planner error."})
