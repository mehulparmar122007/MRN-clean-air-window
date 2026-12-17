# Clear Air Window

Help a campus cricket captain pick the best **time and ground** for practice during winter smog — honestly comparing fresh, nearby air-quality stations against distant, stale ones.

## Architecture (AWS-Only Stack)

This repository is structured around four AWS services:

1. **AWS Amplify** (`frontend/`) — Hosts the React/Leaflet web app directly from GitHub.
2. **Amazon EventBridge** (`infra/eventbridge_schedule.json`) — Triggers the ingestion Lambda every hour (`rate(1 hour)`).
3. **AWS Lambda** (`lambda_fetcher/`, `lambda_planner/`) — Serverless Python 3.12 functions:
   - `lambda_fetcher`: Calls OpenAQ v3 (real station PM2.5 + `last_reported`) and Open-Meteo (hourly weather & modelled PM2.5), then stores them in DynamoDB.
   - `lambda_planner`: Exposed via a **Lambda Function URL** (HTTPS + CORS) so the Amplify frontend can request rankings, trust labels, bias-corrected forecasts, and plain-language advice.
4. **Amazon DynamoDB** (`infra/dynamodb_schema.json`) — Stores `ClearAirGrounds`, `ClearAirStationReadings`, and `ClearAirForecasts`.

See [docs/architecture.md](docs/architecture.md) for the full diagram and data flow, and [docs/data_format.md](docs/data_format.md) for the shared JSON and DynamoDB contracts.

## Repository Structure

```text
clear-air-window/
├── amplify.yml                    # AWS Amplify build configuration for frontend/
├── .env.example                   # Template for local API keys (never commit .env)
├── docs/
│   ├── architecture.md            # System architecture & request/schedule flows
│   └── data_format.md             # DynamoDB schemas & Frontend <-> Planner API contract
├── infra/
│   ├── dynamodb_schema.json       # Table definitions (PK/SK)
│   └── eventbridge_schedule.json  # Hourly EventBridge rule definition
├── shared/                        # Pure-Python helpers shared by both Lambdas
│   ├── aqi.py                     # PM2.5 -> Indian CPCB AQI & category
│   ├── geo.py                     # Haversine distance
│   └── trust.py                   # Station distance + reading age -> trust tier
├── lambda_fetcher/                # Person 2: EventBridge -> OpenAQ + Open-Meteo -> DynamoDB
├── lambda_planner/                # Person 3: Function URL -> bias correction + ranking
├── frontend/                      # Person 1: Amplify web app (UI, map, trust badges)
└── scripts/
    └── package_lambdas.ps1        # Bundles each Lambda + shared/ into a deployable .zip
```

## Team Ownership (3-Person Split)

| Teammate | Owns | Folder(s) | AWS Services |
| :--- | :--- | :--- | :--- |
| **Person 1** | Captain UI, map, ground shortlist, trust/timestamp cards | `frontend/` | Amplify |
| **Person 2** | Station & forecast ingestion, AQI calculation, DynamoDB writes | `lambda_fetcher/`, `infra/` | EventBridge, Lambda, DynamoDB |
| **Person 3** | Trust scoring, Open-Meteo bias correction, ranking & Function URL | `lambda_planner/`, `shared/` | Lambda, DynamoDB |

## Quick Git Workflow

1. Never push directly to `main`. Create a feature branch for your part:
   ```bash
   git checkout -b person1-frontend
   ```
2. Keep secrets in `.env` (locally) and **Lambda Environment Variables** (in AWS).
3. Open a Pull Request on GitHub when a milestone is ready.
