
"""Function URL Lambda that ranks grounds & practice windows with trust scoring."""

import json  
import logging  # Records debugging information and calculation results.
import math 
from datetime import datetime, timedelta, timezone 

from shared.geo import haversine_km  
from shared.trust import evaluate_trust 


# Configure the Lambda logger so messages appear in Amazon CloudWatch Logs.
logger = logging.getLogger()
logger.setLevel(logging.INFO)


# Temporary configuration used until DynamoDB integration is implemented.
MOCK_STATION_PM25 = 92.4  # Temporary real-world station PM2.5 measurement in µg/m³.
MOCK_STATION_AGE_MINUTES = 20  # Temporary age of the station measurement.
MOCK_STATION_ID = "MOCK-STATION-001"  # Temporary station identifier.
MOCK_STATION_NAME = "Temporary Air Quality Station"  # Temporary station name.


def _log(label: str, data: dict) -> None:
    """Write structured JSON logs for debugging and monitoring."""
    logger.info("%s | %s", label, json.dumps(data, default=str))


def _cors_response(status_code: int, payload: dict) -> dict:
    """Create a Lambda Function URL response with CORS headers."""
    return {
        "statusCode": status_code,  
        "headers": { 
            "Content-Type": "application/json", 
            "Access-Control-Allow-Origin": "*",  
            "Access-Control-Allow-Methods": "POST,OPTIONS",  
            "Access-Control-Allow-Headers": "Content-Type",  
        },
        "body": json.dumps(payload),  # Converts the response dictionary into JSON.
    }


def _parse_request(event: dict) -> dict:
    """Extract and validate the frontend request."""
    body = event.get("body")  # Retrieves the request body.
    if not body:
        raise ValueError("Request body is missing.")

    if event.get("isBase64Encoded"):  # Checks whether the body is Base64 encoded.
        import base64  
        body = base64.b64decode(body).decode("utf-8") 

    data = json.loads(body) if isinstance(body, str) else body  # Parses JSON or accepts a dictionary.

    required = ["college_name", "college_lat", "college_lon", "grounds"]  
    missing = [field for field in required if field not in data]  # Finds missing request fields.
    if missing:
        raise ValueError(f"Missing required fields: {missing}")

    if not isinstance(data["grounds"], list) or not data["grounds"]:  
        raise ValueError("'grounds' must be a non-empty list.")

    college_lat = float(data["college_lat"])  
    college_lon = float(data["college_lon"])  

    #Validating coordinates
    haversine_km(college_lat, college_lon, college_lat, college_lon) 

    for ground in data["grounds"]:  
        for field in ("ground_id", "ground_name", "lat", "lon"):  
            if field not in ground:
                raise ValueError(f"Ground {ground} is missing required field: {field}")
        haversine_km(college_lat, college_lon, float(ground["lat"]), float(ground["lon"]))  


    data["college_lat"] = college_lat  
    data["college_lon"] = college_lon  
    data["max_travel_km"] = float(data.get("max_travel_km", 10))  # default travel limit.
    data["window_start_hour"] = int(data.get("window_start_hour", 14))  # default start hour.
    data["window_end_hour"] = int(data.get("window_end_hour", 18))  # default end hour.

    # Time Validation
    if not 0 <= data["window_start_hour"] <= 23: 
        raise ValueError("window_start_hour must be between 0 and 23.")

    if not 0 <= data["window_end_hour"] <= 23:  
        raise ValueError("window_end_hour must be between 0 and 23.")

    if data["max_travel_km"] < 0:  
        raise ValueError("max_travel_km cannot be negative.")

    return data  # Returns the validated request.


