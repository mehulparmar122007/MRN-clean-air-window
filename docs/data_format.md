# Shared Data Format & API Contracts

All three teammates should follow these exact field names so `frontend/`, `lambda_fetcher/`, and `lambda_planner/` integrate cleanly.

---

## 1. DynamoDB Tables

### `ClearAirGrounds`
Stores the college anchor and candidate cricket grounds.
- **Partition Key (`PK`)**: `college_id` (String, e.g. `"saurashtra-university-rajkot"`)
- **Sort Key (`SK`)**: `ground_id` (String, e.g. `"ground-a"`)
- **Attributes**:
  - `ground_name` (String)
  - `lat` (Number)
  - `lon` (Number)
  - `college_lat` (Number)
  - `college_lon` (Number)
  - `college_distance_km` (Number)

### `ClearAirStationReadings`
Stores real OpenAQ station measurements (allows latest lookup + historical trend).
- **Partition Key (`PK`)**: `station_id` (String, OpenAQ location ID)
- **Sort Key (`SK`)**: `reported_at` (String, ISO-8601 UTC e.g. `"2026-12-17T11:30:00Z"`)
- **Attributes**:
  - `station_name` (String)
  - `lat` (Number)
  - `lon` (Number)
  - `pm25` (Number, µg/m³)
  - `pm10` (Number | null)
  - `aqi` (Number, computed Indian CPCB AQI)
  - `aqi_category` (String: `"Good" | "Satisfactory" | "Moderate" | "Poor" | "Very Poor" | "Severe"`)
  - `fetched_at` (String, ISO-8601 UTC)

### `ClearAirForecasts`
Stores hourly Open-Meteo weather + modelled PM2.5 per ground.
- **Partition Key (`PK`)**: `ground_id` (String)
- **Sort Key (`SK`)**: `forecast_hour` (String, ISO-8601 UTC e.g. `"2026-12-17T15:00:00Z"`)
- **Attributes**:
  - `model_pm25` (Number)
  - `temp_c` (Number)
  - `wind_kmh` (Number)
  - `humidity_pct` (Number)

---

## 2. Frontend <-> `lambda_planner` JSON Contract

### Request (`POST` to Lambda Function URL)
```json
{
  "college_name": "Saurashtra University, Rajkot",
  "college_lat": 22.2904,
  "college_lon": 70.7429,
  "max_travel_km": 10,
  "window_start_hour": 14,
  "window_end_hour": 18,
  "grounds": [
    { "ground_id": "ground-a", "ground_name": "University Cricket Ground", "lat": 22.2940, "lon": 70.7460 },
    { "ground_id": "ground-b", "ground_name": "Race Course Ground", "lat": 22.2989, "lon": 70.7932 }
  ]
}
```

### Response (`200 OK`)
```json
{
  "generated_at": "2026-12-17T12:00:00Z",
  "best_pick": {
    "ground_id": "ground-a",
    "ground_name": "University Cricket Ground",
    "recommended_hour": "2026-12-17T14:00:00Z",
    "predicted_aqi": 142,
    "aqi_category": "Moderate",
    "trust": "High",
    "note": "Nearest station is 1.4 km away and reported 20 min ago. Afternoon wind improves dispersion."
  },
  "grounds": [
    {
      "ground_id": "ground-a",
      "ground_name": "University Cricket Ground",
      "lat": 22.2940,
      "lon": 70.7460,
      "college_distance_km": 0.5,
      "station": {
        "station_id": "12345",
        "station_name": "Kalawad Road CPCB",
        "distance_km": 1.4,
        "pm25": 92.4,
        "aqi": 209,
        "aqi_category": "Poor",
        "last_reported": "2026-12-17T11:40:00Z",
        "age_minutes": 20
      },
      "trust": "High",
      "trust_reason": "Station within 3 km and reported under 1 hour ago",
      "hourly_forecast": [
        {
          "hour": "2026-12-17T14:00:00Z",
          "model_pm25": 62.0,
          "corrected_pm25": 72.5,
          "predicted_aqi": 142,
          "temp_c": 26.5,
          "wind_kmh": 11.2,
          "score": 81.4
        }
      ]
    }
  ]
}
```
