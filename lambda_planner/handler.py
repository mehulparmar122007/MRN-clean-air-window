"""Function URL Lambda that ranks grounds & practice windows with trust scoring."""

import json
from datetime import datetime, timezone


def _cors_response(status_code: int, payload: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "POST,OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
        },
        "body": json.dumps(payload),
    }


def lambda_handler(event, context):
    """Entrypoint invoked by Amplify frontend via Lambda Function URL."""
    method = event.get("requestContext", {}).get("http", {}).get("method", "POST")
    if method == "OPTIONS":
        return _cors_response(200, {"ok": True})

    # TODO (Person 3):
    # 1. Parse JSON body (college coords, grounds list, preferred window).
    # 2. Load latest readings from ClearAirStationReadings & forecasts from ClearAirForecasts.
    # 3. Compute trust tier with shared.evaluate_trust(station_km, age_minutes).
    # 4. Apply trust-weighted bias correction to Open-Meteo hourly forecast.
    # 5. Score each (ground, hour) pair and return JSON matching docs/data_format.md.
    return _cors_response(
        200,
        {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "message": "Planner stub ready — replace with DynamoDB + bias correction logic.",
        },
    )
