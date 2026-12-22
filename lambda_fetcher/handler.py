"""EventBridge-triggered Lambda to ingest OpenAQ readings & Open-Meteo forecasts."""

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

try:
    from lambda_fetcher.clients import (
        PM25_PARAMETER_ID,
        extract_station_pollutants,
        fetch_openaq_latest,
        fetch_openaq_locations,
        fetch_openmeteo_hourly,
    )
    from lambda_fetcher.storage import (
        load_grounds,
        save_forecasts,
        save_station_and_reading,
    )
except ImportError:
    from clients import (
        PM25_PARAMETER_ID,
        extract_station_pollutants,
        fetch_openaq_latest,
        fetch_openaq_locations,
        fetch_openmeteo_hourly,
    )
    from storage import (
        load_grounds,
        save_forecasts,
        save_station_and_reading,
    )

from shared import compute_cpcb_aqi, forecast_cell_id, geo_bucket, haversine_km, select_station_candidates

CLUSTER_REUSE_KM = 10.0
MAX_CENTERS_PER_RUN = 12
MAX_STATIONS_PER_RUN = 30
MAX_CELLS_PER_RUN = 25
SOFT_TIME_BUDGET_SEC = 85.0
FORECAST_TTL_SECONDS = 4 * 24 * 3600


def _cluster_search_centers(grounds: List[Dict[str, Any]]) -> List[Dict[str, float]]:
    """Reduce redundant OpenAQ /locations calls when grounds are within 5 km of each other."""
    centers: List[Dict[str, float]] = []
    for g in grounds:
        if any(haversine_km(g["lat"], g["lon"], c["lat"], c["lon"]) <= CLUSTER_REUSE_KM for c in centers):
            continue
        centers.append({"lat": g["lat"], "lon": g["lon"]})
    return centers