def _pm25_to_aqi(pm25: float) -> int:
    """Convert PM2.5 into an approximate Indian CPCB AQI value."""
    breakpoints = [  # Defines CPCB PM2.5 concentration and AQI ranges.
        (0, 30, 0, 50),
        (31, 60, 51, 100),
        (61, 90, 101, 200),
        (91, 120, 201, 300),
        (121, 250, 301, 400),
        (251, 500, 401, 500),
    ]

    pm25 = max(0, pm25)  # Prevents negative PM2.5 concentrations.

    for bp_low, bp_high, aqi_low, aqi_high in breakpoints:  # Searches for the matching breakpoint.
        if bp_low <= pm25 <= bp_high: 
            aqi = ((aqi_high - aqi_low) / (bp_high - bp_low)) * (pm25 - bp_low) + aqi_low  # Interpolates AQI.
            return round(aqi) 
    return 500  # Caps concentrations above the defined ranges at AQI 500.


def _aqi_category(aqi: int) -> str:
    """Return the Indian AQI category for an AQI value."""
    if aqi <= 50:
        return "Good"
    if aqi <= 100: 
        return "Satisfactory"
    if aqi <= 200:
        return "Moderate"
    if aqi <= 300: 
        return "Poor"
    if aqi <= 400: 
        return "Very Poor"
    return "Severe" 


def _generate_forecast_hours(start_hour: int, end_hour: int) -> list:
    """Generate upcoming UTC forecast hours inside the requested daily window."""
    now = datetime.now(timezone.utc)  # Gets the current UTC time.
    current_hour = now.replace(minute=0, second=0, microsecond=0)  

    forecasts = []  # Creates the forecast-hour collection.

    for offset in range(48):  # Looks ahead across the next 48 hours.
        forecast_time = current_hour + timedelta(hours=offset)  
        if start_hour <= forecast_time.hour <= end_hour:
            forecasts.append(forecast_time)  # Adds matching hours to the collection.

    return forecasts 


def _mock_station(ground: dict, index: int) -> dict:
    """Generate temporary station data for a ground."""
    station = {  # Creates a temporary station record.
        "station_id": MOCK_STATION_ID,  # Uses the temporary station ID.
        "station_name": MOCK_STATION_NAME,  # Uses the temporary station name.
        "lat": float(ground["lat"]) + 0.01,  # Places the mock station near the ground.
        "lon": float(ground["lon"]) + 0.01,  # Places the mock station near the ground.
        "pm25": MOCK_STATION_PM25 + (index * 3),  # Varies PM2.5 slightly for each ground.
        "last_reported": (datetime.now(timezone.utc) - timedelta(minutes=MOCK_STATION_AGE_MINUTES)).isoformat(),  # Creates a recent timestamp.
        "age_minutes": MOCK_STATION_AGE_MINUTES,  # Stores the mock reading age.
    }

    return station  # Returns the temporary station record.


def _mock_forecast(ground: dict, index: int, forecast_time: datetime, offset: int) -> dict:
    """Generate temporary Open-Meteo forecast data."""
    return {  # Returns one temporary hourly forecast.
        "hour": forecast_time.isoformat().replace("+00:00", "Z"),  # Stores the UTC forecast timestamp.
        "model_pm25": 55.0 + (index * 4) + (offset * 1.5),  # Simulates modelled PM2.5.
        "temp_c": 25.0 + (index * 0.5),  # Simulates temperature.
        "wind_kmh": 8.0 + (offset % 5),  # Simulates wind speed.
        "humidity_pct": 55.0 + (offset % 10),  # Simulates relative humidity.
    }


def _calculate_score(predicted_aqi: int, wind_kmh: float, temp_c: float, college_distance_km: float) -> float:
    """Calculate a temporary practice suitability score."""
    air_score = 100 - (predicted_aqi * 0.25)        # Rewards lower predicted AQI.
    wind_score = min(wind_kmh, 10) * 0.8            # Rewards moderate wind for pollutant dispersion.
    temperature_penalty = abs(temp_c - 28) * 0.5    # Penalizes temperatures away from 28 degrees Celsius.
    distance_penalty = college_distance_km * 1.5    # Penalizes grounds farther from the college.
    total_score = air_score + wind_score - temperature_penalty - distance_penalty  # Combines the temporary scoring factors.
    return round(total_score, 2)  


