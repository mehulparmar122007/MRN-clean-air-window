# Shared Data Format & API Contracts

All three teammates should follow these exact field names and conventions so `frontend/`, `lambda_fetcher/`, and `lambda_planner/` integrate cleanly.

---

## 1. Decision Rules (Resolved Ambiguities)

| Topic | Decision |
| :--- | :--- |
| **`college_id`** | Included in request JSON as a lowercase slug (e.g. `"saurashtra-university-rajkot"`). If omitted, `lambda_planner` deterministically slugifies `college_name`. |
| **Ground source of truth** | The **request `grounds` array** is the source of truth for the current evaluation; `lambda_planner` upserts those grounds into `ClearAirGrounds` so `lambda_fetcher` refreshes them hourly. If `grounds` is omitted/empty, `lambda_planner` loads saved grounds from `ClearAirGrounds` by `college_id`. |
| **Timezone** | Captain-facing inputs (`practice_date`, `window_start_hour`, `window_end_hour`) are always **IST (`Asia/Kolkata`, UTC+05:30)**. All DynamoDB keys and JSON timestamps (`reported_at`, `fetched_at`, `hour`) are **ISO-8601 UTC (`Z`)**. |
| **Date** | Request accepts `"practice_date": "YYYY-MM-DD"` (IST). If omitted, defaults to **today in IST**. |
| **End hour boundary** | Half-open hourly slots **`[window_start_hour, window_end_hour)`**: `14` to `18` evaluates 1-hour slots starting at `14:00`, `15:00`, `16:00`, and `17:00` (ending at `18:00`; `18:00` start is **excluded**). |
| **Missing station** | `station: null`, `trust: "Model Only"`, `trust_weight: 0.0`, `r_blend: 1.0`. Still returns Open-Meteo's forecast with an explicit model-only warning. |
| **Missing forecast hour** | If `ClearAirForecasts` lacks requested hours, `lambda_planner` attempts an on-demand Open-Meteo fetch. Any still-missing hours are **skipped** (never fabricated) and listed in `skipped_hours` with `forecast_status: "partial"` or `"unavailable"`. |
| **Ranking score** | **Higher score = better window (`0`–`100`)**: `clamp(100 - 0.25*predicted_aqi - 2.0*college_distance_km - 12.0*(1 - trust_weight), 0, 100)`. |

---

## 2. DynamoDB Tables

### `ClearAirGrounds`
- **PK**: `college_id` (String) | **SK**: `ground_id` (String)
- **Attributes**: `ground_name`, `lat`, `lon`, `college_lat`, `college_lon`, `college_distance_km`

### `ClearAirStations` (Fast Geospatial Lookup — No Table Scans!)
- **PK**: `geo_bucket` (String, `0.25° × 0.25°` grid cell via `shared.geo_bucket(lat, lon)`, e.g. `"22.25_70.75"`)
- **SK**: `station_id` (String)
- **Attributes**: `station_name`, `lat`, `lon`, `last_reported_at`
- **Why:** `lambda_planner` finds all stations within 20 km using at most **9 `Query` calls** (`shared.neighbor_geo_buckets`) instead of scanning `ClearAirStationReadings`.

### `ClearAirStationReadings`
- **PK**: `station_id` (String) | **SK**: `reported_at` (String, ISO-8601 UTC from sensor)
- **Attributes**: `station_name`, `lat`, `lon`, `pm25`, `pm10`, `no2`, `o3`, `so2`, `co`, `aqi`, `aqi_category`, `dominant_pollutant`, `meets_cpcb_3_pollutant_rule`, `aqi_basis`, `fetched_at`

### `ClearAirForecasts`
- **PK**: `ground_id` (String) | **SK**: `forecast_hour` (String, ISO-8601 UTC)
- **Attributes**: `model_pm25`, `model_pm10`, `temp_c`, `wind_kmh`, `humidity_pct`

### `ClearAirRateLimits`
- **PK**: `rate_key` (String) | **Attributes**: `request_count` (Number), `ttl` (Number, DynamoDB TTL)

---

## 3. Frontend <-> `lambda_planner` JSON Contract

### Request (`POST` to Lambda Function URL)
```json
{
  "college_id": "saurashtra-university-rajkot",
  "college_name": "Saurashtra University, Rajkot",
  "college_lat": 22.2904,
  "college_lon": 70.7429,
  "practice_date": "2026-12-17",
  "timezone": "Asia/Kolkata",
  "window_start_hour": 14,
  "window_end_hour": 18,
  "max_travel_km": 10,
  "grounds": [
    { "ground_id": "ground-a", "ground_name": "University Cricket Ground", "lat": 22.2940, "lon": 70.7460 },
    { "ground_id": "ground-b", "ground_name": "Outskirts Ring Road Ground", "lat": 22.2450, "lon": 70.8210 },
    { "ground_id": "ground-c", "ground_name": "Rural Canal Ground", "lat": 22.1850, "lon": 70.6400 }
  ]
}
```
*(Validation limit: max 5 grounds per request.)*

### Response (`200 OK`)
- Forecast-hour AQI values are labeled with `"aqi_basis": "PM2.5-Only Sub-Index Estimate (incomplete for official CPCB AQI)"` whenever only modelled `PM2.5` is available, while station readings also report `meets_cpcb_3_pollutant_rule` and `dominant_pollutant`.
- See [frontend/src/mockData.json](file:///c:/Users/admin/Desktop/AMAZON-WINTER/frontend/src/mockData.json) for a full 3-ground sample response.
