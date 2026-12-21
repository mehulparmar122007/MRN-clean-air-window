# `lambda_planner`

AWS Lambda Function URL handler for the Clear Air Window planner. It validates the frontend contract, applies per-IP DynamoDB rate limiting, upserts request grounds (or loads saved grounds for the college), and returns IST-window rankings from persisted forecasts and station observations.

## Runtime configuration

Deploy `handler.lambda_handler` with the repository's shared helpers and `lambda_fetcher/clients.py` alongside it (the packaging script does this). The Lambda execution role needs `Query`, `PutItem`, and `UpdateItem` on these tables:

| Environment variable | Default table |
| --- | --- |
| `DYNAMODB_GROUNDS_TABLE` | `ClearAirGrounds` |
| `DYNAMODB_STATIONS_TABLE` | `ClearAirStations` |
| `DYNAMODB_READINGS_TABLE` | `ClearAirStationReadings` |
| `DYNAMODB_FORECASTS_TABLE` | `ClearAirForecasts` |
| `DYNAMODB_RATE_LIMITS_TABLE` | `ClearAirRateLimits` |

The Function URL accepts `POST` and CORS preflight `OPTIONS`. It uses `sourceIp` from the Function URL request context for a 30-request/minute fixed-window limit. Configure Function URL CORS to the Amplify origin in deployment; the handler currently returns wildcard CORS headers for the public demo.

Request/response fields, IST semantics, and ranking formulas are defined in [the shared data contract](../docs/data_format.md). Missing forecast slots trigger an Open-Meteo fallback through the fetcher's HTTP client; absent slots are reported, not synthesized. Missing/stale stations fall back to the model-only trust path.
