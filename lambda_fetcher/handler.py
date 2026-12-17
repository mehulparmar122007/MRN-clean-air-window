"""EventBridge-triggered Lambda to ingest OpenAQ readings & Open-Meteo forecasts."""

import json
import os
from datetime import datetime, timezone


def lambda_handler(event, context):
    """Entrypoint triggered hourly by Amazon EventBridge."""
    # TODO (Person 2):
    # 1. Scan ClearAirGrounds from DynamoDB (boto3.resource("dynamodb")).
    # 2. For each ground, fetch OpenAQ v3 stations within 20 km using urllib.request
    #    with header {"X-API-Key": os.environ["OPENAQ_API_KEY"]}.
    # 3. Validate PM2.5 >= 0, compute AQI with shared.pm25_to_cpcb_aqi,
    #    and put_item into ClearAirStationReadings.
    # 4. Fetch Open-Meteo weather & air-quality hourly forecast for ground lat/lon
    #    and write hourly items into ClearAirForecasts.
    return {
        "statusCode": 200,
        "body": json.dumps(
            {
                "message": "Fetcher stub executed",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ),
    }