def _plan_ground(ground: dict, request_data: dict, forecast_hours: list, index: int) -> dict:
    """Calculate trust, corrected forecasts and rankings for one ground."""

    college_distance = haversine_km(  
        request_data["college_lat"], 
        request_data["college_lon"], 
        float(ground["lat"]),  
        float(ground["lon"]), 
    )

    station = _mock_station(ground, index)  # Gets temporary station data.

    station_distance = haversine_km( 
        float(ground["lat"]),  
        float(ground["lon"]),
        station["lat"], 
        station["lon"],  
    )

    trust_result = evaluate_trust(  # Evaluates station reliability.
        station_distance, 
        station["age_minutes"], 
    )

    trust = trust_result["trust"]  # Extracts the trust tier.
    trust_weight = trust_result["weight"]  # Extracts the trust correction weight.

    _log("GROUND_INPUT", {  # Logs the ground and station input values.
        "ground": ground, 
        "college_distance_km": college_distance, 
        "station": station,
        "station_distance_km": station_distance,
        "trust_result": trust_result, 
    })

    hourly_results = []  # Stores all hourly results for this ground.

    for offset, forecast_time in enumerate(forecast_hours):  # Processes every requested forecast hour.
        forecast = _mock_forecast(ground, index, forecast_time, offset)  # Generates temporary forecast data.
        model_pm25 = forecast["model_pm25"]  
        real_pm25 = station["pm25"]

        bias_ratio = real_pm25 / max(model_pm25, 0.1) 
        hours_ahead = max(0, (forecast_time - datetime.now(timezone.utc)).total_seconds() / 3600)  
        decay = math.exp(-hours_ahead / 12) 
        effective_weight = trust_weight * decay  
        correction_factor = 1 + ((bias_ratio - 1) * effective_weight)  
        corrected_pm25 = max(0, model_pm25 * correction_factor)  
        predicted_aqi = _pm25_to_aqi(corrected_pm25)  
        category = _aqi_category(predicted_aqi)  

        score = _calculate_score(  
            predicted_aqi,  
            forecast["wind_kmh"],  
            forecast["temp_c"],  
            college_distance,  
        )

        hourly_result = {  # Creates the complete hourly result.
            "hour": forecast["hour"],  
            "model_pm25": round(model_pm25, 2),  
            "corrected_pm25": round(corrected_pm25, 2),  
            "predicted_aqi": predicted_aqi,  
            "aqi_category": category,  
            "temp_c": forecast["temp_c"],  
            "wind_kmh": forecast["wind_kmh"],  
            "humidity_pct": forecast["humidity_pct"],
            "bias_ratio": round(bias_ratio, 4), 
            "decay": round(decay, 4), 
            "effective_weight": round(effective_weight, 4), 
            "correction_factor": round(correction_factor, 4),  
            "score": score,  # Records suitability score.
        }

        hourly_results.append(hourly_result)  

        _log("HOURLY_CALCULATION", {  # Logs every intermediate hourly calculation.
            "ground_id": ground["ground_id"],  
            "forecast_input": forecast,  
            "station_pm25": real_pm25, 
            "trust": trust, 
            "trust_weight": trust_weight,  
            "bias_ratio": bias_ratio,  
            "hours_ahead": hours_ahead,
            "decay": decay,
            "effective_weight": effective_weight, 
            "correction_factor": correction_factor, 
            "corrected_pm25": corrected_pm25, 
            "predicted_aqi": predicted_aqi,  
            "score": score, 
        })

    return {  # Returns all calculated information for this ground.
        "ground_id": ground["ground_id"], 
        "ground_name": ground["ground_name"],  
        "lat": float(ground["lat"]),
        "lon": float(ground["lon"]),  
        "college_distance_km": college_distance,  
        "station": { 
            **station, 
            "distance_km": station_distance, 
            "aqi": _pm25_to_aqi(station["pm25"]), 
            "aqi_category": _aqi_category(_pm25_to_aqi(station["pm25"])), 
        },
        "trust": trust, 
        "trust_reason": trust_result["reason"], 
        "hourly_forecast": hourly_results, 
    }


