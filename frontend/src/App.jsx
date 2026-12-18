import { useState } from "react";
import mockData from "./mockData.json";
import MapView from "./MapView.jsx";

const API_URL = import.meta.env.VITE_PLANNER_URL;

const time = (iso) =>
  iso
    ? new Date(iso).toLocaleString("en-IN", {
      timeZone: "Asia/Kolkata",
      day: "numeric",
      month: "short",
      hour: "numeric",
      minute: "2-digit",
    })
    : "—";

const shortTime = (iso) =>
  iso
    ? new Date(iso).toLocaleTimeString("en-IN", {
      timeZone: "Asia/Kolkata",
      hour: "numeric",
      minute: "2-digit",
    })
    : "—";

function age(iso) {
  if (!iso) return "No reading";
  const m = Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000));
  return m < 60 ? `${m} min ago` : `${Math.floor(m / 60)} h ${m % 60} min ago`;
}

const aqiColor = (aqi) => {
  if (aqi <= 50) return "#16a34a";
  if (aqi <= 100) return "#65a30d";
  if (aqi <= 200) return "#d97706";
  if (aqi <= 300) return "#ea580c";
  return "#dc2626";
};

const aqiCategory = (aqi) => {
  if (aqi <= 50) return "Good";
  if (aqi <= 100) return "Satisfactory";
  if (aqi <= 200) return "Moderate";
  if (aqi <= 300) return "Poor";
  return "Very Poor";
};

// Haversine distance in km (used in sample mode)
function distanceKm(lat1, lon1, lat2, lon2) {
  const R = 6371;
  const dLat = ((lat2 - lat1) * Math.PI) / 180;
  const dLon = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos((lat1 * Math.PI) / 180) *
    Math.cos((lat2 * Math.PI) / 180) *
    Math.sin(dLon / 2) ** 2;
  return Number((R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a))).toFixed(1));
}

const Badge = ({ trust }) => (
  <span className={`badge ${trust}`}>
    {trust === "Low" ? "Low / Rough estimate" : trust}
  </span>
);

// Search helper with optional local bias around a lat/lon
async function searchPlaces(query, biasLat = null, biasLon = null) {
  let url = `https://nominatim.openstreetmap.org/search?format=json&limit=5&countrycodes=in&q=${encodeURIComponent(
    query
  )}`;
  if (biasLat != null && biasLon != null) {
    const delta = 0.45; // ~50 km box around college
    const left = biasLon - delta;
    const right = biasLon + delta;
    const top = biasLat + delta;
    const bottom = biasLat - delta;
    url += `&viewbox=${left},${top},${right},${bottom}&bounded=0`;
  }
  const res = await fetch(url);
  if (!res.ok) throw new Error("Location search failed.");
  return res.json();
}

// Reverse-geocode lat/lon to a readable place name for Current Location
async function reverseGeocode(lat, lon) {
  try {
    const res = await fetch(
      `https://nominatim.openstreetmap.org/reverse?format=json&lat=${lat}&lon=${lon}`
    );
    if (!res.ok) return "Current Location";
    const json = await res.json();
    const parts = [
      json.address?.college ||
      json.address?.university ||
      json.address?.suburb ||
      json.address?.neighbourhood ||
      json.address?.road,
      json.address?.city || json.address?.town || json.address?.state_district,
    ].filter(Boolean);
    return parts.length > 0 ? parts.join(", ") : "Current Location";
  } catch {
    return "Current Location";
  }
}

