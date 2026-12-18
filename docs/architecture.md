# System Architecture — Clear Air Window

## Permitted AWS Services

Only four AWS services are used:
- **AWS Amplify** — Static/SPA frontend hosting + CI/CD from `main`.
- **AWS Lambda** — Serverless Python 3.12 backend (`lambda_fetcher` & `lambda_planner`).
- **Amazon EventBridge** — Scheduled hourly trigger (`rate(1 hour)`) for data ingestion.
- **Amazon DynamoDB** — NoSQL storage for grounds, station readings, forecasts, and rate-limit counters.

---

## Architecture Flow

```text
[1] Background Ingestion (Every 1 Hour)
    EventBridge (rate(1 hour))
        └──► lambda_fetcher
                 ├──► Deduplicate ground coordinates -> query unique OpenAQ v3 circles (20 km)
                 ├──► Retry w/ exponential backoff on 429/5xx; validate & reject outliers
                 ├──► Compute multi-pollutant CPCB AQI (PM2.5, PM10, NO2, O3, SO2, CO)
                 ├──► Fetch Open-Meteo hourly weather + modelled PM2.5/PM10
                 └──► DynamoDB
                        ├── ClearAirStations        (PK: geo_bucket, SK: station_id)
                        ├── ClearAirStationReadings (PK: station_id, SK: reported_at)
                        └── ClearAirForecasts       (PK: ground_id,  SK: forecast_hour)

[2] Captain Request (Real-Time)
    Captain (Browser)
        └──► AWS Amplify (frontend/)
                 └──► Lambda Function URL (lambda_planner)
                          ├── Validate request & check DynamoDB TTL rate limit (ClearAirRateLimits)
                          ├── Upsert grounds into ClearAirGrounds (on-demand fetch if uncached)
                          ├── Query 3x3 neighbor geo_buckets in ClearAirStations (no table scans!)
                          ├── Fetch latest reading per matched station_id (Limit=1) & forecasts
                          ├── Compute trust weights w_i across stations (or Model Only if none)
                          ├── Apply exact blended bias-correction, horizon-decay, & 0..100 scoring
                          └── Return ranked (ground, hour) picks + CPCB sports safety advisory
```

---

## Solutions to the 6 Key Engineering Challenges

### 1. Exact Mathematical Formula for Forecast Correction (`shared/trust.py`, `shared/forecast.py`)
For each ground, consider all valid stations within `20 km` whose latest reading age $a_i \le 12\text{ hours}$:
- **Continuous Trust Weight** $w_i \in [0, 1]$:
  $$w_i = \exp\!\left(-\frac{d_i}{6.0}\right) \cdot \exp\!\left(-\frac{a_i}{3.0}\right)$$
  where $d_i$ is ground-to-station distance (km) and $a_i$ is reading age (hours).
  - High trust ($d \le 3\text{ km}, a \le 1\text{ h}$) yields high weight (e.g., $w \approx 0.71$ at $1.4\text{ km}, 20\text{ min}$).
  - Medium trust ($d \le 8\text{ km}, a \le 3\text{ h}$) yields moderate weight (e.g., $w \approx 0.22$ at $5\text{ km}, 2\text{ h}$).
  - Low trust ($d > 8\text{ km}$ or $a > 3\text{ h}$) yields small weight (e.g., $w \approx 0.03$ at $9.4\text{ km}, 5.5\text{ h}$).
- **Clamped Local Bias Ratio** per station (prevents extreme sensor glitches from blowing up predictions):
  $$r_i = \text{clamp}\!\left(\frac{R_i}{\max(M_0, 5.0)},\; 0.5,\; 2.5\right)$$
  where $R_i$ is the station's real $\text{PM}_{2.5}$ and $M_0$ is Open-Meteo's modelled $\text{PM}_{2.5}$ for the current hour.
- **Trust-Weighted Blending** across High, Medium, Low stations + model prior ($w_{\text{model}} = 0.25$ anchored at $1.0$):
  $$r_{\text{blend}} = \frac{0.25 \cdot 1.0 + \sum_{i=1}^{N} w_i \cdot r_i}{0.25 + \sum_{i=1}^{N} w_i}$$
- **Forecast Horizon Decay** for $\Delta h$ hours ahead ($H_0 = 12\text{ hours}$):
  $$\alpha(\Delta h) = \exp\!\left(-\frac{\Delta h}{12.0}\right), \qquad \widehat{\text{PM}}_{2.5}(t) = M(t) \cdot \Big(1.0 + \alpha(\Delta h)(r_{\text{blend}} - 1.0)\Big)$$