def lambda_handler(event, context):
    """Entrypoint invoked by Amplify frontend via Lambda Function URL."""

    method = event.get("requestContext", {}).get("http", {}).get("method", "POST") 

    if method == "OPTIONS": 
        return _cors_response(200, {"ok": True})  


    try:  # Starts error handling for the planner.
        request_data = _parse_request(event)  
        _log("REQUEST_RECEIVED", request_data)  # Logs all validated request parameters.

        forecast_hours = _generate_forecast_hours(  
            request_data["window_start_hour"], 
            request_data["window_end_hour"], 
        )

        if not forecast_hours:  # Checks whether the requested window contains forecast hours.
            raise ValueError("No forecast hours found in the requested time window.")

        all_results = []  # Stores results for every ground.

        for index, ground in enumerate(request_data["grounds"]):  # Processes each candidate ground.
            result = _plan_ground(ground, request_data, forecast_hours, index)  
            all_results.append(result)  

        eligible_results = [  # Filters grounds by the maximum travel distance.
            ground for ground in all_results
            if ground["college_distance_km"] <= request_data["max_travel_km"]
        ]

        ranked_pairs = []  # Stores all eligible ground-hour combinations.

        for ground in eligible_results:  # Iterates over eligible grounds.
            for hour in ground["hourly_forecast"]:  # Iterates over their forecast hours.
                ranked_pairs.append({  
                    "ground_id": ground["ground_id"],  
                    "ground_name": ground["ground_name"], 
                    "hour": hour["hour"],  
                    "predicted_aqi": hour["predicted_aqi"], 
                    "aqi_category": hour["aqi_category"], 
                    "trust": ground["trust"], 
                    "score": hour["score"],  
                })

        ranked_pairs.sort(key=lambda item: item["score"], reverse=True)  # Ranks highest suitability score first.

        _log("FINAL_RANKINGS", {  # Logs the complete ranked list.
            "ranked_pairs": ranked_pairs,  
            "eligible_ground_count": len(eligible_results), 
            "total_ground_count": len(all_results), 
        })

        best_pick = None  # Initializes the best recommendation.

        if ranked_pairs:  # Checks whether any eligible candidate exists.
            winner = ranked_pairs[0]  # Selects the highest-scoring candidate.
            winning_ground = next(  # Finds the full ground record for the winner.
                ground for ground in eligible_results
                if ground["ground_id"] == winner["ground_id"]
            )
            winning_hour = next(  # Finds the full hourly forecast for the winner.
                hour for hour in winning_ground["hourly_forecast"]
                if hour["hour"] == winner["hour"]
            )

            best_pick = {  # Creates the frontend best-pick object.
                "ground_id": winner["ground_id"],  
                "ground_name": winner["ground_name"], 
                "recommended_hour": winner["hour"],  
                "predicted_aqi": winner["predicted_aqi"],  
                "aqi_category": winner["aqi_category"], 
                "trust": winner["trust"],
                "note": (  # Creates a plain-language recommendation explanation.
                    f"Nearest station is {winning_ground['station']['distance_km']} km away "
                    f"and reported {winning_ground['station']['age_minutes']} minutes ago. "
                    f"Station trust is {winning_ground['trust']}. "
                    f"Temporary suitability score: {winning_hour['score']}."
                ),
            }

        response_payload = {  # Builds the final API response.
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "best_pick": best_pick, 
            "rankings": ranked_pairs, 
            "grounds": all_results,  # Returns detailed calculations for every ground.
            "mode": "MOCK_DATA",  # Identifies the current temporary-data implementation.
        }

        _log("FINAL_RESPONSE", response_payload)  # Logs the complete response before returning it.

        return _cors_response(200, response_payload)  # Sends the successful response to the frontend.

    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:  # Handles invalid requests and data.
        _log("REQUEST_ERROR", {"error": str(error)})  # Logs the validation or parsing error.
        return _cors_response(400, {"error": str(error)})  # Returns a client error.

    except Exception as error:  # Handles unexpected planner failures.
        logger.exception("PLANNER_INTERNAL_ERROR")  # Logs the exception and traceback.
        return _cors_response(500, {"error": "Internal planner error.", "details": str(error)})  # Returns a server error.
