"""DynamoDB persistence helpers for lambda_fetcher (boto3 + Decimal safe)."""

import os
from decimal import Decimal
from typing import Any, Dict, List

DEFAULT_RAJKOT_GROUNDS = [
    {
        "college_id": "saurashtra-university-rajkot",
        "ground_id": "saurashtra-university-ground",
        "ground_name": "Saurashtra University Cricket Ground",
        "lat": 22.2940,
        "lon": 70.7460,
    },
    {
        "college_id": "saurashtra-university-rajkot",
        "ground_id": "race-course-ground",
        "ground_name": "Race Course Cricket Ground",
        "lat": 22.2989,
        "lon": 70.7932,
    },
    {
        "college_id": "saurashtra-university-rajkot",
        "ground_id": "madhapar-ground",
        "ground_name": "Madhapar Sports Ground",
        "lat": 22.3320,
        "lon": 70.7680,
    },
]


def _to_dynamodb_item(data: Dict[str, Any]) -> Dict[str, Any]:
    """Convert Python floats to Decimal and drop None values cleanly where needed."""
    converted: Dict[str, Any] = {}
    for key, val in data.items():
        if val is None:
            continue
        if isinstance(val, float):
            converted[key] = Decimal(str(round(val, 4)))
        elif isinstance(val, dict):
            converted[key] = _to_dynamodb_item(val)
        else:
            converted[key] = val
    return converted


def _dynamodb_resource():
    import boto3

    region = os.environ.get("AWS_REGION", "ap-south-1")
    return boto3.resource("dynamodb", region_name=region)


def load_grounds(dry_run: bool = False) -> List[Dict[str, Any]]:
    """Load candidate grounds from ClearAirGrounds (or default Rajkot list in dry_run)."""
    if dry_run:
        return list(DEFAULT_RAJKOT_GROUNDS)

    table_name = os.environ.get("DYNAMODB_GROUNDS_TABLE", "ClearAirGrounds")
    table = _dynamodb_resource().Table(table_name)
    items: List[Dict[str, Any]] = []
    resp = table.scan()
    items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
        items.extend(resp.get("Items", []))

    return [
        {
            "college_id": item["college_id"],
            "ground_id": item["ground_id"],
            "ground_name": item.get("ground_name", item["ground_id"]),
            "lat": float(item["lat"]),
            "lon": float(item["lon"]),
        }
        for item in items
    ]


def save_station_and_reading(station_record: Dict[str, Any]) -> None:
    """Upsert station metadata in ClearAirStations and reading in ClearAirStationReadings."""
    ddb = _dynamodb_resource()
    stations_table = ddb.Table(os.environ.get("DYNAMODB_STATIONS_TABLE", "ClearAirStations"))
    readings_table = ddb.Table(
        os.environ.get("DYNAMODB_READINGS_TABLE", "ClearAirStationReadings")
    )

    stations_table.put_item(
        Item=_to_dynamodb_item(
            {
                "geo_bucket": station_record["geo_bucket"],
                "station_id": station_record["station_id"],
                "station_name": station_record["station_name"],
                "lat": station_record["lat"],
                "lon": station_record["lon"],
                "last_reported_at": station_record["reported_at"],
            }
        )
    )

    reading_item = {
        "station_id": station_record["station_id"],
        "reported_at": station_record["reported_at"],
        "station_name": station_record["station_name"],
        "lat": station_record["lat"],
        "lon": station_record["lon"],
        "aqi": station_record["aqi"],
        "aqi_category": station_record["aqi_category"],
        "dominant_pollutant": station_record["dominant_pollutant"],
        "meets_cpcb_3_pollutant_rule": station_record["meets_cpcb_3_pollutant_rule"],
        "aqi_basis": station_record["aqi_basis"],
        "fetched_at": station_record["fetched_at"],
    }
    reading_item.update(station_record["pollutants"])
    readings_table.put_item(Item=_to_dynamodb_item(reading_item))


def save_forecasts(ground_id: str, hourly_rows: List[Dict[str, Any]]) -> int:
    """Batch write hourly Open-Meteo forecasts for a ground into ClearAirForecasts."""
    ddb = _dynamodb_resource()
    table = ddb.Table(os.environ.get("DYNAMODB_FORECASTS_TABLE", "ClearAirForecasts"))
    with table.batch_writer() as batch:
        for row in hourly_rows:
            batch.put_item(Item=_to_dynamodb_item({"ground_id": ground_id, **row}))
    return len(hourly_rows)