// Builds sample comparison + forecast data for whatever grounds the user added
function buildSampleData(college, grounds, hours) {
  const today = new Date();
  const mappedGrounds = grounds.map((g, idx) => {
    const existing = mockData.grounds.find((m) => m.ground_id === g.ground_id);
    if (existing) {
      return {
        ...existing,
        ground_name: g.ground_name,
        lat: g.lat,
        lon: g.lon,
        college_distance_km: distanceKm(college.lat, college.lon, g.lat, g.lon),
      };
    }

    const colDist = distanceKm(college.lat, college.lon, g.lat, g.lon);
    const stationDist = Number((1.2 + (idx % 4) * 2.1).toFixed(1));
    const trust = stationDist <= 3 ? "High" : stationDist <= 6 ? "Medium" : "Low";
    const baseAqi = 115 + (idx * 17) % 60;

    const hourly = [];
    for (let h = hours.start; h < hours.end; h++) {
      const dt = new Date(today);
      dt.setHours(h, 0, 0, 0);
      const offset = h === Math.floor((hours.start + hours.end) / 2) ? -14 : (h % 3) * 8;
      const predictedAqi = Math.max(45, baseAqi + offset);
      hourly.push({
        hour: dt.toISOString(),
        model_pm25: Number((predictedAqi * 0.45).toFixed(1)),
        corrected_pm25: Number((predictedAqi * 0.48).toFixed(1)),
        predicted_aqi: predictedAqi,
        temp_c: Number((26.5 - (h - hours.start) * 0.6).toFixed(1)),
        wind_kmh: Number((10.5 + (h === hours.start + 1 ? 3.5 : 0.8)).toFixed(1)),
        score: Number((100 - predictedAqi * 0.2 - stationDist * 1.5).toFixed(1)),
      });
    }

    return {
      ground_id: g.ground_id,
      ground_name: g.ground_name,
      lat: g.lat,
      lon: g.lon,
      college_distance_km: colDist,
      station: {
        station_id: `sample-${idx + 1}`,
        station_name: `Nearby Sample Station ${idx + 1}`,
        lat: Number((g.lat + 0.008).toFixed(4)),
        lon: Number((g.lon + 0.008).toFixed(4)),
        distance_km: stationDist,
        pm25: Number((baseAqi * 0.52).toFixed(1)),
        aqi: baseAqi + 12,
        aqi_category: aqiCategory(baseAqi + 12),
        last_reported: new Date(Date.now() - (25 + idx * 45) * 60000).toISOString(),
        age_minutes: 25 + idx * 45,
      },
      trust,
      trust_reason:
        trust === "High"
          ? `Sample station within ${stationDist} km and recently reported`
          : trust === "Medium"
            ? `Sample station is ${stationDist} km away`
            : `Rough estimate: sample station is ${stationDist} km away`,
      hourly_forecast: hourly,
    };
  });

  // Pick best ground/hour across all added grounds
  let bestPick = null;
  let bestScore = -Infinity;
  mappedGrounds.forEach((g) => {
    (g.hourly_forecast ?? []).forEach((h) => {
      if (h.score > bestScore) {
        bestScore = h.score;
        bestPick = {
          ground_id: g.ground_id,
          ground_name: g.ground_name,
          recommended_hour: h.hour,
          predicted_aqi: h.predicted_aqi,
          aqi_category: aqiCategory(h.predicted_aqi),
          trust: g.trust,
          note: `${g.trust_reason}. Calculated from sample preview data for your selected grounds.`,
        };
      }
    });
  });

  return {
    generated_at: new Date().toISOString(),
    best_pick: bestPick,
    grounds: mappedGrounds,
  };
}

const PRACTICE_MODES = {
  match: {
    label: "Full Match / High Intensity",
    sub: "Safe ≤ 100 · Caution ≤ 150",
    goodMax: 100,
    cautionMax: 150,
  },
  nets: {
    label: "Light Nets / Fielding",
    sub: "Safe ≤ 150 · Caution ≤ 200",
    goodMax: 150,
    cautionMax: 200,
  },
};

function getSafetyVerdict(aqi, modeKey) {
  const mode = PRACTICE_MODES[modeKey];
  if (aqi <= mode.goodMax) {
    return { level: "good", text: "Good to go for this session" };
  }
  if (aqi <= mode.cautionMax) {
    return {
      level: "caution",
      text: "Caution: add breaks & limit heavy sprinting",
    };
  }
  return {
    level: "avoid",
    text: "High smog: consider shorter indoor drills or rescheduling",
  };
}

