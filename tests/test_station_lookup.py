"""Offline tests for the planner's station lookup (no AWS, no network)."""
import io
import json
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from lambda_fetcher import clients
from lambda_planner import handler
from shared import station_trust_weight

UTC = timezone.utc
NOW = datetime(2026, 12, 22, 8, 30, tzinfo=UTC)  # 14:00 IST
PUNE = (18.5199, 73.8522)
GROUND = {"ground_id": "g1", "ground_name": "Shivaji Stadium", "lat": 18.5204, "lon": 73.8567}


class FixedDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


class FakeTable:
    def __init__(self, name, db):
        self.name, self.db = name, db

    def query(self, KeyConditionExpression=None, ExpressionAttributeValues=None,
              ScanIndexForward=True, Limit=None, ExclusiveStartKey=None):
        v, rows = ExpressionAttributeValues, self.db.setdefault(self.name, [])
        if self.name == "ClearAirStations":
            items = [r for r in rows if r["geo_bucket"] == v[":bucket"]]
        elif self.name == "ClearAirStationReadings":
            items = sorted((r for r in rows if r["station_id"] == v[":sid"]),
                           key=lambda r: r["reported_at"], reverse=not ScanIndexForward is False)
            items = items[:Limit] if Limit else items
        else:
            items = []
        return {"Items": items}

    def put_item(self, Item):
        self.db.setdefault(self.name, []).append(Item)

    def update_item(self, **kwargs):
        return {}


def iso(dt):
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def location(loc_id, lat, lon, last=None, unit="µg/m³", param="pm25"):
    loc = {"id": loc_id, "name": f"Station {loc_id}", "coordinates": {"latitude": lat, "longitude": lon},
           "sensors": [{"id": loc_id * 10, "parameter": {"name": param, "units": unit}}]}
    if last is not None:
        loc["datetimeLast"] = {"utc": iso(last)}
    return loc


def latest(loc_id, value, when):
    return [{"sensorsId": loc_id * 10, "value": value, "datetime": {"utc": iso(when)}}]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    db = {}
    monkeypatch.setattr(handler, "datetime", FixedDT)
    monkeypatch.setattr(handler, "_table", lambda env_name, default: FakeTable(default, db))
    monkeypatch.setenv("OPENAQ_API_KEY", "test-key")
    handler._DISCOVERY_CACHE.clear()
    handler._FORECAST_CACHE.clear()
    handler._THREAD_LOCAL.__dict__.clear()
    rows = []
    t = datetime(2026, 12, 21, 0, tzinfo=UTC)
    while t < datetime(2026, 12, 26, tzinfo=UTC):
        rows.append({"forecast_hour": iso(t), "model_pm25": 40.0, "model_pm10": 60.0,
                     "temp_c": 25.0, "wind_kmh": 6.0, "humidity_pct": 50.0})
        t += timedelta(hours=1)
    monkeypatch.setattr(clients, "fetch_openmeteo_hourly", lambda lat, lon, days=3, **kw: rows)
    monkeypatch.setattr(clients, "fetch_openmeteo_hourly", lambda lat, lon, forecast_days=3: rows)
    return db


def run(grounds=None, **overrides):
    body = {"college_name": "COEP Pune", "college_lat": PUNE[0], "college_lon": PUNE[1],
            "grounds": grounds if grounds is not None else [GROUND], "max_travel_km": 10}
    body.update(overrides)
    resp = handler.lambda_handler({"body": json.dumps(body), "headers": {"origin": "http://localhost:5173"},
                                   "requestContext": {"http": {"method": "POST", "sourceIp": "1.2.3.4"}}}, None)
    return resp["statusCode"], json.loads(resp["body"])


def install_openaq(monkeypatch, stations):
    """stations: list of (id, lat, lon, value, age_minutes, unit). Honours bbox like the real API."""
    calls = {"locations": 0, "latest": 0}

    def fake_locations(bbox, api_key, **kw):
        calls["locations"] += 1
        min_lon, min_lat, max_lon, max_lat = bbox
        return [location(i, la, lo, last=NOW - timedelta(minutes=age), unit=unit)
                for i, la, lo, _v, age, unit in stations if min_lat <= la <= max_lat and min_lon <= lo <= max_lon]

    def fake_latest(loc_id, api_key, **kw):
        calls["latest"] += 1
        for i, _la, _lo, value, age, _unit in stations:
            if i == loc_id:
                return latest(i, value, NOW - timedelta(minutes=age))
        return []

    monkeypatch.setattr(clients, "fetch_openaq_locations_bbox", fake_locations)
    monkeypatch.setattr(clients, "fetch_openaq_latest", fake_latest)
    return calls