- **Practice Window Ranking Score** (0–100, higher = better, `shared/forecast.py`):
  $$\text{score} = \text{clamp}\!\Big(100 - 0.25 \cdot \text{AQI}_{\text{pred}} - 2.0 \cdot d_{\text{college}} - 12.0 \cdot (1 - \bar{w}),\; 0,\; 100\Big)$$

### 2. Missing Data / Zero-Station Fallback
If OpenAQ returns **no stations within 20 km** (or all nearby readings are older than 12 hours / invalid):
- $N = 0 \implies r_{\text{blend}} = 1.0$, so the system still serves Open-Meteo's hourly forecast (`station = null`).
- `evaluate_trust(None, None)` labels the ground **`"Model Only"`** (`weight = 0.0`), applies a confidence penalty in ranking, and displays an explicit warning: *"No active monitoring station within 20 km; using uncalibrated weather-air model."*

### 3. API Limitations, Rate Limits & Irregular Intervals
- **Deduplication:** Before calling OpenAQ, `lambda_fetcher` clusters grounds whose centers overlap (or deduplicates `station_id`s already fetched in the same Lambda run) so 5 campus grounds don't trigger 5 redundant API calls.
- **Resilience & Retries:** Every OpenAQ / Open-Meteo HTTP call uses a strict `8s` timeout and retries up to 3 times with exponential backoff + jitter on `HTTP 429` (respecting `Retry-After`) or `5xx` errors; partial failures on one ground never crash the rest of the batch.
- **Outlier & Missing-Value Filtering:** Negative readings or hardware spikes (`pm25 > 1500`, `pm10 > 2500`, etc.) are rejected in `shared/aqi.py`.
- **Irregular Reporting Intervals:** Stations report every 15 min, 1 hr, or 4 hrs. Storing each reading under `SK = reported_at` naturally deduplicates unchanged readings (idempotent `put_item` on the same `(station_id, reported_at)` key!).

### 4. Data Freshness (`reported_at` vs. `fetched_at`)
- EventBridge running every 1 hour only guarantees **our Lambda ran**, not that CPCB/OpenAQ published new data.
- `ClearAirStationReadings` stores **two separate timestamps**:
  - `reported_at` (Sort Key): the sensor's actual measurement UTC time from OpenAQ (`datetime.utc`).
  - `fetched_at`: when our EventBridge job retrieved it.
- Reading age (`age_minutes`) and trust weights are **always** computed from `now - reported_at`, never `now - fetched_at`.

### 5. Lambda Function URL Security (Without API Gateway / Cognito)
Because CORS is only a browser restriction and does not stop `curl`/bots from hitting a Function URL:
1. **DynamoDB TTL Rate Limiting (`ClearAirRateLimits`):** `lambda_planner` hashes the caller IP (`sourceIp`) and enforces a sliding/window limit (e.g., max 30 requests/minute per IP) using DynamoDB atomic counters with automatic `ttl` cleanup.
2. **Strict Input Validation & Caps:** Reject payloads missing valid coordinates, cap `grounds` to max `5` per request, and validate numeric ranges before touching DynamoDB or external APIs.
3. **AWS Guardrails:** Set **Lambda Reserved Concurrency** (e.g., `5`–`10`) on `lambda_planner` so traffic spikes cannot cause runaway AWS billing or DynamoDB throttling.
4. **Auth Option:** For an open campus prototype, use Function URL `NONE` + the DynamoDB rate limiter + strict schema validation (optionally requiring a team `X-App-Token` header for private testing, noting that static SPA tokens are not secret to DevTools; full user auth would require Cognito or an Amplify SSR proxy with `AWS_IAM` Function URL signing).

### 6. Multi-Pollutant Air-Quality Safety & Sports Guidance
- `shared/aqi.py` (`compute_cpcb_aqi`) evaluates **6 CPCB pollutants** (`pm25`, `pm10`, `no2`, `o3`, `so2`, `co`) and takes the **maximum sub-index** as the overall AQI, recording `dominant_pollutant` (e.g., `pm10` on dusty grounds or `o3` on sunny afternoons) and flagging `meets_cpcb_3_pollutant_rule`.
- Note on averaging: Official CPCB daily AQI uses 24-hr (`PM2.5/PM10/NO2/SO2`) or 8-hr (`O3/CO`) averages; for real-time practice decisions we apply CPCB breakpoints to the latest hourly/sensor values and surface `sports_advisory(aqi)` tailored to heavy aerobic cricket exertion (e.g., restricting sprints at AQI 101–200, light nets only at 201–300, and cancelling outdoor practice above 300).
