# Person 3 — `lambda_planner`

**AWS Services**: AWS Lambda (Function URL with CORS) <-> DynamoDB

## Responsibilities
1. Accept `POST` JSON requests from the Amplify frontend (see `docs/data_format.md`).
2. Save or look up grounds in `ClearAirGrounds` and calculate `college_distance_km` via `shared.haversine_km`.
3. Query `ClearAirStationReadings` for nearby stations (within 20 km) and compute reading age + trust tier via `shared.evaluate_trust`.
4. Query `ClearAirForecasts`, apply trust-weighted bias correction (`real_pm25 / model_pm25` fading over future hours), score `(ground, hour)` pairs, and return the ranked response + plain-language confidence note.

## Lambda Function URL Setup
- Auth type: `NONE` (public campus demo) with CORS enabled for your Amplify app domain.