def test_widens_search_until_a_station_is_found(monkeypatch):
    # The only reporting station is ~50 km north of the ground: the old 20 km rule saw nothing.
    calls = install_openaq(monkeypatch, [(11, GROUND["lat"] + 0.46, GROUND["lon"], 88.0, 20, "µg/m³")])
    status, out = run()
    ground = out["grounds"][0]
    assert status == 200
    assert ground["station"]["pm25"] == 88.0
    assert 50 < ground["station"]["distance_km"] < 55
    assert ground["station"]["distant"] is True
    assert ground["trust"] == "Low"
    assert "Distant reference" in ground["trust_reason"]
    assert ground["station_lookup"]["searched_km"] == 100
    assert ground["station"]["pm25"] != ground["model_estimate"]["pm25"]
    assert ground["hourly_forecast"], "forecast must still be produced"
    assert calls["locations"] == 3  # 25, 50 then 100 km


def test_distant_station_barely_moves_the_forecast(monkeypatch):
    install_openaq(monkeypatch, [(11, GROUND["lat"] + 0.46, GROUND["lon"], 200.0, 20, "µg/m³")])
    _, out = run()
    hour = out["grounds"][0]["hourly_forecast"][0]
    assert abs(hour["corrected_pm25"] - hour["model_pm25"]) < 1.0


def test_nearby_station_is_trusted_and_used(monkeypatch):
    install_openaq(monkeypatch, [(12, GROUND["lat"] + 0.01, GROUND["lon"], 66.0, 10, "µg/m³")])
    _, out = run()
    ground = out["grounds"][0]
    assert ground["trust"] == "High"
    assert ground["station"]["distant"] is False
    assert ground["station_lookup"]["searched_km"] == 25


def test_greek_mu_units_are_accepted(monkeypatch):
    install_openaq(monkeypatch, [(13, GROUND["lat"] + 0.01, GROUND["lon"], 70.0, 10, "μg/m³")])
    _, out = run()
    assert out["grounds"][0]["station"]["pm25"] == 70.0


def test_missing_api_key_is_explained(monkeypatch):
    monkeypatch.delenv("OPENAQ_API_KEY")
    _, out = run()
    ground = out["grounds"][0]
    assert ground["trust"] == "Model Only"
    assert ground["station_lookup"]["status"] == "no_api_key"
    assert "OPENAQ_API_KEY" in ground["trust_reason"]
    assert ground["model_estimate"]["pm25"] == 40.0  # the user still sees a PM2.5 number


def test_rate_limit_is_explained_and_not_retried_every_request(monkeypatch):
    calls = {"n": 0}

    def boom(*a, **kw):
        calls["n"] += 1
        raise urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(b""))

    monkeypatch.setattr(clients, "fetch_openaq_locations_bbox", boom)
    _, out = run()
    assert out["grounds"][0]["station_lookup"]["status"] == "rate_limited"
    assert "rate-limiting" in out["grounds"][0]["trust_reason"]
    run()
    assert calls["n"] == 1  # second request is served from the short error cache


def test_nothing_within_500km_says_so(monkeypatch):
    install_openaq(monkeypatch, [])
    _, out = run()
    ground = out["grounds"][0]
    assert ground["station_lookup"]["status"] == "none_found"
    assert ground["station_lookup"]["searched_km"] == 500
    assert "within 500 km" in ground["trust_reason"]
    assert ground["model_estimate"] is not None


def test_stale_only_stations_are_shown_but_marked_stale(monkeypatch):
    install_openaq(monkeypatch, [(14, GROUND["lat"] + 0.05, GROUND["lon"], 90.0, 60 * 30, "µg/m³")])
    _, out = run()
    ground = out["grounds"][0]
    assert ground["station"]["stale"] is True
    assert ground["trust"] == "Model Only"
    assert "stale" in ground["trust_reason"]
    assert ground["trust_weight"] == 0


def test_grounds_of_one_college_share_one_lookup(monkeypatch):
    calls = install_openaq(monkeypatch, [(15, GROUND["lat"] + 0.02, GROUND["lon"], 60.0, 5, "µg/m³")])
    grounds = [dict(GROUND, ground_id=f"g{i}", ground_name=f"G{i}", lat=GROUND["lat"] + i * 0.003) for i in range(4)]
    _, out = run(grounds)
    assert all(g["station"] and g["station"]["pm25"] == 60.0 for g in out["grounds"])
    assert calls["locations"] == 1 and calls["latest"] == 1


