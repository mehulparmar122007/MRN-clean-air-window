"""DynamoDB-backed Clear Air Window planner Function URL handler."""

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as day_time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from shared import (
    MAX_AGE_HOURS, MAX_DISTANCE_KM, NEAR_RADIUS_KM, bbox_for_radius,
    compute_blended_bias_ratio, compute_cpcb_aqi, correct_pm25_for_hour,
    evaluate_trust, forecast_cell_id, geo_bucket, haversine_km, neighbor_geo_buckets,
    pm25_to_cpcb_aqi, raw_practice_score, score_practice_window, select_station_candidates,
    sports_advisory,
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

# --- Station lookup -------------------------------------------------------------------
# 1) DynamoDB geo-buckets (0.25 deg grid, 3x3 cells) reliably cover this radius.
DB_RADIUS_KM = 20.0
# 2) If nothing fresh is cached nearby, ask OpenAQ live, widening the search until a station
#    reports. 500 km is shared.trust.MAX_DISTANCE_KM (the furthest we will ever look).
SEARCH_RADII_KM = (25, 50, 100, 250, 500)
MAX_CANDIDATES_PER_TIER = 8      # stations whose latest reading we fetch per radius step
MAX_STALE_FALLBACK = 3           # if only stale stations exist, still show the nearest few
STATION_LOOKUP_BUDGET_SEC = 20.0 # whole-request time budget for live OpenAQ calls
OPENAQ_TIMEOUT_SEC = 6
OPENAQ_RETRIES = 2
FRESH_ENOUGH_MINUTES = 180       # a cached reading older than this triggers a live refresh
DISCOVERY_CACHE_SECONDS = 1800   # successful lookups are reused by warm containers
DISCOVERY_EMPTY_CACHE_SECONDS = 600
DISCOVERY_ERROR_CACHE_SECONDS = 120
DISCOVERY_CACHE_MAX_ENTRIES = 200
_DISCOVERY_CACHE = {}            # geo_bucket -> (expires_epoch, result)
_DISCOVERY_LOCKS = {}
_DISCOVERY_LOCKS_GUARD = threading.Lock()
_THREAD_LOCAL = threading.local()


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
    allow_origin = origin if origin in ALLOWED_ORIGINS else (sorted(ALLOWED_ORIGINS) or ["*"])[0]
    return {"statusCode": status, "headers": {
        "Content-Type": "application/json",
        "Access-Control-Allow-Origin": allow_origin,
        "Vary": "Origin",
        "Access-Control-Allow-Methods": "POST,OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }, "body": json.dumps(payload, default=_json_default)}


def _table(env_name, default):
    import boto3
    # boto3 resources are not thread-safe, but are slow to build: keep one per thread.
    resource = getattr(_THREAD_LOCAL, "ddb", None)
    if resource is None:
        resource = _THREAD_LOCAL.ddb = boto3.resource(
            "dynamodb", region_name=os.environ.get("AWS_REGION", "ap-south-1"))
    return resource.Table(os.environ.get(env_name, default))


def _number(value, name, low=None, high=None):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number.")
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
    try:
        return (_number(lat, f"{label} lat", *INDIA_LAT_RANGE),
                _number(lon, f"{label} lon", *INDIA_LON_RANGE))
    except ValueError:
        raise ValueError(f"The {label} location must be a valid point inside India.")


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
    data["practice_date_defaulted"] = not data.get("practice_date")
    practice_date = date.fromisoformat(str(data.get("practice_date") or today_ist.isoformat()))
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
    try:
        return _bump_counter(f"ip:{ip}", MAX_REQUESTS_PER_MINUTE) and _bump_counter("global", MAX_GLOBAL_REQUESTS_PER_MINUTE)
    except Exception:
        # The limiter's own table being down/throttled must not take the whole app down.
        logger.exception("Rate-limit check unavailable; allowing the request")
        return True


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


def _iso_z(moment):
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _db_records(ground):
    """Cached station + latest reading rows from DynamoDB, limited to DB_RADIUS_KM."""
    records = []
    for meta in _query_stations(ground["lat"], ground["lon"]):
        try:
            distance = haversine_km(ground["lat"], ground["lon"], float(meta["lat"]), float(meta["lon"]))
        except (KeyError, TypeError, ValueError):
            continue
        if distance > DB_RADIUS_KM:
            continue
        reading = _latest_reading(meta["station_id"])
        if not reading or reading.get("pm25") is None:
            continue
        records.append({**reading, **meta})
    return records


def _build_views(ground, now, records):
    """Turn raw station rows into (observations, active views, stale views) for ONE ground.

    Every station up to MAX_DISTANCE_KM that reported within MAX_AGE_HOURS is an ACTIVE view,
    however far away: far ones carry a tiny trust weight (so they barely touch the forecast)
    but are still shown to the user. Only genuinely old readings are 'stale'.
    """
    observations, views, stale = [], [], []
    for rec in records:
        try:
            distance = haversine_km(ground["lat"], ground["lon"], float(rec["lat"]), float(rec["lon"]))
            if distance > MAX_DISTANCE_KM or rec.get("pm25") is None:
                continue
            pm25 = float(rec["pm25"])
            if not math.isfinite(pm25) or pm25 < 0:
                continue
            delta_minutes = (now - _parse_utc(rec["reported_at"])).total_seconds() / 60
            # H4: Reject future timestamps (>15 min clock skew) so bad clocks never look "0 min ago"
            if delta_minutes < -15:
                logger.warning("Ignoring future-dated reading for %s: %s", rec.get("station_id"), rec["reported_at"])
                continue
            age = max(0.0, delta_minutes)
            trust_result = evaluate_trust(distance, age)
            view = {**rec, "distance_km": distance, "age_minutes": round(age),
                    "trust": trust_result["trust"], "trust_weight": trust_result["weight"],
                    "trust_reason": trust_result["reason"], "distant": distance > NEAR_RADIUS_KM}
            if age / 60.0 > MAX_AGE_HOURS:
                stale.append(view)
                continue
            observations.append({"pm25": pm25, "weight": trust_result["weight"]})
            views.append(view)
        except (ValueError, TypeError, KeyError, AttributeError):
            logger.warning("Ignoring invalid station reading for %s", rec.get("station_id"))
    # H3: highest trust weight first, then closest
    views.sort(key=lambda s: (-s["trust_weight"], s["distance_km"]))
    stale.sort(key=lambda s: s["distance_km"])
    return observations, views, stale


def _describe_openaq_error(exc):
    """Map an OpenAQ failure to (status, human message). Never leaks the API key."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return "auth", f"The air-quality data service rejected the server's API key (HTTP {exc.code})."
        if exc.code == 429:
            return "rate_limited", "The air-quality data service is rate-limiting requests right now."
        return "api_error", f"The air-quality data service returned an error (HTTP {exc.code})."
    return "api_error", f"The air-quality data service could not be reached ({exc.__class__.__name__})."


def _persist_record(parsed, aqi_info, fetched_at):
    """Best-effort cache of a live reading so later requests and cold starts can reuse it."""
    try:
        stations_table = _table("DYNAMODB_STATIONS_TABLE", "ClearAirStations")
        readings_table = _table("DYNAMODB_READINGS_TABLE", "ClearAirStationReadings")
        stations_table.put_item(Item=_ddb_safe({
            "geo_bucket": geo_bucket(parsed["lat"], parsed["lon"]), "station_id": parsed["station_id"],
            "station_name": parsed["station_name"], "lat": parsed["lat"],
            "lon": parsed["lon"], "last_reported_at": parsed["reported_at"],
        }))
        readings_table.put_item(Item=_ddb_safe(_reading_item(parsed, aqi_info, fetched_at)))
    except Exception:
        logger.warning("Could not cache live reading for station %s", parsed.get("station_id"))


def _reading_item(parsed, aqi_info, fetched_at):
    return {
        "station_id": parsed["station_id"], "reported_at": parsed["reported_at"],
        "station_name": parsed["station_name"], "lat": parsed["lat"],
        "lon": parsed["lon"], "aqi": aqi_info["aqi"],
        "aqi_category": aqi_info["category"],
        "dominant_pollutant": aqi_info["dominant_pollutant"],
        "meets_cpcb_3_pollutant_rule": aqi_info["meets_cpcb_3_pollutant_rule"],
        "aqi_basis": aqi_info["aqi_basis"], "fetched_at": fetched_at,
        **parsed["pollutants"],
    }


def _fetch_candidates(candidates, api_key, fetched_at, deadline, clients):
    """Fetch the latest reading for each candidate in parallel. Returns flat station records."""
    if not candidates:
        return []

    def _one(candidate):
        if time.monotonic() > deadline:
            return None
        rows = clients.fetch_openaq_latest(candidate["id"], api_key,
                                           timeout=OPENAQ_TIMEOUT_SEC, retries=OPENAQ_RETRIES)
        parsed = clients.extract_station_pollutants(candidate["location"], rows)
        if not parsed or parsed["pollutants"].get("pm25") is None:
            return None  # PM2.5 is what the forecast correction needs
        aqi_info = compute_cpcb_aqi(parsed["pollutants"])
        _persist_record(parsed, aqi_info, fetched_at)
        return {**_reading_item(parsed, aqi_info, fetched_at), "last_reported_at": parsed["reported_at"]}

    records, failures = [], []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(_one, c): c["id"] for c in candidates}
        for future in as_completed(futures):
            try:
                record = future.result()
                if record:
                    records.append(record)
            except Exception as exc:
                failures.append(exc)
                logger.warning("Live OpenAQ fetch failed for station %s: %s", futures[future], exc)
    if not records and failures and len(failures) == len(candidates):
        raise failures[0]  # every call failed: surface it as an API problem, not 'no stations'
    return records


def _is_fresh(record, now):
    try:
        return (now - _parse_utc(record["reported_at"])).total_seconds() <= MAX_AGE_HOURS * 3600
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _discover_uncached(ground, now, deadline):
    api_key = os.environ.get("OPENAQ_API_KEY", "").strip()
    if not api_key:
        logger.error("OPENAQ_API_KEY is not set on the planner Lambda: live station lookup is disabled.")
        return {"status": "no_api_key", "records": [], "searched_km": 0}
    try:
        from lambda_fetcher import clients
    except ImportError:
        import clients
    fetched_at = _iso_z(now)
    checked, records, stale_pool = set(), [], []
    searched_km, error = 0, None
    for radius in SEARCH_RADII_KM:
        if time.monotonic() > deadline:
            error = ("timeout", "Station lookup ran out of time before a station could be found.")
            break
        try:
            locations = clients.fetch_openaq_locations_bbox(
                bbox_for_radius(ground["lat"], ground["lon"], radius), api_key,
                timeout=OPENAQ_TIMEOUT_SEC, retries=OPENAQ_RETRIES)
            candidates = [c for c in select_station_candidates(locations, ground["lat"], ground["lon"], radius, now)
                          if c["id"] not in checked]
            usable = [c for c in candidates if c["fresh"] is not False][:MAX_CANDIDATES_PER_TIER]
            stale_pool.extend(c for c in candidates if c["fresh"] is False)
            checked.update(c["id"] for c in usable)
            found = _fetch_candidates(usable, api_key, fetched_at, deadline, clients)
        except Exception as exc:
            error = _describe_openaq_error(exc)
            logger.warning("OpenAQ lookup failed at %s km for %s: %s", radius, ground["ground_id"], exc)
            break
        searched_km = radius
        records.extend(found)
        if any(_is_fresh(r, now) for r in found):
            break
    if any(_is_fresh(r, now) for r in records):
        return {"status": "ok", "records": records, "searched_km": searched_km}
    if error is None and stale_pool:
        # Nobody reported recently anywhere in range: show the nearest few anyway, clearly marked stale.
        stale_pool.sort(key=lambda c: c["distance_km"])
        try:
            records.extend(_fetch_candidates(stale_pool[:MAX_STALE_FALLBACK], api_key, fetched_at, deadline, clients))
        except Exception as exc:
            logger.warning("Stale-station fallback failed: %s", exc)
    if records:
        return {"status": "stale_only", "records": records, "searched_km": searched_km}
    if error:
        return {"status": error[0], "records": [], "searched_km": searched_km, "message": error[1]}
    return {"status": "none_found", "records": [], "searched_km": searched_km}


def _discover_stations(ground, now, deadline):
    """Live OpenAQ lookup with a widening radius, cached per 0.25 deg cell so nearby grounds and
    repeated requests (the app auto-refreshes every 5 minutes) do not hammer OpenAQ's rate limit."""
    key = geo_bucket(ground["lat"], ground["lon"])
    with _DISCOVERY_LOCKS_GUARD:
        lock = _DISCOVERY_LOCKS.setdefault(key, threading.Lock())
    with lock:  # grounds of one college share a cell: only the first one calls OpenAQ
        cached = _DISCOVERY_CACHE.get(key)
        if cached and time.time() < cached[0]:
            return cached[1]
        result = _discover_uncached(ground, now, deadline)
        ttl = {"ok": DISCOVERY_CACHE_SECONDS, "stale_only": DISCOVERY_EMPTY_CACHE_SECONDS,
               "none_found": DISCOVERY_EMPTY_CACHE_SECONDS, "no_api_key": 0, "timeout": 0
               }.get(result["status"], DISCOVERY_ERROR_CACHE_SECONDS)
        if ttl > 0:
            if len(_DISCOVERY_CACHE) >= DISCOVERY_CACHE_MAX_ENTRIES:
                _DISCOVERY_CACHE.pop(min(_DISCOVERY_CACHE, key=lambda k: _DISCOVERY_CACHE[k][0]), None)
            _DISCOVERY_CACHE[key] = (time.time() + ttl, result)
        return result


def _newer_record(a, b):
    try:
        return _parse_utc(a["reported_at"]) >= _parse_utc(b["reported_at"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return True


def _collect_observations(ground, now, deadline):
    """Find the best station evidence for one ground. Returns (observations, views, stale, lookup)."""
    try:
        records = _db_records(ground)
    except Exception:
        logger.exception("Station cache read failed for %s", ground["ground_id"])
        records = []
    observations, views, stale = _build_views(ground, now, records)
    lookup = {"status": "ok" if views else "none_found", "searched_km": DB_RADIUS_KM}
    if not views or views[0]["age_minutes"] > FRESH_ENOUGH_MINUTES:
        # Nothing recent in the cache: ask OpenAQ live, widening the radius until someone reports.
        try:
            found = _discover_stations(ground, now, deadline)
        except Exception:
            logger.exception("Live station lookup failed for %s", ground["ground_id"])
            found = {"status": "api_error", "records": [], "searched_km": 0,
                     "message": "Live station lookup failed unexpectedly."}
        merged = {str(r.get("station_id")): r for r in records}
        for rec in found["records"]:
            sid = str(rec.get("station_id"))
            if sid not in merged or _newer_record(rec, merged[sid]):
                merged[sid] = rec
        observations, views, stale = _build_views(ground, now, list(merged.values()))
        lookup = {k: v for k, v in found.items() if k != "records"}
        if views:
            lookup["status"] = "ok"
        elif stale and lookup["status"] not in ("stale_only",):
            lookup["status"] = "stale_only"
    return observations, views, stale, lookup


def _lookup_message(lookup):
    """Plain-language reason shown when no station reading is available."""
    status = lookup.get("status")
    if status == "no_api_key":
        return ("Live station lookup is not configured on the server (OPENAQ_API_KEY missing), "
                "so only the weather-air model estimate is shown.")
    if status in ("auth", "rate_limited", "api_error", "timeout"):
        return f"{lookup.get('message') or 'Station data is temporarily unavailable.'} Showing the model estimate instead; try again shortly."
    return evaluate_trust(None, None, lookup.get("searched_km"))["reason"]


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


def _build_slots(practice_date, start_hour, end_hour, now):
    """Hourly UTC slots of the IST window, minus hours that are over or have < 30 min left."""
    start_local = datetime.combine(practice_date, day_time(start_hour), IST)
    if end_hour == 24:
        end_local = datetime.combine(practice_date + timedelta(days=1), day_time(0), IST)
    else:
        end_local = datetime.combine(practice_date, day_time(end_hour), IST)
    slots, slot, end_utc = [], start_local.astimezone(UTC), end_local.astimezone(UTC)
    while slot < end_utc:
        slots.append(slot)
        slot += timedelta(hours=1)
    # H1: Exclude practice slots that have already ended or have < 30 min remaining
    return [s for s in slots if (s + timedelta(minutes=30)) >= now]


def _plan_ground_safe(ground, data, slots, now, deadline):
    """One broken ground must not turn the whole response into an error."""
    try:
        return _plan_ground(ground, data, slots, now, deadline)
    except Exception:
        logger.exception("Planning failed for ground %s", ground.get("ground_id"))
        return {"ground_id": ground["ground_id"], "ground_name": ground.get("ground_name", ground["ground_id"]),
                "lat": float(ground["lat"]), "lon": float(ground["lon"]),
                "college_distance_km": ground["college_distance_km"], "forecast_status": "unavailable",
                "skipped_hours": [s.isoformat().replace("+00:00", "Z") for s in slots],
                "station": None, "stations": [], "trust": "Model Only", "trust_weight": 0.0,
                "trust_reason": "This ground could not be evaluated right now. Please try again shortly.",
                "station_lookup": {"status": "error", "searched_km": None, "message": None},
                "model_estimate": None, "sports_advisory": None, "hourly_forecast": []}


def _plan_ground(ground, data, slots, now, deadline):
    observations, stations, stale_stations, lookup = _collect_observations(ground, now, deadline)
    total_weight = sum(item["weight"] for item in observations)
    trust_weight = min(1.0, total_weight)
    if stations:
        # H3: primary is highest-trust active station (stations already sorted by -trust_weight, distance_km)
        primary = stations[0]
        tier = primary["trust"]
        near = [s for s in stations if s["distance_km"] <= NEAR_RADIUS_KM]
        if near:
            closest = min(near, key=lambda s: s["distance_km"])
            reason = (
                f"{len(near)} active station(s) within {NEAR_RADIUS_KM:g} km; "
                f"primary is {primary['station_name']} ({primary['distance_km']:.1f} km, "
                f"{primary['age_minutes']} min ago; closest {closest['distance_km']:.1f} km)."
            )
        else:
            # Nothing close by: we widened the search so the user still sees a real reading.
            reason = f"No station within {NEAR_RADIUS_KM:g} km. {primary['station_name']}: {primary['trust_reason']}"
        station = {**primary, "pm25": float(primary["pm25"])}
    elif stale_stations:
        # H4: Surface stale nearby station honestly (weight=0, never used to bias forecast)
        nearest_stale = stale_stations[0]
        tier = "Model Only"
        hours_old = round(nearest_stale["age_minutes"] / 60, 1)
        reason = (
            f"Nearest station ({nearest_stale['station_name']}, {nearest_stale['distance_km']:.1f} km) "
            f"last reported {hours_old} hours ago (stale >{MAX_AGE_HOURS:g}h); using uncalibrated model."
        )
        station = {**nearest_stale, "pm25": float(nearest_stale["pm25"]), "stale": True}
    else:
        tier, reason, station = "Model Only", _lookup_message(lookup), None
    now_hour = now.replace(minute=0, second=0, microsecond=0)
    start = min(now_hour, slots[0])
    end = max(now_hour + timedelta(hours=1), slots[-1] + timedelta(hours=1))
    stored = _get_forecasts(ground, start, end)
    forecasts = {slot: stored.get(slot.replace(minute=0, second=0, microsecond=0))
                 for slot in slots if stored.get(slot.replace(minute=0, second=0, microsecond=0)) is not None}
    missing = set(slots) - set(forecasts)
    need_now = now_hour not in stored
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
    # So the user always sees *a* PM2.5 number, even with no station: the raw model value for now
    # (or the first forecast hour), clearly labelled as a model estimate in the UI.
    model_estimate = None
    try:
        if model_now is not None:
            est_pm, est_hour = model_now, now_hour
        elif hourly:
            est_pm, est_hour = hourly[0]["model_pm25"], _parse_utc(hourly[0]["hour"])
        else:
            est_pm = est_hour = None
        if est_pm is not None and math.isfinite(est_pm) and est_pm >= 0:
            est_aqi, est_category = pm25_to_cpcb_aqi(est_pm)
            model_estimate = {"pm25": round(est_pm, 2), "aqi": est_aqi, "aqi_category": est_category,
                              "hour": est_hour.isoformat().replace("+00:00", "Z")}
    except (ValueError, TypeError, KeyError):
        model_estimate = None
    return {"ground_id": ground["ground_id"], "ground_name": ground.get("ground_name", ground["ground_id"]),
            "lat": float(ground["lat"]), "lon": float(ground["lon"]),
            "college_distance_km": ground["college_distance_km"], "forecast_status": status,
            "skipped_hours": [h.isoformat().replace("+00:00", "Z") for h in missing],
            "station": station, "stations": stations, "trust": tier,
            "station_lookup": {"status": lookup.get("status"), "searched_km": lookup.get("searched_km"),
                               "message": (_lookup_message(lookup) if station is None else None)},
            "model_estimate": model_estimate,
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
        now = datetime.now(UTC)
        warnings = []
        slots = _build_slots(data["practice_date"], data["window_start_hour"], data["window_end_hour"], now)
        if not slots and data["practice_date_defaulted"]:
            # Today's window is over (e.g. it is 7 pm and the window was 2-6 pm): plan for tomorrow.
            data["practice_date"] += timedelta(days=1)
            slots = _build_slots(data["practice_date"], data["window_start_hour"], data["window_end_hour"], now)
            if slots:
                warnings.append("Today's practice window has already passed, so these results are for tomorrow.")
        if not slots:
            raise ValueError(
                "All requested practice hours for this date have already passed. "
                "Choose a later time window or tomorrow's date."
            )
        deadline = time.monotonic() + STATION_LOOKUP_BUDGET_SEC
        with ThreadPoolExecutor(max_workers=max(1, min(MAX_GROUNDS, len(grounds)))) as pool:
            results = list(pool.map(lambda g: _plan_ground_safe(g, data, slots, now, deadline), grounds))
        eligible = [g for g in results if g["college_distance_km"] <= data["max_travel_km"]]
        if results and not eligible:
            nearest = min(g["college_distance_km"] for g in results)
            warnings.append(
                f"No ground is within your {data['max_travel_km']:g} km travel limit "
                f"(the nearest is {nearest:g} km away). Increase 'Max Travel Distance' to get a ranking.")
        elif len(eligible) < len(results):
            warnings.append(f"{len(results) - len(eligible)} ground(s) are beyond your "
                            f"{data['max_travel_km']:g} km travel limit and were left out of the ranking.")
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
                   "rankings": rankings, "grounds": results, "warnings": warnings,
                   "forecast_status": "complete" if all(g["forecast_status"] == "complete" for g in results) else
                                     ("partial" if any(g["hourly_forecast"] for g in results) else "unavailable"),
                   "mode": "DYNAMODB"}
        return _response(200, payload, origin)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        return _response(400, {"error": str(exc)}, origin)
    except Exception:
        logger.exception("PLANNER_INTERNAL_ERROR")
        return _response(500, {"error": "Internal planner error."}, origin)
