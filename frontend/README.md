# Person 1 — `frontend` (AWS Amplify)

**AWS Service**: AWS Amplify Hosting (auto-deployed from `main` via `/amplify.yml`).

## Responsibilities
1. Captain input form: college name/location, shortlist of 3–5 grounds (manual or map pin / Overpass helper), preferred practice hours.
2. Interactive map (Leaflet) showing college, grounds, and matched air-quality stations.
3. Honest comparison table showing:
   - Predicted AQI & current PM2.5
   - College -> ground distance (`km`)
   - Ground -> station distance (`km`)
   - **Last reported** timestamp / age
   - **Trust badge** (`High`, `Medium`, `Low / Rough Estimate`)
4. "Best Practice Window" summary card with plain-language explanation.

## Getting Started (Day 1)
Initialize Vite + React inside `frontend/`:
```bash
cd frontend
npm create vite@latest . -- --template react
npm install leaflet
```
Use `src/mockData.json` first so you can build the entire UI before `lambda_planner` is deployed, then swap to the `VITE_PLANNER_URL` Lambda Function URL.