def test_cached_fresh_db_station_needs_no_live_call(monkeypatch, env):
    calls = install_openaq(monkeypatch, [])
    bucket = handler.geo_bucket(GROUND["lat"], GROUND["lon"])
    env["ClearAirStations"] = [{"geo_bucket": bucket, "station_id": "77", "station_name": "Cached",
                                "lat": GROUND["lat"] + 0.01, "lon": GROUND["lon"]}]
    env["ClearAirStationReadings"] = [{"station_id": "77", "reported_at": iso(NOW - timedelta(minutes=15)),
                                       "lat": GROUND["lat"] + 0.01, "lon": GROUND["lon"], "pm25": 55.0}]
    _, out = run()
    assert out["grounds"][0]["station"]["station_name"] == "Cached"
    assert calls["locations"] == 0


def test_one_failing_ground_does_not_break_the_response(monkeypatch):
    install_openaq(monkeypatch, [])
    real = handler._plan_ground

    def flaky(ground, *a, **kw):
        if ground["ground_id"] == "bad":
            raise RuntimeError("boom")
        return real(ground, *a, **kw)

    monkeypatch.setattr(handler, "_plan_ground", flaky)
    status, out = run([GROUND, dict(GROUND, ground_id="bad", ground_name="Bad")])
    assert status == 200
    assert {g["ground_id"] for g in out["grounds"]} == {"g1", "bad"}
    assert next(g for g in out["grounds"] if g["ground_id"] == "bad")["forecast_status"] == "unavailable"


def test_window_that_has_passed_rolls_to_tomorrow(monkeypatch):
    install_openaq(monkeypatch, [])
    # now is 14:00 IST; a 09:00-12:00 window is over, no date given -> tomorrow
    status, out = run(window_start_hour=9, window_end_hour=12)
    assert status == 200
    assert out["practice_date"] == "2026-12-23"
    assert any("tomorrow" in w for w in out["warnings"])


def test_explicit_past_window_is_still_rejected(monkeypatch):
    install_openaq(monkeypatch, [])
    status, out = run(window_start_hour=9, window_end_hour=12, practice_date="2026-12-22")
    assert status == 400 and "already passed" in out["error"]


def test_all_grounds_too_far_gives_a_warning(monkeypatch):
    install_openaq(monkeypatch, [])
    _, out = run(max_travel_km=0.1)
    assert out["best_pick"] is None
    assert any("travel limit" in w for w in out["warnings"])


def test_rate_limit_table_outage_does_not_block_users(monkeypatch):
    install_openaq(monkeypatch, [])

    def down(*a, **kw):
        raise RuntimeError("dynamodb unavailable")

    monkeypatch.setattr(handler, "_bump_counter", down)
    status, _ = run()
    assert status == 200


def test_bad_input_gives_clear_errors():
    assert run(college_lat="abc")[1]["error"].startswith("The college location")
    assert "inside India" in run(college_lat=51.5, college_lon=-0.12)[1]["error"]


def test_very_far_station_is_active_not_stale(monkeypatch):
    # ~111 km away the trust weight rounds to 0, but the reading is fresh: it must be shown as a
    # live (distant) reading, not mislabelled "stale".
    install_openaq(monkeypatch, [(16, GROUND["lat"] + 1.0, GROUND["lon"], 120.0, 15, "µg/m³")])
    _, out = run()
    ground = out["grounds"][0]
    assert ground["station"]["pm25"] == 120.0
    assert not ground["station"].get("stale")
    assert ground["station"]["distant"] is True
    assert ground["trust"] == "Low"
    assert ground["station_lookup"]["searched_km"] == 250


def test_trust_weight_basics():
    assert station_trust_weight(70, 10) > 0
    assert station_trust_weight(501, 10) == 0
    assert station_trust_weight(5, 13 * 60) == 0


def test_fetcher_orders_stations_nearest_first_and_skips_non_pm25(monkeypatch):
    from lambda_fetcher import handler as fetcher
    seen = []
    locs = [location(1, 22.30, 70.80), location(2, 22.60, 70.80),
            dict(location(3, 22.295, 70.80), sensors=[{"id": 30, "parameter": {"name": "no2", "units": "ppb"}}])]
    monkeypatch.setattr(fetcher, "fetch_openaq_locations", lambda *a, **kw: locs)
    monkeypatch.setattr(fetcher, "fetch_openaq_latest", lambda lid, key: seen.append(lid) or latest(lid, 50.0, datetime.now(UTC)))
    errors = []
    recs = fetcher._collect_station_readings([{"lat": 22.294, "lon": 70.80, "ground_id": "x"}], "k",
                                             "2026-12-22T08:30:00Z", errors, __import__("time").monotonic() + 30)
    assert seen == [1]  # station 2 is beyond 25 km, station 3 has no PM2.5 sensor
    assert [r["station_id"] for r in recs] == ["1"]
