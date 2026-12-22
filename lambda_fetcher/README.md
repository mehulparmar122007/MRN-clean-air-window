# Person 2 — `lambda_fetcher`

**AWS Services**: EventBridge (`rate(1 hour)`) -> AWS Lambda -> DynamoDB

## Responsibilities
1. Read registered grounds from `ClearAirGrounds` DynamoDB table.
2. For each ground, query OpenAQ v3 (`/v3/locations?coordinates=...&radius=25000&parameters_id=2` (PM2.5 stations only, nearest first)) using `OPENAQ_API_KEY` from environment variables.
3. Fetch latest PM2.5 / PM10 + `reported_at` timestamp, discard negative/invalid values, compute AQI via `shared.pm25_to_cpcb_aqi`, and write to `ClearAirStationReadings`.
4. Query Open-Meteo weather & air-quality forecast APIs for each ground's coordinates and write hourly predictions to `ClearAirForecasts`.

## Environment Variables (set in AWS Lambda Console)
- `OPENAQ_API_KEY`
- `DYNAMODB_GROUNDS_TABLE` (`ClearAirGrounds`)
- `DYNAMODB_READINGS_TABLE` (`ClearAirStationReadings`)
- `DYNAMODB_FORECASTS_TABLE` (`ClearAirForecasts`)


Note: this hourly job only covers grounds saved in `ClearAirGrounds`. Any other city is served on demand by `lambda_planner` (see its README).