def _collect_station_readings(
    grounds: List[Dict[str, Any]],
    api_key: str,
    fetched_at: str,
    errors: List[str],
    deadline: float,
) -> List[Dict[str, Any]]:
    """Discover unique stations around grounds in parallel and compute CPCB AQI."""
    if not api_key:
        errors.append("OPENAQ_API_KEY is not set; skipping OpenAQ ingestion.")
        return []

    centers = _cluster_search_centers(grounds)[:MAX_CENTERS_PER_RUN]
    now = datetime.now(timezone.utc)
    # id -> candidate (nearest distance wins). PM2.5-capable stations only, nearest first, so the
    # per-run cap never throws away the closest stations in favour of arbitrary far ones.
    unique_locations: Dict[int, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = {
            pool.submit(fetch_openaq_locations, c["lat"], c["lon"], api_key, 25000, parameters_id=PM25_PARAMETER_ID): c
            for c in centers
        }
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                for cand in select_station_candidates(fut.result(), c["lat"], c["lon"], 25.0, now):
                    known = unique_locations.get(cand["id"])
                    if known is None or cand["distance_km"] < known["distance_km"]:
                        unique_locations[cand["id"]] = cand
            except Exception as exc:
                errors.append(f"OpenAQ locations failed for ({c['lat']}, {c['lon']}): {exc}")

    def _fetch_one(loc_id: int, loc_meta: Dict[str, Any]):
        latest_rows = fetch_openaq_latest(loc_id, api_key)
        parsed = extract_station_pollutants(loc_meta, latest_rows)
        if not parsed:
            return None
        aqi_info = compute_cpcb_aqi(parsed["pollutants"])
        return {
            **parsed,
            "geo_bucket": geo_bucket(parsed["lat"], parsed["lon"]),
            "aqi": aqi_info["aqi"],
            "aqi_category": aqi_info["category"],
            "dominant_pollutant": aqi_info["dominant_pollutant"],
            "meets_cpcb_3_pollutant_rule": aqi_info["meets_cpcb_3_pollutant_rule"],
            "aqi_basis": aqi_info["aqi_basis"],
            "fetched_at": fetched_at,
        }

    records: List[Dict[str, Any]] = []
    ranked = sorted(unique_locations.values(), key=lambda cand: cand["distance_km"])
    targets = [cand for cand in ranked if cand["fresh"] is not False][:MAX_STATIONS_PER_RUN]
    # Not a `with` block: leaving a `with` waits for every future, which would defeat the deadline.
    pool = ThreadPoolExecutor(max_workers=6)
    try:
        futs = {pool.submit(_fetch_one, cand["id"], cand["location"]): cand["id"] for cand in targets}
        remaining = max(0.0, deadline - time.monotonic())
        try:
            for fut in as_completed(futs, timeout=remaining):
                lid = futs[fut]
                try:
                    rec = fut.result()
                    if rec:
                        records.append(rec)
                except Exception as exc:
                    errors.append(f"OpenAQ latest failed for station {lid}: {exc}")
        except TimeoutError:
            errors.append("Stopped station fetch early to stay inside Lambda timeout.")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return records


def run_ingestion(dry_run: bool = False) -> Dict[str, Any]:
    """Run full ingestion pipeline; when dry_run=True, skips DynamoDB writes and returns preview."""
    deadline = time.monotonic() + SOFT_TIME_BUDGET_SEC
    fetched_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    errors: List[str] = []
    grounds = load_grounds(dry_run=dry_run)

    if not grounds:
        return {"fetched_at": fetched_at, "grounds_count": 0, "stations_saved": 0, "forecasts_saved": 0, "errors": errors}

    api_key = os.environ.get("OPENAQ_API_KEY", "").strip()
    station_records = _collect_station_readings(grounds, api_key, fetched_at, errors, deadline)

    stations_saved = 0
    if not dry_run:
        for rec in station_records:
            try:
                save_station_and_reading(rec)
                stations_saved += 1
            except Exception as exc:
                errors.append(f"DynamoDB station write failed for {rec['station_id']}: {exc}")

    forecasts_saved = 0
    forecast_previews: List[Dict[str, Any]] = []
    # C3: forecasts are keyed by ROUNDED COORDINATES (~1 km), not by user-chosen ground_id,
    # so callers cannot overwrite each other and many grounds in one area share one fetch.
    cells: Dict[str, Dict[str, Any]] = {}
    for ground in grounds:
        cells.setdefault(forecast_cell_id(ground["lat"], ground["lon"]), ground)
    if len(cells) > MAX_CELLS_PER_RUN:
        errors.append(
            f"{len(cells)} forecast cells found; refreshing first {MAX_CELLS_PER_RUN} to stay within Lambda timeout."
        )
    expires_at = int(datetime.now(timezone.utc).timestamp()) + FORECAST_TTL_SECONDS
    cell_items = list(cells.items())[:MAX_CELLS_PER_RUN]
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {
            pool.submit(fetch_openmeteo_hourly, g["lat"], g["lon"], 3): cell_id
            for cell_id, g in cell_items
        }
        for fut in as_completed(futs):
            if time.monotonic() > deadline:
                errors.append("Stopped forecast fetch early to stay inside Lambda timeout.")
                break
            cell_id = futs[fut]
            try:
                hourly_rows = fut.result()
                if dry_run:
                    forecast_previews.append(
                        {
                            "ground_id": cell_id,
                            "hours_count": len(hourly_rows),
                            "sample_hour": hourly_rows[0] if hourly_rows else None,
                        }
                    )
                else:
                    stamped = [{**row, "ttl": expires_at} for row in hourly_rows]
                    forecasts_saved += save_forecasts(cell_id, stamped)
            except Exception as exc:
                errors.append(f"Forecast failed for {cell_id}: {exc}")

    result: Dict[str, Any] = {
        "dry_run": dry_run,
        "fetched_at": fetched_at,
        "grounds_count": len(grounds),
        "stations_discovered": len(station_records),
        "stations_saved": stations_saved,
        "forecasts_saved": forecasts_saved,
        "errors": errors,
    }
    if dry_run:
        result["stations_preview"] = station_records
        result["forecasts_preview"] = forecast_previews
    return result


def lambda_handler(event, context):
    """Entrypoint triggered hourly by Amazon EventBridge."""
    dry_run = bool((event or {}).get("dry_run", False)) or os.environ.get("DRY_RUN") == "1"
    summary = run_ingestion(dry_run=dry_run)
    return {"statusCode": 200, "body": json.dumps(summary)}


def _load_local_env() -> None:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


if __name__ == "__main__":
    if "--dry-run" in sys.argv:
        os.environ["DRY_RUN"] = "1"
    _load_local_env()
    out = run_ingestion(dry_run=os.environ.get("DRY_RUN") == "1")
    print(json.dumps(out, indent=2))
