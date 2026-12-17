# System Architecture — Clear Air Window

## Permitted AWS Services

Only four AWS services are used:
- **AWS Amplify** — Static/SPA frontend hosting + CI/CD from `main`.
- **AWS Lambda** — Serverless Python 3.12 backend (`lambda_fetcher` & `lambda_planner`).
- **Amazon EventBridge** — Scheduled hourly trigger (`rate(1 hour)`) for data ingestion.
- **Amazon DynamoDB** — NoSQL storage for grounds, real station readings, and hourly forecasts.

> **Why Lambda Function URL instead of API Gateway?**
> Since API Gateway is outside the 4-service stack, `lambda_planner` exposes an HTTPS **Lambda Function URL** with CORS enabled so the Amplify frontend can call it directly via `fetch()`.

## Architecture Flow

```text
[1] Background Ingestion (Every 1 Hour)
    EventBridge (rate(1 hour))
        └──► lambda_fetcher
                 ├──► OpenAQ v3 API (stations within 20 km -> PM2.5, last_reported)
                 ├──► Open-Meteo API (hourly temp, wind, humidity, modelled PM2.5)
                 └──► DynamoDB
                        ├── ClearAirStationReadings (PK: station_id, SK: reported_at)
                        └── ClearAirForecasts       (PK: ground_id,  SK: forecast_hour)

[2] Captain Request (Real-Time)
    Captain (Browser)
        └──► AWS Amplify (frontend/)
                 └──► Lambda Function URL (lambda_planner)
                          ├── Reads ClearAirGrounds, ClearAirStationReadings, ClearAirForecasts
                          ├── Computes college->ground & ground->station distances
                          ├── Scores reading trust (distance + reading age)
                          ├── Applies distance/freshness-weighted bias correction to forecast
                          └── Returns ranked (ground, hour) picks + plain-language confidence notes
```

## Key Design Decisions

1. **Pure Python Standard Library + `boto3` in Lambda**:
   - `boto3` is pre-installed in the AWS Lambda Python runtime.
   - Using `urllib.request`, `json`, `math`, and `datetime` avoids heavy `pandas`/`numpy` Lambda layers and keeps deployment zips tiny.
2. **Handling New/Uncached Grounds**:
   - When a captain adds a new ground, `lambda_planner` can save it to `ClearAirGrounds` and optionally perform a one-off OpenAQ + Open-Meteo lookup if no cached reading exists yet; EventBridge then keeps it updated hourly.
3. **Bias Correction Logic (Handling Distant/Stale Stations)**:
   - **High trust** (`<= 3 km` and `<= 1 hr` old): apply strong bias correction (`real_pm25 / model_pm25`) that decays over future forecast hours.
   - **Medium trust** (`3–8 km` or `1–3 hrs` old): blend the correction toward `1.0` (partial trust).
   - **Low trust** (`> 8 km` or `> 3 hrs` old): minimal/no correction (`rough estimate`) and surface an explicit warning note to the captain.
