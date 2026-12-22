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

## Station lookup (why a ground can show "Model Only")

For every ground the planner looks for the nearest PM2.5 station that reported in the last 12 hours:

1. **Cache** - DynamoDB stations within 20 km. A reading younger than 3 hours is used as-is.
2. **Live OpenAQ search** - otherwise it asks OpenAQ and **widens the search 25 -> 50 -> 100 -> 250 -> 500 km** (bounding-box query, PM2.5 stations only, nearest first) until a station reports. Results are cached per 0.25 degree cell for 30 minutes (10 minutes when nothing was found, 2 minutes after an API error) so the 5-minute auto-refresh and several grounds of one college do not exhaust OpenAQ's rate limit.
3. A station beyond 25 km is shown as a **distant reference** (`trust: Low`, `station.distant: true`). Its trust weight is tiny, so it barely changes the forecast; it is there so users can see regional air quality.
4. Only when nothing reports within 500 km does a ground fall back to `Model Only`. The response then carries `station_lookup.status` (`no_api_key`, `auth`, `rate_limited`, `api_error`, `timeout`, `none_found`, `stale_only`) and a plain-language `trust_reason`, plus `model_estimate` (Open-Meteo PM2.5/AQI for now) so the UI never shows an unexplained dash.

**Deployment checklist:** set `OPENAQ_API_KEY` on **this** Lambda (not only on the fetcher), Lambda timeout **30 s** (default is 3 s) and memory 512 MB, and `ALLOWED_ORIGINS` to the exact Amplify URL. Do not also configure CORS on the Function URL (duplicate headers make browsers reject the response).

The Function URL accepts `POST` and CORS preflight `OPTIONS`. It uses `sourceIp` from the Function URL request context for a 30-request/minute fixed-window limit. Configure Function URL CORS to the Amplify origin in deployment; the handler currently returns wildcard CORS headers for the public demo.

Request/response fields, IST semantics, and ranking formulas are defined in [the shared data contract](../docs/data_format.md). Missing forecast slots trigger an Open-Meteo fallback through the fetcher's HTTP client; absent slots are reported, not synthesized. Missing/stale stations fall back to the model-only trust path.