export default function App() {
  const [college, setCollege] = useState({
    name: "Saurashtra University, Rajkot",
    lat: 22.2904,
    lon: 70.7429,
  });
  const [grounds, setGrounds] = useState(
    mockData.grounds.map(({ ground_id, ground_name, lat, lon }) => ({
      ground_id,
      ground_name,
      lat,
      lon,
    }))
  );

  // Search states
  const [collegeQuery, setCollegeQuery] = useState("");
  const [collegeResults, setCollegeResults] = useState([]);
  const [collegeSearching, setCollegeSearching] = useState(false);

  const [newName, setNewName] = useState("");
  const [groundResults, setGroundResults] = useState([]);
  const [groundSearching, setGroundSearching] = useState(false);

  const [locating, setLocating] = useState(false);
  const [hours, setHours] = useState({ start: 14, end: 18 });
  const [maxKm, setMaxKm] = useState(10);
  const [practiceMode, setPracticeMode] = useState("match");
  const [copied, setCopied] = useState(false);
  const [data, setData] = useState(null);
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);

  // 1. College Search
  async function handleCollegeSearch(e) {
    e?.preventDefault();
    if (!collegeQuery.trim()) return;
    setCollegeSearching(true);
    setMessage("");
    try {
      const results = await searchPlaces(collegeQuery.trim());
      setCollegeResults(results);
      if (results.length === 0) {
        setMessage("No college found. Try adding the city name, or use Current Location.");
      }
    } catch (err) {
      setMessage(`College search error: ${err.message}`);
    } finally {
      setCollegeSearching(false);
    }
  }

  function selectCollege(place) {
    setCollege({
      name: place.name || place.display_name.split(",")[0],
      lat: Number(Number(place.lat).toFixed(4)),
      lon: Number(Number(place.lon).toFixed(4)),
    });
    setCollegeResults([]);
    setCollegeQuery("");
    setData(null);
    setMessage("");
  }

  // 2. College Fallback: Browser Current Location (now updates the name too!)
  function useCurrentLocation() {
    if (!navigator.geolocation) {
      return setMessage("Geolocation is not supported by your browser.");
    }
    setLocating(true);
    setMessage("");
    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        const lat = Number(pos.coords.latitude.toFixed(4));
        const lon = Number(pos.coords.longitude.toFixed(4));
        const resolvedName = await reverseGeocode(lat, lon);
        setCollege({ name: resolvedName, lat, lon });
        setCollegeResults([]);
        setCollegeQuery("");
        setLocating(false);
        setData(null);
      },
      () => {
        setLocating(false);
        setMessage(
          "Could not get your location. Please allow location access or use the search bar."
        );
      }
    );
  }

  // 3. Ground Search (now biased near your selected college!)
  async function handleGroundSearch(e) {
    e?.preventDefault();
    if (!newName.trim()) return;
    if (grounds.length >= 5) {
      return setMessage("You can compare up to 5 grounds.");
    }
    setGroundSearching(true);
    setMessage("");
    try {
      const results = await searchPlaces(
        newName.trim(),
        college.lat,
        college.lon
      );
      setGroundResults(results);
      if (results.length === 0) {
        setMessage(
          "Ground not found in search. You can still click its spot on the map to add it."
        );
      }
    } catch (err) {
      setMessage(`Ground search error: ${err.message}`);
    } finally {
      setGroundSearching(false);
    }
  }

  function selectGround(place) {
    if (grounds.length >= 5) {
      return setMessage("You can compare up to 5 grounds.");
    }
    const label = place.name || place.display_name.split(",")[0];
    setGrounds([
      ...grounds,
      {
        ground_id: `ground-${Date.now()}`,
        ground_name: label,
        lat: Number(Number(place.lat).toFixed(4)),
        lon: Number(Number(place.lon).toFixed(4)),
      },
    ]);
    setGroundResults([]);
    setNewName("");
    setData(null);
    setMessage("");
  }

  // 4. Ground Fallback: Click Map
  function addGround(lat, lon) {
    if (!newName.trim()) {
      return setMessage("Type the ground name first, then click the map.");
    }
    if (grounds.length >= 5) {
      return setMessage("You can compare up to 5 grounds.");
    }
    setGrounds([
      ...grounds,
      {
        ground_id: `ground-${Date.now()}`,
        ground_name: newName.trim(),
        lat,
        lon,
      },
    ]);
    setNewName("");
    setGroundResults([]);
    setMessage("");
    setData(null);
  }

  function moveGround(groundId, lat, lon) {
    setGrounds((prev) =>
      prev.map((g) => (g.ground_id === groundId ? { ...g, lat, lon } : g))
    );
    setData(null);
    setMessage("Ground pin moved. Click 'Find best window' to refresh distances.");
  }

  async function copyPlan() {
    if (!best) return;
    const verdict = getSafetyVerdict(best.predicted_aqi, practiceMode);
    const modeLabel = PRACTICE_MODES[practiceMode].label;
    const summary = [
      `🏏 Cricket Practice Plan (Clear Air Window)`,
      `📍 Ground: ${best.ground_name}`,
      `🕒 Time: ${time(best.recommended_hour)}`,
      `💨 Predicted AQI: ${best.predicted_aqi} (${best.aqi_category})`,
      `🛡️ Data Trust: ${best.trust}`,
      `🏃 Mode: ${modeLabel} — ${verdict.text}`,
      winnerGround ? `🚗 Distance from college: ${winnerGround.college_distance_km} km` : "",
      best.note ? `ℹ️ ${best.note}` : "",
    ]
      .filter(Boolean)
      .join("\n");

    try {
      await navigator.clipboard.writeText(summary);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setMessage("Could not copy automatically. Please copy from the banner.");
    }
  }

  async function findWindow() {
    if (!grounds.length) return setMessage("Add at least one ground.");
    if (hours.start >= hours.end) {
      return setMessage("End hour must be after start hour.");
    }
    setMessage("");
    setData(null);
    if (!API_URL) {
      setData(buildSampleData(college, grounds, hours));
      return setMessage(
        "SAMPLE preview: showing simulated readings for your selected grounds until the backend API URL is connected."
      );
    }
    setLoading(true);
    try {
      const res = await fetch(API_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          college_name: college.name,
          college_lat: college.lat,
          college_lon: college.lon,
          max_travel_km: maxKm,
          window_start_hour: hours.start,
          window_end_hour: hours.end,
          grounds,
        }),
      });
      if (!res.ok) throw new Error(`Server returned ${res.status}`);
      const json = await res.json();
      if (!json.grounds) throw new Error(json.message || "Unexpected response");
      setData(json);
    } catch (err) {
      setMessage(`Could not get results: ${err.message}`);
    } finally {
      setLoading(false);
    }
  }


  const best = data?.best_pick;

  // Find the full winner and runner-up ground objects for the "Why we picked this" comparison
  const winnerGround = best
    ? data?.grounds?.find((g) => g.ground_id === best.ground_id)
    : null;

  const runnerUpGround = best
    ? [...(data?.grounds ?? [])]
      .filter((g) => g.ground_id !== best.ground_id)
      .sort((a, b) => {
        const topA = Math.max(...(a.hourly_forecast ?? []).map((h) => h.score ?? 0), -1);
        const topB = Math.max(...(b.hourly_forecast ?? []).map((h) => h.score ?? 0), -1);
        return topB - topA;
      })[0]
    : null;

  const runnerUpTop = runnerUpGround
    ? [...(runnerUpGround.hourly_forecast ?? [])].sort((a, b) => b.score - a.score)[0]
    : null;

  return (
    <main>
      <header className="app-header">
        <div>
          <h1>Clear Air Window</h1>
          <p>Pick the best time and ground for cricket practice.</p>
        </div>
        <div className="header-meta">
          {data?.generated_at && (
            <>
              <span className="freshness-pill">
                Updated: {time(data.generated_at)}
              </span>
              <button
                type="button"
                className="btn-secondary btn-refresh"
                onClick={findWindow}
                disabled={loading}
              >
                {loading ? "Refreshing…" : "Refresh"}
              </button>
            </>
          )}
          <span className="header-tag">Cricket Practice Planner</span>
        </div>
      </header>

      {best && (
        <section className="card best-card">
          <div className="best-card-main">
            <div>
              <p className="best-card-label">Best Practice Window</p>
              <h2>{best.ground_name}</h2>
              <p className="best-card-meta">
                Recommended: <strong>{time(best.recommended_hour)}</strong>{" "}
                &nbsp;·&nbsp; <Badge trust={best.trust} />
              </p>
              <p className="best-card-note">{best.note}</p>
              {(() => {
                const v = getSafetyVerdict(best.predicted_aqi, practiceMode);
                return (
                  <span className={`safety-verdict ${v.level}`}>
                    {v.text}
                  </span>
                );
              })()}
              <div className="best-card-actions">
                <button
                  type="button"
                  className={`btn-copy-plan ${copied ? "copied" : ""}`}
                  onClick={copyPlan}
                >
                  {copied ? "✓ Copied for WhatsApp!" : "Copy Practice Plan"}
                </button>
              </div>
            </div>
            <div className="best-aqi-box">
              <div className="best-aqi-value">{best.predicted_aqi}</div>
              <div className="best-aqi-label">AQI · {best.aqi_category}</div>
            </div>
          </div>

          {winnerGround && runnerUpGround && (
            <details className="why-expander">
              <summary>Show why we picked this over {runnerUpGround.ground_name}</summary>
              <div className="why-grid">
                <div className="why-box winner">
                  <div className="why-box-tag">#1 Recommended Pick</div>
                  <div className="why-box-name">{winnerGround.ground_name}</div>
                  <div className="why-stats">
                    <span>
                      Best AQI: <strong>{best.predicted_aqi}</strong>
                    </span>
                    <span>
                      Travel: <strong>{winnerGround.college_distance_km} km</strong>
                    </span>
                    <span>
                      Station: <strong>{winnerGround.station?.distance_km ?? "—"} km away</strong>
                    </span>
                    <span>
                      Trust: <strong>{winnerGround.trust}</strong>
                    </span>
                  </div>
                </div>

                <div className="why-box">
                  <div className="why-box-tag">#2 Runner-Up</div>
                  <div className="why-box-name">{runnerUpGround.ground_name}</div>
                  <div className="why-stats">
                    <span>
                      Best AQI: <strong>{runnerUpTop?.predicted_aqi ?? "—"}</strong>
                    </span>
                    <span>
                      Travel: <strong>{runnerUpGround.college_distance_km} km</strong>
                    </span>
                    <span>
                      Station: <strong>{runnerUpGround.station?.distance_km ?? "—"} km away</strong>
                    </span>
                    <span>
                      Trust: <strong>{runnerUpGround.trust}</strong>
                    </span>
                  </div>
                </div>
              </div>
            </details>
          )}
        </section>
      )}

      <div className="workspace-grid">
        <section className="card">
          <h2 className="card-title">Search Parameters</h2>
          <div className="form-grid">
            {/* College Search + Current Location Fallback */}
            <div className="full-width">
              <label>Search College / Campus</label>
              <form className="search-row" onSubmit={handleCollegeSearch}>
                <input
                  placeholder="e.g. SVNIT Surat"
                  value={collegeQuery}
                  onChange={(e) => setCollegeQuery(e.target.value)}
                />
                <button
                  type="submit"
                  className="btn-secondary"
                  disabled={collegeSearching}
                >
                  {collegeSearching ? "…" : "Search"}
                </button>
              </form>

              {collegeResults.length > 0 && (
                <ul className="search-results">
                  {collegeResults.map((place) => (
                    <li key={place.place_id}>
                      <button
                        type="button"
                        className="search-result-item"
                        onClick={() => selectCollege(place)}
                      >
                        <strong>
                          {place.name || place.display_name.split(",")[0]}
                        </strong>
                        <span className="search-result-sub">
                          {place.display_name}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}

              <button
                type="button"
                className="btn-secondary btn-location"
                onClick={useCurrentLocation}
                disabled={locating}
              >
                {locating ? "Locating…" : "Use My Current Location"}
              </button>

              <p className="hint-text" style={{ marginTop: 6 }}>
                Selected: <strong>{college.name}</strong> ({college.lat},{" "}
                {college.lon})
              </p>

              <details className="advanced-coords">
                <summary>Edit coordinates manually</summary>
                <div className="advanced-coords-grid">
                  {["lat", "lon"].map((k) => (
                    <label key={k}>
                      {k.toUpperCase()}
                      <input
                        type="number"
                        step="0.0001"
                        value={college[k]}
                        onChange={(e) =>
                          setCollege({
                            ...college,
                            [k]: Number(e.target.value),
                          })
                        }
                      />
                    </label>
                  ))}
                </div>
              </details>
            </div>

            <label>
              From Hour (0–23)
              <input
                type="number"
                min="0"
                max="23"
                value={hours.start}
                onChange={(e) =>
                  setHours({ ...hours, start: Number(e.target.value) })
                }
              />
            </label>

            <label>
              To Hour (0–23)
              <input
                type="number"
                min="0"
                max="23"
                value={hours.end}
                onChange={(e) =>
                  setHours({ ...hours, end: Number(e.target.value) })
                }
              />
            </label>

            <label className="full-width">
              Max Travel Distance (km)
              <input
                type="number"
                min="1"
                value={maxKm}
                onChange={(e) => setMaxKm(Number(e.target.value))}
              />
            </label>

            <div className="full-width">
              <label>Practice Intensity</label>
              <div className="mode-toggle" role="group" aria-label="Practice Intensity">
                {Object.entries(PRACTICE_MODES).map(([key, cfg]) => (
                  <button
                    key={key}
                    type="button"
                    className={`mode-btn ${practiceMode === key ? "active" : ""}`}
                    onClick={() => setPracticeMode(key)}
                  >
                    {cfg.label}
                    <small>{cfg.sub}</small>
                  </button>
                ))}
              </div>
            </div>

            {/* Ground Search + Map Click Fallback */}
            <div className="full-width">
              <label>Add Cricket Ground</label>
              <form className="search-row" onSubmit={handleGroundSearch}>
                <input
                  placeholder="e.g. Lalbhai Contractor Stadium"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                />
                <button
                  type="submit"
                  className="btn-secondary"
                  disabled={groundSearching}
                >
                  {groundSearching ? "…" : "Search"}
                </button>
              </form>
              <span className="hint-text">
                Searches near your selected college. Or click anywhere on the
                map to pin this name manually.
              </span>

              {groundResults.length > 0 && (
                <ul className="search-results">
                  {groundResults.map((place) => (
                    <li key={place.place_id}>
                      <button
                        type="button"
                        className="search-result-item"
                        onClick={() => selectGround(place)}
                      >
                        <strong>
                          {place.name || place.display_name.split(",")[0]}
                        </strong>
                        <span className="search-result-sub">
                          {place.display_name}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <div className="grounds-section">
            <h3 className="card-title" style={{ marginBottom: 4 }}>
              Grounds to Compare ({grounds.length}/5)
            </h3>
            {grounds.length === 0 ? (
              <p className="hint-text">No grounds added yet.</p>
            ) : (
              <ul className="grounds-list">
                {grounds.map((g) => (
                  <li key={g.ground_id} className="ground-chip">
                    <span>{g.ground_name}</span>
                    <button
                      className="chip-remove"
                      title={`Remove ${g.ground_name}`}
                      onClick={() => {
                        setGrounds(
                          grounds.filter((x) => x.ground_id !== g.ground_id)
                        );
                        setData(null);
                      }}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <button
            className="btn-primary"
            onClick={findWindow}
            disabled={loading}
          >
            {loading ? "Checking air quality…" : "Find best window"}
          </button>

          {message && (
            <p className="status-banner" role="status">
              {message}
            </p>
          )}
        </section>

        <section className="card map-wrapper">
          <h2 className="card-title">
            Interactive Map
            <span className="hint-text">Click to pin a ground manually</span>
          </h2>
          <MapView
            college={college}
            grounds={data?.grounds ?? grounds}
            onAdd={addGround}
            onMoveGround={moveGround}
          />
          <div className="map-legend">
            <span className="legend-item">
              <i className="legend-dot" style={{ background: "#1d4ed8" }} />
              College
            </span>
            <span className="legend-item">
              <i className="legend-dot" style={{ background: "#0f766e" }} />
              Cricket Ground
            </span>
            <span className="legend-item">
              <i className="legend-dot" style={{ background: "#b45309" }} />
              Monitoring Station
            </span>
            <span className="legend-item">
              <i className="legend-line" />
              Ground → Station Distance
            </span>
            <span className="legend-item">
              <i className="legend-halo" />
              Low-Trust / Rough Estimate
            </span>
          </div>
        </section>
      </div>

      {data && (
        <section className="card">
          <h2 className="card-title">Ground Comparison</h2>
          {data.grounds.some((g) => g.trust === "Low") && (
            <div className="warning-callout" role="alert">
              <span>
                <strong>Captain’s Heads-Up:</strong> One or more grounds (
                {data.grounds
                  .filter((g) => g.trust === "Low")
                  .map((g) => g.ground_name)
                  .join(", ")}
                ) are relying on a distant or outdated monitoring station. Treat
                those AQI numbers as rough estimates—consider choosing a
                High-trust ground or shortening high-intensity drills if smog
                looks heavy.
              </span>
            </div>
          )}
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Ground</th>
                  <th>Predicted AQI</th>
                  <th>Current PM2.5</th>
                  <th>From College</th>
                  <th>Station Distance</th>
                  <th>Last Reported</th>
                  <th>Trust</th>
                </tr>
              </thead>
              <tbody>
                {data.grounds.map((g) => {
                  const top = [...(g.hourly_forecast ?? [])].sort(
                    (a, b) => b.score - a.score
                  )[0];
                  return (
                    <tr key={g.ground_id}>
                      <td>
                        <span className="cell-primary">{g.ground_name}</span>
                      </td>
                      <td>
                        {top ? (
                          <>
                            <span className="cell-primary">
                              {top.predicted_aqi}
                            </span>
                            <span className="cell-sub">{time(top.hour)}</span>
                          </>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td>
                        <span className="cell-primary">
                          {g.station?.pm25 ?? "—"}
                        </span>
                        {g.station?.pm25 != null && (
                          <span className="cell-sub">µg/m³</span>
                        )}
                      </td>
                      <td>{g.college_distance_km} km</td>
                      <td>
                        {g.station ? `${g.station.distance_km} km` : "—"}
                      </td>
                      <td>
                        <span className="cell-primary">
                          {age(g.station?.last_reported)}
                        </span>
                        <span className="cell-sub">
                          {time(g.station?.last_reported)}
                        </span>
                      </td>
                      <td>
                        <Badge trust={g.trust} />
                        <span className="cell-sub">{g.trust_reason}</span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {data && (
        <section className="card forecast-section">
          <h2 className="card-title">Hourly Forecast Timeline</h2>
          {data.grounds.map((g) => {
            const forecast = g.hourly_forecast ?? [];
            const topScore = Math.max(...forecast.map((h) => h.score ?? 0), -1);
            return (
              <div key={g.ground_id} className="forecast-ground-block">
                <div className="forecast-ground-header">
                  <span className="forecast-ground-name">{g.ground_name}</span>
                  <Badge trust={g.trust} />
                </div>
                {forecast.length === 0 ? (
                  <p className="hint-text">No hourly forecast available.</p>
                ) : (
                  <div className="forecast-strip">
                    {forecast.map((h) => {
                      const isBest = h.score === topScore;
                      const color = aqiColor(h.predicted_aqi);
                      const overLimit = h.predicted_aqi > PRACTICE_MODES[practiceMode].cautionMax;
                      const barWidth = Math.min(
                        100,
                        Math.round((h.predicted_aqi / 300) * 100)
                      );
                      return (
                        <div
                          key={h.hour}
                          className={`hour-pill ${isBest ? "is-best" : ""} ${overLimit ? "over-limit" : ""}`}
                        >
                          <div className="hour-time-row">
                            <span>{shortTime(h.hour)}</span>
                            {isBest && <span className="best-dot">Best</span>}
                          </div>
                          <div className="hour-aqi" style={{ color }}>
                            {h.predicted_aqi}
                          </div>
                          <div className="hour-bar-track">
                            <div
                              className="hour-bar-fill"
                              style={{
                                width: `${barWidth}%`,
                                background: color,
                              }}
                            />
                          </div>
                          <div className="hour-meta">
                            <span>{h.temp_c}°C</span>
                            <span>{h.wind_kmh} km/h</span>
                          </div>
                          {overLimit && (
                            <span className="limit-tag">Above {PRACTICE_MODES[practiceMode].label} limit</span>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
        </section>
      )}
    </main>
  );
}