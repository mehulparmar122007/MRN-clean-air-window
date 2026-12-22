import { useEffect, useRef, useState } from "react";
import mockData from "./mockData.json";
import MapView from "./MapView.jsx";

const API_URL = import.meta.env.VITE_PLANNER_URL;
const OLA_MAPS_API_KEY = import.meta.env.VITE_OLA_MAPS_API_KEY;

const normalizeText = (s) => (s || "").trim().toLowerCase().replace(/\s+/g, " ");

// H12: Strict cricket/sports-pitch verification (rejects nightclubs, schools, roads, apartments, gyms, gardens, tennis)
const VALID_GROUND_TYPES = new Set([
  "pitch",
  "stadium",
  "sports_centre",
  "recreation_ground",
  "cricket",
]);

const REJECTED_CLASSES = new Set([
  "highway",
  "shop",
  "office",
  "tourism",
  "waterway",
  "railway",
  "aeroway",
  "building",
  "amenity",
  "residential",
]);

const REJECTED_KEYWORDS =
  /\b(nightclub|bar|pub|lounge|restaurant|hotel|apartment|apartments|flat|flats|residency|society|road|marg|street|highway|lane|school|college|university|tennis|badminton|swimming|gym|fitness|garden|park)\b/i;

const STRICT_CRICKET_KEYWORDS =
  /\b(cricket|cricket\s+ground|cricket\s+stadium|stadium|maidan|gymkhana|sports\s+ground|box\s+cricket|cricket\s+turf|cricket\s+academy|cricket\s+pitch)\b/i;

function isVerifiedCricketGround(place) {
  const cls = normalizeText(place.class || place.category || "");
  const type = normalizeText(place.type || "");
  const sport = normalizeText(place.sport || "");
  const name = (place.name || place.display_name?.split(",")[0] || "").trim();
  const typesList = (place.types || []).map(normalizeText);

  if (sport.includes("cricket")) return true;
  if (REJECTED_KEYWORDS.test(name) && !/\b(cricket|stadium|maidan|gymkhana)\b/i.test(name)) {
    return false;
  }
  if (VALID_GROUND_TYPES.has(type) || typesList.some((t) => VALID_GROUND_TYPES.has(t))) {
    if (type === "pitch" && /\b(tennis|basketball|football|soccer|volleyball|badminton)\b/i.test(name)) {
      return false;
    }
    return true;
  }
  if (REJECTED_CLASSES.has(cls) && !STRICT_CRICKET_KEYWORDS.test(name)) {
    return false;
  }
  return STRICT_CRICKET_KEYWORDS.test(name);
}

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

// Best slot for a ground: rank on the UNCLAMPED score (ties -> lower AQI). Returns null when there is no usable data.
function topSlot(g) {
  const rows = (g?.hourly_forecast ?? []).filter((h) => Number.isFinite(h?.predicted_aqi));
  if (rows.length === 0) return null;
  const key = (h) => (Number.isFinite(h.score_raw) ? h.score_raw : Number.isFinite(h.score) ? h.score : -Infinity);
  return [...rows].sort((a, b) => key(b) - key(a) || a.predicted_aqi - b.predicted_aqi)[0];
}

// M10: Deterministic ground ID from rounded coordinates (prevents duplicate records on re-add)
const coordGroundId = (lat, lon) =>
  `ground-${Number(lat).toFixed(4)}_${Number(lon).toFixed(4)}`;

// M8: Persist & restore user state safely via localStorage
const STORAGE_KEY = "clear_air_window_state_v1";
function loadSavedState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

const NO_DATA_COLOR = "#64748b";

// H7: Normalize API payload so missing fields never crash the page with a TypeError
function sanitizeApiResponse(raw) {
  if (!raw || typeof raw !== "object" || !Array.isArray(raw.grounds)) {
    throw new Error(raw?.error || raw?.message || "Unexpected server response.");
  }
  const grounds = raw.grounds
    .filter((g) => g && typeof g === "object")
    .map((g, idx) => ({
      ...g,
      ground_id: String(g.ground_id || `ground-${idx}`),
      ground_name: String(g.ground_name || "Unnamed ground"),
      lat: Number.isFinite(Number(g.lat)) ? Number(g.lat) : 0,
      lon: Number.isFinite(Number(g.lon)) ? Number(g.lon) : 0,
      college_distance_km: Number.isFinite(Number(g.college_distance_km))
        ? Number(g.college_distance_km)
        : 0,
      trust: g.trust || "Model Only",
      trust_reason: g.trust_reason || "",
      station: g.station && typeof g.station === "object" ? g.station : null,
      station_lookup: g.station_lookup && typeof g.station_lookup === "object" ? g.station_lookup : null,
      model_estimate: g.model_estimate && typeof g.model_estimate === "object" ? g.model_estimate : null,
      hourly_forecast: Array.isArray(g.hourly_forecast) ? g.hourly_forecast : [],
    }));
  const best =
    raw.best_pick && typeof raw.best_pick === "object" && raw.best_pick.ground_name
      ? raw.best_pick
      : null;
  const warnings = Array.isArray(raw.warnings) ? raw.warnings.filter((w) => typeof w === "string") : [];
  return { ...raw, grounds, best_pick: best, warnings };
}

function age(iso) {
  if (!iso) return "No reading";
  const parsed = new Date(iso).getTime();
  if (Number.isNaN(parsed)) return "Unknown time";
  const diffMin = Math.round((Date.now() - parsed) / 60000);
  if (diffMin < -15) return "Invalid clock";
  const m = Math.max(0, diffMin);
  if (m < 60) return `${m} min ago`;
  if (m < 24 * 60) return `${Math.floor(m / 60)} h ${m % 60} min ago`;
  const days = Math.floor(m / (24 * 60));
  const remH = Math.floor((m % (24 * 60)) / 60);
  return `${days}d ${remH}h ago (Stale)`;
}

// "Current PM2.5": a real station value when we have one, otherwise the weather-model estimate
// (clearly labelled), so the cell is never an unexplained dash.
function currentPm25(g) {
  if (g?.station?.pm25 != null) {
    const note = g.station.stale ? "µg/m³ · stale" : g.station.distant ? "µg/m³ · distant station" : "µg/m³";
    return { value: g.station.pm25, note, isModel: false };
  }
  if (g?.model_estimate?.pm25 != null) {
    return { value: g.model_estimate.pm25, note: "µg/m³ · model estimate", isModel: true };
  }
  return { value: "—", note: "", isModel: false };
}

function stationDistanceText(g) {
  if (g?.station) return `${g.station.distance_km} km${g.station.distant ? " (distant)" : ""}`;
  const km = g?.station_lookup?.searched_km;
  return km ? `None within ${km} km` : "—";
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

// H9: Nominatim 1 req/sec serial queue + cache (respects OSM Nominatim usage policy)
const _nominatimCache = new Map();
let _nominatimQueue = Promise.resolve();
let _lastNominatimTs = 0;

async function nominatimFetch(url, timeoutMs = 7000) {
  if (_nominatimCache.has(url)) {
    return _nominatimCache.get(url);
  }
  const task = _nominatimQueue.then(async () => {
    const waitMs = Math.max(0, 1100 - (Date.now() - _lastNominatimTs));
    if (waitMs > 0) await new Promise((r) => setTimeout(r, waitMs));
    _lastNominatimTs = Date.now();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(url, { signal: controller.signal });
      if (!res.ok) throw new Error(`Nominatim returned ${res.status}`);
      const json = await res.json();
      if (_nominatimCache.size > 100) _nominatimCache.clear();
      _nominatimCache.set(url, json);
      return json;
    } finally {
      clearTimeout(timer);
    }
  });
  _nominatimQueue = task.catch(() => {});
  return task;
}

// Case-insensitive search helper (button-click only; H8: requests English labels; H9: queued & cached)
async function searchPlaces(query, biasLat = null, biasLon = null) {
  const normalized = normalizeText(query);
  let url = `https://nominatim.openstreetmap.org/search?format=json&addressdetails=1&accept-language=en&limit=8&countrycodes=in&q=${encodeURIComponent(
    normalized
  )}`;
  if (biasLat != null && biasLon != null) {
    const delta = 0.45; // ~50 km box around college
    const left = biasLon - delta;
    const right = biasLon + delta;
    const top = biasLat + delta;
    const bottom = biasLat - delta;
    url += `&viewbox=${left},${top},${right},${bottom}&bounded=0`;
  }
  return nominatimFetch(url);
}

// Optional Ola Maps Places Autocomplete for smaller Indian turfs, school & local grounds
async function searchOlaMapsGrounds(query, biasLat, biasLon, filterGrounds = true) {
  if (!OLA_MAPS_API_KEY) return [];
  const normalized = normalizeText(query);
  const params = new URLSearchParams({
    input: normalized,
    api_key: OLA_MAPS_API_KEY,
  });
  if (biasLat != null && biasLon != null) {
    params.set("location", `${biasLat},${biasLon}`);
    params.set("radius", "20000");
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 6000);
  try {
    const res = await fetch(
      `https://api.olamaps.io/places/v1/autocomplete?${params.toString()}`,
      {
        headers: {
          "X-Request-Id":
            typeof crypto !== "undefined" && crypto.randomUUID
              ? crypto.randomUUID()
              : String(Date.now()),
        },
        signal: controller.signal,
      }
    );
    if (!res.ok) return [];
    const json = await res.json();
    const mapped = (json.predictions || [])
      .filter((p) => p.geometry?.location?.lat != null && p.geometry?.location?.lng != null)
      .map((p) => ({
        place_id: `ola-${p.place_id || p.reference}`,
        name: p.structured_formatting?.main_text || p.description?.split(",")[0] || "",
        display_name: p.description || "",
        lat: p.geometry.location.lat,
        lon: p.geometry.location.lng,
        types: p.types || [],
        source: "Ola Maps",
      }));
    return filterGrounds ? mapped.filter(isVerifiedCricketGround) : mapped;
  } catch {
    return [];
  } finally {
    clearTimeout(timer);
  }
}

// Combined case-insensitive verified cricket ground search (allowNominatim=false for live typing per H9)
async function searchVerifiedGrounds(query, biasLat, biasLon, cachedNearby = [], allowNominatim = true) {
  const q = normalizeText(query);
  const matches = [];
  const seen = new Set();

  const pushUnique = (item) => {
    const key = normalizeText(item.name || item.display_name?.split(",")[0]);
    if (!key || seen.has(key)) return;
    seen.add(key);
    matches.push(item);
  };

  // 1. Instant case-insensitive match against already-discovered nearby grounds
  for (const g of cachedNearby) {
    if (normalizeText(g.ground_name).includes(q)) {
      pushUnique({
        place_id: g.ground_id,
        name: g.ground_name,
        display_name: `${g.ground_name} (${g.distance_km} km from college • Verified)`,
        lat: g.lat,
        lon: g.lon,
        type: "pitch",
        source: "Verified Nearby",
      });
    }
  }

  // 2. Optional Ola Maps (better coverage for smaller local/box-cricket/school grounds)
  const olaResults = await searchOlaMapsGrounds(q, biasLat, biasLon).catch(() => []);
  olaResults.forEach(pushUnique);

  // 3. Nominatim ONLY on explicit button press (H9: no Nominatim autocomplete)
  if (allowNominatim) {
    const nomResults = await searchPlaces(q, biasLat, biasLon).catch(() => []);
    nomResults
      .filter(isVerifiedCricketGround)
      .forEach((p) => pushUnique({ ...p, source: "OpenStreetMap" }));
  }

  return matches.slice(0, 8);
}

// Verify whether a clicked map coordinate is on/near an actual sports/cricket venue (queued Nominatim reverse)
async function verifyGroundAtCoordinate(lat, lon) {
  try {
    const json = await nominatimFetch(
      `https://nominatim.openstreetmap.org/reverse?format=json&zoom=18&addressdetails=1&accept-language=en&lat=${lat}&lon=${lon}`
    );
    const candidate = {
      class: json.class || json.category || "",
      type: json.type || json.addresstype || "",
      name: json.name || json.display_name?.split(",")[0] || "",
      display_name: json.display_name || "",
    };
    if (!isVerifiedCricketGround(candidate)) {
      return null;
    }
    return {
      ground_id: `osm-${json.osm_type || "pt"}-${json.osm_id || Date.now()}`,
      ground_name: candidate.name || "Verified Cricket Ground",
      lat: Number(Number(json.lat ?? lat).toFixed(4)),
      lon: Number(Number(json.lon ?? lon).toFixed(4)),
    };
  } catch {
    return null;
  }
}

// Reverse-geocode lat/lon to a readable place name for Current Location
async function reverseGeocode(lat, lon) {
  try {
    const json = await nominatimFetch(
      `https://nominatim.openstreetmap.org/reverse?format=json&accept-language=en&lat=${lat}&lon=${lon}`
    );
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

// Auto-discover real cricket grounds & stadiums within ~15 km (H9: queued 1 req/s Nominatim + Ola Maps)
async function fetchNearbyCricketGrounds(lat, lon, radiusKm = 15) {
  const delta = radiusKm / 111; // ~0.135 deg for 15 km
  const viewbox = `${(lon - delta).toFixed(4)},${(lat + delta).toFixed(4)},${(lon + delta).toFixed(4)},${(lat - delta).toFixed(4)}`;

  const fetchBounded = async (term) => {
    try {
      const url = `https://nominatim.openstreetmap.org/search?format=json&addressdetails=1&accept-language=en&limit=10&bounded=1&viewbox=${viewbox}&q=${encodeURIComponent(term)}`;
      return await nominatimFetch(url);
    } catch {
      return [];
    }
  };

  // Run Ola Maps in parallel; Nominatim calls automatically serialize at >=1.1s spacing via nominatimFetch
  const [olaGrounds, olaTurfs, cricketRows, stadiumRows] = await Promise.all([
    searchOlaMapsGrounds("cricket ground", lat, lon).catch(() => []),
    searchOlaMapsGrounds("cricket stadium", lat, lon).catch(() => []),
    fetchBounded("cricket"),
    fetchBounded("stadium"),
  ]);

  const seen = new Set();
  const list = [];
  for (const el of [...olaGrounds, ...olaTurfs, ...cricketRows, ...stadiumRows]) {
    if (!isVerifiedCricketGround(el)) continue;
    const gLat = Number(el.lat);
    const gLon = Number(el.lon);
    const name = (el.name || el.display_name?.split(",")[0] || "").trim();
    if (!Number.isFinite(gLat) || !Number.isFinite(gLon) || name.length < 3) continue;
    const dist = distanceKm(lat, lon, gLat, gLon);
    if (dist > radiusKm + 3) continue;
    const key = normalizeText(name);
    if (seen.has(key)) continue;
    seen.add(key);
    list.push({
      ground_id: `osm-${el.osm_type || "loc"}-${el.osm_id || el.place_id || list.length}`,
      ground_name: name,
      lat: Number(gLat.toFixed(4)),
      lon: Number(gLon.toFixed(4)),
      distance_km: dist,
    });
  }
  list.sort((a, b) => a.distance_km - b.distance_km);
  return list.slice(0, 10);
}

// H10: Always generate today's timestamps & honour user's hours, maxKm, and maxSafeAqi in Demo/Sample mode
function buildSampleData(college, grounds, hours, maxKm = 10, maxSafeAqi = 150) {
  const today = new Date();
  const startH = Math.max(0, Math.min(23, Math.floor(hours.start)));
  const endH = Math.max(startH + 1, Math.min(24, Math.floor(hours.end)));
  const mappedGrounds = grounds.map((g, idx) => {
    const colDist = distanceKm(college.lat, college.lon, g.lat, g.lon);
    const stationDist = Number((1.2 + (idx % 4) * 2.4).toFixed(1));
    const ageMin = 15 + idx * 55;
    const trust =
      stationDist <= 3 && ageMin <= 60
        ? "High"
        : stationDist <= 8 && ageMin <= 180
          ? "Medium"
          : "Low";
    const trustWeight = trust === "High" ? 0.72 : trust === "Medium" ? 0.35 : 0.08;
    const baseAqi = 95 + ((idx * 23) % 65);

    const hourly = [];
    for (let h = startH; h < endH; h++) {
      const dt = new Date(today);
      dt.setHours(h, 0, 0, 0);
      const offset = h === Math.floor((startH + endH) / 2) ? -14 : (h % 3) * 8;
      const predictedAqi = Math.max(45, baseAqi + offset);
      const scoreRaw = Number((100 - 0.25 * predictedAqi - 2.0 * colDist - 12.0 * (1 - trustWeight)).toFixed(2));
      hourly.push({
        hour: dt.toISOString(),
        hour_ist: `${String(h).padStart(2, "0")}:00 IST`,
        model_pm25: Number((predictedAqi * 0.45).toFixed(1)),
        corrected_pm25: Number((predictedAqi * 0.48).toFixed(1)),
        predicted_aqi: predictedAqi,
        temp_c: Number((26.5 - (h - startH) * 0.6).toFixed(1)),
        wind_kmh: Number((10.5 + (h === startH + 1 ? 3.5 : 0.8)).toFixed(1)),
        rain_pct: h === startH + 2 ? 35 : 5,
        humidity_pct: Math.round(48 + (h - startH) * 4),
        score: Math.max(0, Math.min(100, scoreRaw)),
        score_raw: scoreRaw,
      });
    }

    return {
      ground_id: g.ground_id,
      ground_name: g.ground_name,
      lat: g.lat,
      lon: g.lon,
      college_distance_km: colDist,
      forecast_status: "complete",
      station: {
        station_id: `sample-${idx + 1}`,
        station_name: `Sample Station ${idx + 1}`,
        lat: Number((g.lat + 0.008).toFixed(4)),
        lon: Number((g.lon + 0.008).toFixed(4)),
        distance_km: stationDist,
        pm25: Number((baseAqi * 0.52).toFixed(1)),
        aqi: baseAqi + 12,
        aqi_category: aqiCategory(baseAqi + 12),
        reported_at: new Date(Date.now() - ageMin * 60000).toISOString(),
        age_minutes: ageMin,
      },
      trust,
      trust_weight: trustWeight,
      trust_reason:
        trust === "High"
          ? `Sample station ${stationDist} km away, reported ${ageMin} min ago`
          : trust === "Medium"
            ? `Sample station ${stationDist} km away, reported ${ageMin} min ago`
            : `Rough estimate: sample station ${stationDist} km away, reported ${ageMin} min ago`,
      hourly_forecast: hourly,
    };
  });

  const eligible = mappedGrounds.filter((g) => g.college_distance_km <= maxKm);
  const allSlots = [];
  eligible.forEach((g) => {
    (g.hourly_forecast ?? []).forEach((h) => {
      allSlots.push({
        ground_id: g.ground_id,
        ground_name: g.ground_name,
        recommended_hour: h.hour,
        hour_ist: h.hour_ist,
        predicted_aqi: h.predicted_aqi,
        aqi_category: aqiCategory(h.predicted_aqi),
        trust: g.trust,
        score_raw: h.score_raw,
        note: `${g.trust_reason}. Calculated from simulated sample data.`,
      });
    });
  });
  allSlots.sort((a, b) => b.score_raw - a.score_raw || a.predicted_aqi - b.predicted_aqi);
  const safeSlots = allSlots.filter((s) => s.predicted_aqi <= maxSafeAqi);
  const bestPick = safeSlots[0] || null;
  const noSafeWindow = allSlots.length > 0 && safeSlots.length === 0;
  const leastBad = noSafeWindow
    ? [...allSlots].sort((a, b) => a.predicted_aqi - b.predicted_aqi)[0]
    : null;

  return {
    generated_at: new Date().toISOString(),
    forecast_status: "complete",
    best_pick: bestPick,
    no_safe_window: noSafeWindow,
    max_safe_aqi: maxSafeAqi,
    least_bad_option: leastBad,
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

// 1. Circular AQI Arc Gauge (BreatheairMind style)
function AqiGauge({ aqi, category }) {
  const pct = Math.min(1, Math.max(0.04, aqi / 300));
  const arcLen = 188.5; // Semi-circle circumference for r=60
  const dashOffset = arcLen * (1 - pct);
  const strokeColor = aqiColor(aqi);

  return (
    <div className="gauge-wrap">
      <svg className="gauge-svg" viewBox="0 0 150 90">
        <path
          d="M 15 75 A 60 60 0 0 1 135 75"
          fill="none"
          stroke="rgba(255,255,255,0.22)"
          strokeWidth="12"
          strokeLinecap="round"
        />
        <path
          d="M 15 75 A 60 60 0 0 1 135 75"
          fill="none"
          stroke={strokeColor}
          strokeWidth="12"
          strokeLinecap="round"
          strokeDasharray={arcLen}
          strokeDashoffset={dashOffset}
          style={{ transition: "stroke-dashoffset 0.6s ease" }}
        />
      </svg>
      <div className="gauge-text">
        <div className="gauge-value">{aqi}</div>
        <div className="gauge-label">{category}</div>
      </div>
    </div>
  );
}

// 2. Smooth SVG Hourly Forecast Line Chart
function ForecastLineChart({ forecast }) {
  if (!forecast || forecast.length === 0) return null;
  const w = 520;
  const h = 140;
  const padX = 32;
  const padY = 24;
  const maxAqi = Math.max(...forecast.map((d) => d.predicted_aqi), 150);
  const minAqi = Math.min(...forecast.map((d) => d.predicted_aqi), 40);
  const range = Math.max(10, maxAqi - minAqi);

  const pts = forecast.map((d, i) => {
    const x =
      forecast.length === 1
        ? w / 2
        : padX + (i / (forecast.length - 1)) * (w - padX * 2);
    const y = h - padY - ((d.predicted_aqi - minAqi) / range) * (h - padY * 2);
    return { ...d, x, y };
  });

  const linePath = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x} ${p.y}`).join(" ");
  const areaPath = `${linePath} L ${pts[pts.length - 1].x} ${h - padY} L ${pts[0].x} ${h - padY} Z`;

  return (
    <div className="svg-chart-wrap">
      <svg className="svg-chart" viewBox={`0 0 ${w} ${h}`}>
        <defs>
          <linearGradient id="aqiAreaGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#0f766e" stopOpacity="0.28" />
            <stop offset="100%" stopColor="#0f766e" stopOpacity="0.02" />
          </linearGradient>
        </defs>
        <path d={areaPath} fill="url(#aqiAreaGrad)" />
        <path d={linePath} fill="none" stroke="#0f766e" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
        {pts.map((p) => (
          <g key={p.hour}>
            <circle cx={p.x} cy={p.y} r="5" fill="#fff" stroke={aqiColor(p.predicted_aqi)} strokeWidth="3" />
            <text x={p.x} y={p.y - 10} textAnchor="middle" fontSize="11" fontWeight="700" fill="#0f172a">
              {p.predicted_aqi}
            </text>
            <text x={p.x} y={h - 6} textAnchor="middle" fontSize="10" fontWeight="600" fill="#64748b">
              {shortTime(p.hour)}
            </text>
          </g>
        ))}
      </svg>
    </div>
  );
}

// 3. Ground Comparison Bar Chart (side-by-side with Practice Intensity limit line)
function GroundComparisonBars({ grounds, limitAqi, modeLabel }) {
  if (!grounds || grounds.length === 0) return null;
  const rows = grounds.map((g) => {
    const top = topSlot(g);
    return {
      id: g.ground_id,
      name: g.ground_name.length > 16 ? g.ground_name.slice(0, 15) + "…" : g.ground_name,
      aqi: top ? top.predicted_aqi : null,
    };
  });

  // M12: Taller mobile-friendly chart with readable 12px+ labels
  const w = 460;
  const h = 195;
  const padL = 40;
  const padR = 16;
  const padT = 26;
  const padB = 38;
  const chartH = h - padT - padB;
  const maxVal = Math.max(limitAqi + 30, ...rows.map((r) => r.aqi ?? 0), 150);

  const yFor = (val) => padT + chartH - (val / maxVal) * chartH;
  const slotW = (w - padL - padR) / rows.length;
  const barW = Math.min(48, slotW * 0.55);
  const limitY = yFor(limitAqi);

  return (
    <div className="comp-bar-card">
      <div className="comp-bar-title">
        <span>Best AQI by Ground</span>
        <span style={{ color: "#dc2626", fontWeight: 600 }}>
          — — {modeLabel} Limit ({limitAqi})
        </span>
      </div>
      <svg className="comp-bar-svg" viewBox={`0 0 ${w} ${h}`}>
        {/* Baseline */}
        <line x1={padL} y1={padT + chartH} x2={w - padR} y2={padT + chartH} stroke="#cbd5e1" strokeWidth="1" />

        {/* Safety limit dashed line */}
        <line
          x1={padL}
          y1={limitY}
          x2={w - padR}
          y2={limitY}
          stroke="#dc2626"
          strokeWidth="1.5"
          strokeDasharray="5 4"
        />
        <text x={padL - 6} y={limitY + 4} textAnchor="end" fontSize="12" fontWeight="700" fill="#dc2626">
          {limitAqi}
        </text>

        {/* Ground bars */}
        {rows.map((r, i) => {
          const cx = padL + i * slotW + slotW / 2;
          const x = cx - barW / 2;
          if (r.aqi == null) {
            return (
              <g key={r.id}>
                <text x={cx} y={padT + chartH - 8} textAnchor="middle" fontSize="12" fontWeight="700" fill={NO_DATA_COLOR}>
                  No data
                </text>
                <text x={cx} y={h - 12} textAnchor="middle" fontSize="12" fontWeight="600" fill="#334155">
                  {r.name}
                </text>
              </g>
            );
          }
          const y = yFor(r.aqi);
          const bh = Math.max(4, padT + chartH - y);
          return (
            <g key={r.id}>
              <rect x={x} y={y} width={barW} height={bh} rx="6" fill={aqiColor(r.aqi)} />
              <text x={cx} y={y - 6} textAnchor="middle" fontSize="13" fontWeight="800" fill="#0f172a">
                {r.aqi}
              </text>
              <text x={cx} y={h - 12} textAnchor="middle" fontSize="12" fontWeight="600" fill="#334155">
                {r.name}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

// 4. Wind Speed Mini Bars (km/h per hour)
function WindMiniBars({ forecast }) {
  if (!forecast || forecast.length === 0) return null;
  const maxWind = Math.max(...forecast.map((d) => d.wind_kmh ?? 0), 15);

  return (
    <div className="wind-bars-wrap">
      <div className="wind-bars-label">Hourly Wind Speed (km/h)</div>
      <div className="wind-bars-grid">
        {forecast.map((d) => {
          const pct = Math.max(12, Math.round(((d.wind_kmh ?? 0) / maxWind) * 100));
          return (
            <div key={d.hour} className="wind-bar-col">
              <span className="wind-bar-val">{d.wind_kmh}</span>
              <div className="wind-bar-fill" style={{ height: `${pct}%` }} />
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default function App() {
  const saved = useRef(loadSavedState()).current;
  const [college, setCollege] = useState(
    saved?.college?.name && Number.isFinite(saved.college.lat) && Number.isFinite(saved.college.lon)
      ? saved.college
      : {
          name: "Saurashtra University, Rajkot",
          lat: 22.2904,
          lon: 70.7429,
        }
  );
  // M5/M6: Keep manual coordinate & distance drafts as strings so fields can be emptied cleanly
  const [coordDraft, setCoordDraft] = useState({
    lat: String(college.lat),
    lon: String(college.lon),
  });
  // C4: Start with an empty grounds list in live mode (or restore user's own saved grounds via M8)
  const [grounds, setGrounds] = useState(Array.isArray(saved?.grounds) ? saved.grounds.slice(0, 5) : []);
  const [demoMode, setDemoMode] = useState(false);

  // Search states
  const [collegeQuery, setCollegeQuery] = useState("");
  const [collegeResults, setCollegeResults] = useState([]);
  const [collegeSearching, setCollegeSearching] = useState(false);

  const [newName, setNewName] = useState("");
  const [groundResults, setGroundResults] = useState([]);
  const [groundSearching, setGroundSearching] = useState(false);
  const [suggestedGrounds, setSuggestedGrounds] = useState([]);
  const [suggesting, setSuggesting] = useState(false);
  const [pinMode, setPinMode] = useState(false);

  const [locating, setLocating] = useState(false);
  const [hours, setHours] = useState(
    saved?.hours && Number.isInteger(saved.hours.start) && Number.isInteger(saved.hours.end)
      ? saved.hours
      : { start: 14, end: 18 }
  );
  const [maxKm, setMaxKm] = useState(Number.isFinite(saved?.maxKm) ? saved.maxKm : 10);
  const [maxKmInput, setMaxKmInput] = useState(String(Number.isFinite(saved?.maxKm) ? saved.maxKm : 10));
  const [practiceMode, setPracticeMode] = useState(
    saved?.practiceMode && PRACTICE_MODES[saved.practiceMode] ? saved.practiceMode : "match"
  );
  const [copied, setCopied] = useState(false);
  const [data, setData] = useState(null);
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);

  // H5/H6: Request lifecycle refs to abort stale fetches and keep auto-refresh in sync
  const requestIdRef = useRef(0);
  const abortRef = useRef(null);
  const findWindowRef = useRef(null);

  function cancelInFlight() {
    requestIdRef.current += 1;
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    setLoading(false);
  }

  // Combined College/Campus search (Ola Maps for typo-tolerant Indian search + Nominatim)
  async function searchColleges(query) {
    const q = normalizeText(query);
    const [olaRes, nomRes] = await Promise.all([
      searchOlaMapsGrounds(q, null, null, false).catch(() => []),
      searchPlaces(q).catch(() => []),
    ]);
    const seen = new Set();
    const merged = [];
    for (const item of [...olaRes, ...nomRes]) {
      const key = normalizeText(item.display_name || item.name);
      if (!key || seen.has(key)) continue;
      seen.add(key);
      merged.push(item);
    }
    return merged.slice(0, 8);
  }

  // 1. College Search
  async function handleCollegeSearch(e) {
    e?.preventDefault();
    if (!collegeQuery.trim()) return;
    setCollegeSearching(true);
    setMessage("");
    try {
      const results = await searchColleges(collegeQuery.trim());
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

  async function loadSuggestedGrounds(lat, lon) {
    setSuggesting(true);
    try {
      const items = await fetchNearbyCricketGrounds(lat, lon);
      setSuggestedGrounds(items);
    } catch {
      setSuggestedGrounds([]);
    } finally {
      setSuggesting(false);
    }
  }

  function addSuggestedGround(item) {
    if (grounds.length >= 5) {
      return setMessage("You can compare up to 5 grounds.");
    }
    if (grounds.some((g) => g.ground_name.toLowerCase() === item.ground_name.toLowerCase())) {
      return;
    }
    setGrounds([
      ...grounds,
      {
        ground_id: item.ground_id,
        ground_name: item.ground_name,
        lat: item.lat,
        lon: item.lon,
      },
    ]);
    setDemoMode(false);
    setData(null);
    setMessage("");
  }

  function loadDemoSample() {
    cancelInFlight();
    const demoCollege = {
      name: "Saurashtra University, Rajkot",
      lat: 22.2904,
      lon: 70.7429,
    };
    const demoGrounds = mockData.grounds.map(({ ground_id, ground_name, lat, lon }) => ({
      ground_id,
      ground_name,
      lat,
      lon,
    }));
    setCollege(demoCollege);
    setGrounds(demoGrounds);
    setDemoMode(true);
    setData(
      buildSampleData(
        demoCollege,
        demoGrounds,
        hours,
        maxKm,
        PRACTICE_MODES[practiceMode].cautionMax
      )
    );
    setMessage(
      "DEMO MODE: Showing simulated sample data generated for today. Search your college and add real grounds for live AWS data."
    );
  }

  function selectCollege(place) {
    cancelInFlight();
    const lat = Number(Number(place.lat).toFixed(4));
    const lon = Number(Number(place.lon).toFixed(4));
    setCollege({
      name: place.name || place.display_name.split(",")[0],
      lat,
      lon,
    });
    setCollegeResults([]);
    setCollegeQuery("");
    setGrounds([]);
    setGroundResults([]);
    setDemoMode(false);
    setData(null);
    setMessage("");
    loadSuggestedGrounds(lat, lon);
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
        setGrounds([]);
        setGroundResults([]);
        setDemoMode(false);
        setLocating(false);
        setData(null);
        loadSuggestedGrounds(lat, lon);
      },
      () => {
        setLocating(false);
        setMessage(
          "Could not get your location. Please allow location access or use the search bar."
        );
      }
    );
  }

  // M8: Save non-demo user selections to localStorage so reload keeps them
  useEffect(() => {
    if (demoMode) return;
    try {
      localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ college, grounds, hours, maxKm, practiceMode })
      );
    } catch {
      // ignore storage quota/privacy errors
    }
  }, [college, grounds, hours, maxKm, practiceMode, demoMode]);

  useEffect(() => {
    setCoordDraft({ lat: String(college.lat), lon: String(college.lon) });
  }, [college.lat, college.lon]);

  // M4/H9: Debounced live autocomplete for College Search uses Ola Maps ONLY (resets searching on cleanup)
  useEffect(() => {
    const q = normalizeText(collegeQuery);
    if (q.length < 3 || !OLA_MAPS_API_KEY) {
      setCollegeResults([]);
      setCollegeSearching(false);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      setCollegeSearching(true);
      try {
        const results = await searchOlaMapsGrounds(q, null, null, false);
        if (!cancelled) setCollegeResults(results);
      } catch {
        if (!cancelled) setCollegeResults([]);
      } finally {
        if (!cancelled) setCollegeSearching(false);
      }
    }, 350);
    return () => {
      cancelled = true;
      clearTimeout(timer);
      setCollegeSearching(false);
    };
  }, [collegeQuery]);

  // M4/H9: Debounced live autocomplete for Grounds uses local cache + Ola Maps ONLY (resets searching on cleanup)
  useEffect(() => {
    const q = normalizeText(newName);
    if (q.length < 3 || !/[a-z]{3,}/.test(q)) {
      setGroundResults([]);
      setGroundSearching(false);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      setGroundSearching(true);
      try {
        const results = await searchVerifiedGrounds(
          q,
          college.lat,
          college.lon,
          suggestedGrounds,
          false
        );
        if (!cancelled) setGroundResults(results);
      } catch {
        if (!cancelled) setGroundResults([]);
      } finally {
        if (!cancelled) setGroundSearching(false);
      }
    }, 350);
    return () => {
      cancelled = true;
      clearTimeout(timer);
      setGroundSearching(false);
    };
  }, [newName, college.lat, college.lon, suggestedGrounds]);

  // 3. Verified Cricket Ground Search (case-insensitive + rejects non-ground places)
  async function handleGroundSearch(e) {
    e?.preventDefault();
    const cleaned = normalizeText(newName);
    if (!/[a-z]{3,}/.test(cleaned)) {
      return setMessage("Enter a valid cricket ground or stadium name (at least 3 letters).");
    }
    if (grounds.length >= 5) {
      return setMessage("You can compare up to 5 grounds.");
    }
    setGroundSearching(true);
    setMessage("");
    try {
      const results = await searchVerifiedGrounds(
        cleaned,
        college.lat,
        college.lon,
        suggestedGrounds
      );
      setGroundResults(results);
      if (results.length === 0) {
        setMessage(
          "No verified cricket ground, pitch, or stadium matched that search. Try 'Find Nearby Grounds' or check the spelling."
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
    if (!isVerifiedCricketGround(place)) {
      return setMessage("Selected place is not a verified cricket ground or sports venue.");
    }
    const label = (place.name || place.display_name.split(",")[0]).trim();
    const latNum = Number(Number(place.lat).toFixed(4));
    const lonNum = Number(Number(place.lon).toFixed(4));
    const gid = coordGroundId(latNum, lonNum);
    if (grounds.some((g) => g.ground_id === gid || normalizeText(g.ground_name) === normalizeText(label))) {
      return setMessage(`"${label}" is already in your comparison list.`);
    }
    setGrounds([
      ...grounds,
      {
        ground_id: gid,
        ground_name: label,
        lat: latNum,
        lon: lonNum,
      },
    ]);
    setGroundResults([]);
    setNewName("");
    setDemoMode(false);
    setData(null);
    setMessage("");
  }

  // 4. Verified Map Selection: checks OSM Overpass (<= 250 m) so random roads/houses are rejected
  async function addGround(lat, lon) {
    if (!pinMode) return;
    if (grounds.length >= 5) {
      setPinMode(false);
      return setMessage("You can compare up to 5 grounds.");
    }
    if (distanceKm(college.lat, college.lon, lat, lon) > 50) {
      return setMessage("Selected spot is more than 50 km from your college.");
    }
    setMessage("Verifying if a cricket ground or sports pitch exists at that spot…");
    try {
      const verified = await verifyGroundAtCoordinate(lat, lon);
      if (!verified) {
        return setMessage(
          "No verified cricket ground, pitch, or sports venue found at that map location. Random roads or buildings cannot be added."
        );
      }
      if (grounds.some((g) => normalizeText(g.ground_name) === normalizeText(verified.ground_name))) {
        setPinMode(false);
        return setMessage(`"${verified.ground_name}" is already in your list.`);
      }
      setGrounds([
        ...grounds,
        {
          ground_id: verified.ground_id,
          ground_name: verified.ground_name,
          lat: verified.lat,
          lon: verified.lon,
        },
      ]);
      setNewName("");
      setGroundResults([]);
      setPinMode(false);
      setMessage(`Verified & added: ${verified.ground_name}`);
      setData(null);
    } catch {
      setMessage("Could not verify that map location right now. Use search or Nearby Grounds.");
    }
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

  async function findWindow(isAutoRefresh = false) {
    const auto = isAutoRefresh === true;
    if (!grounds.length) return setMessage("Add at least one ground.");
    if (
      !Number.isInteger(hours.start) ||
      !Number.isInteger(hours.end) ||
      hours.start < 0 ||
      hours.end > 24 ||
      hours.start >= hours.end
    ) {
      return setMessage("Pick valid hours between 0 and 24 (End hour must be after Start hour).");
    }
    if (!auto) setMessage("");
    if (demoMode || !API_URL) {
      setData(buildSampleData(college, grounds, hours, maxKm, PRACTICE_MODES[practiceMode].cautionMax));
      return setMessage(
        "DEMO MODE: Showing simulated readings for today. Add real grounds with a connected backend for live data."
      );
    }

    // H5: Abort previous request, enforce 30s timeout (live station search can take a few seconds), and guard with monotonic request ID
    cancelInFlight();
    const reqId = requestIdRef.current;
    const controller = new AbortController();
    abortRef.current = controller;
    const timeoutId = setTimeout(() => controller.abort(), 30000);

    setLoading(true);
    try {
      const res = await fetch(API_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          college_name: college.name,
          college_lat: college.lat,
          college_lon: college.lon,
          max_travel_km: maxKm,
          window_start_hour: hours.start,
          window_end_hour: hours.end,
          max_safe_aqi: PRACTICE_MODES[practiceMode].cautionMax,
          grounds,
        }),
      });
      const text = await res.text();
      let json = null;
      try {
        json = JSON.parse(text);
      } catch {
        json = null;
      }
      if (reqId !== requestIdRef.current) return;
      if (!res.ok) {
        if (res.status === 429) {
          throw new Error(json?.error || "Too many requests — please wait a minute and try again.");
        }
        if (res.status >= 500) {
          throw new Error(json?.error || "The server is temporarily unavailable. Please try again shortly.");
        }
        throw new Error(json?.error || `Request error (${res.status})`);
      }
      const clean = sanitizeApiResponse(json);
      setData(clean);
      setMessage(clean.warnings.join(" "));
    } catch (err) {
      if (reqId !== requestIdRef.current) return;
      const reason =
        err.name === "AbortError"
          ? "The request took longer than 30 seconds (the air-quality service may be slow). Please try again."
          : err.message;
      setMessage(
        auto
          ? `Auto-refresh failed (${reason}). Keeping last loaded results.`
          : `Could not get results: ${reason}`
      );
    } finally {
      clearTimeout(timeoutId);
      if (reqId === requestIdRef.current) {
        abortRef.current = null;
        setLoading(false);
      }
    }
  }

  findWindowRef.current = findWindow;

  // H6: 5-minute auto-refresh always reads the latest inputs via ref and never wipes existing results
  useEffect(() => {
    if (!data || !API_URL || demoMode || grounds.length === 0) return;
    const id = setInterval(() => {
      findWindowRef.current?.(true);
    }, 5 * 60 * 1000);
    return () => clearInterval(id);
  }, [Boolean(data), API_URL, demoMode, grounds.length]);

  const best = data?.best_pick;

  // Find the full winner and runner-up ground objects for the "Why we picked this" comparison
  const winnerGround = best
    ? data?.grounds?.find((g) => g.ground_id === best.ground_id)
    : null;

  const runnerUpGround = best
    ? [...(data?.grounds ?? [])]
      .filter((g) => g.ground_id !== best.ground_id)
      .sort((a, b) => {
        const sc = (g) => {
          const t = topSlot(g);
          return t ? (Number.isFinite(t.score_raw) ? t.score_raw : t.score ?? -Infinity) : -Infinity;
        };
        return sc(b) - sc(a);
      })[0]
    : null;

  const runnerUpTop = runnerUpGround ? topSlot(runnerUpGround) : null;

  return (
    <main>
      <header className="app-header glass-nav">
        <div className="brand-group">
          <div className="brand-icon" aria-hidden="true">
            <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M17.7 7.7a2.5 2.5 0 1 1 1.8 4.3H2" />
              <path d="M9.6 4.6A2 2 0 1 1 11 8H2" />
              <path d="M12.6 19.4A2 2 0 1 0 14 16H2" />
            </svg>
          </div>
          <div>
            <div className="brand-title-row">
              <h1>Clear Air Window</h1>
              <span className="brand-chip">Cricket Planner</span>
            </div>
            <p className="brand-sub">Real-time air quality & ground scheduling</p>
          </div>
        </div>

        <nav className="nav-pills" aria-label="Jump to section">
          {data && <a href="#comparison">Comparison</a>}
          {data && <a href="#timeline">Timeline</a>}
          {data && <a href="#charts">Charts</a>}
        </nav>

        <div className="header-meta">
          {data?.generated_at && (
            <>
              <span className="freshness-pill">
                <i className={`live-dot ${best?.trust === "Low" ? "stale" : ""}`} />
                {API_URL ? "Live" : "Sample"} · {shortTime(data.generated_at)}
              </span>
              <button
                type="button"
                className="btn-secondary btn-refresh"
                onClick={findWindow}
                disabled={loading}
              >
                {loading ? "…" : "Refresh"}
              </button>
            </>
          )}
        </div>
      </header>

      {demoMode && (
        <section
          className="card"
          role="status"
          style={{ borderLeft: "5px solid #0284c7", background: "#f0f9ff" }}
        >
          <strong style={{ color: "#0369a1" }}>SAMPLE / DEMO DATA</strong> — These readings and grounds
          are simulated for today&apos;s hours and your travel limit. Search a college and add real grounds
          for live AWS readings.
        </section>
      )}

      {data &&
        !best &&
        !data.no_safe_window &&
        data.grounds.length > 0 &&
        data.grounds.every((g) => g.college_distance_km > maxKm) && (
          <section
            className="card"
            role="status"
            style={{ borderLeft: "5px solid #d97706", background: "#fffbeb" }}
          >
            <h2 style={{ color: "#92400e", marginTop: 0 }}>
              All selected grounds are beyond your {maxKm} km travel limit
            </h2>
            <p style={{ margin: "4px 0" }}>
              The closest ground is{" "}
              <strong>
                {Math.min(...data.grounds.map((g) => g.college_distance_km)).toFixed(1)} km
              </strong>{" "}
              away. Increase <strong>Max Travel Distance</strong> or choose a closer ground to see a
              recommended window.
            </p>
          </section>
        )}

      {data?.no_safe_window && (
        <section
          className="card"
          role="alert"
          style={{ borderLeft: "5px solid #dc2626", background: "#fef2f2" }}
        >
          <h2 style={{ color: "#991b1b", marginTop: 0 }}>No safe window in this time range</h2>
          <p style={{ margin: "4px 0" }}>
            Every hour you selected is above the AQI limit for{" "}
            <strong>{PRACTICE_MODES[practiceMode].label}</strong> (AQI {data.max_safe_aqi}).
            We are not recommending a slot. Try another day, a later time, or indoor drills.
          </p>
          {data.least_bad_option && (
            <p style={{ margin: "4px 0", color: "#7f1d1d" }}>
              For reference only, the lowest reading was AQI{" "}
              <strong>{data.least_bad_option.predicted_aqi}</strong> at{" "}
              {data.least_bad_option.ground_name}, {data.least_bad_option.hour_ist}.
            </p>
          )}
        </section>
      )}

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
            <AqiGauge aqi={best.predicted_aqi} category={best.aqi_category} />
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
                      Station: <strong>{winnerGround.station ? `${winnerGround.station.distance_km} km away` : "none found"}</strong>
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
                      Station: <strong>{runnerUpGround.station ? `${runnerUpGround.station.distance_km} km away` : "none found"}</strong>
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

      {best && winnerGround && (
        <section className="kpi-strip">
          <div className="kpi-tile">
            <span className="kpi-label">Winning AQI</span>
            <span className="kpi-value" style={{ color: aqiColor(best.predicted_aqi) }}>
              {best.predicted_aqi}
            </span>
            <span className="kpi-sub">{best.aqi_category}</span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">{winnerGround.station ? "Station PM2.5" : "PM2.5 (model)"}</span>
            <span className="kpi-value">
              {currentPm25(winnerGround).value} <small style={{ fontSize: "0.75rem" }}>µg/m³</small>
            </span>
            <span className="kpi-sub">
              {winnerGround.station
                ? `${winnerGround.station.distance_km} km from ground`
                : "no station reporting nearby"}
            </span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">Station Freshness</span>
            <span className="kpi-value">
              {winnerGround.station
                ? age(winnerGround.station.reported_at || winnerGround.station.last_reported)
                : "Model only"}
            </span>
            <span className="kpi-sub">{winnerGround.trust} trust reading</span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">Travel Distance</span>
            <span className="kpi-value">{winnerGround.college_distance_km} km</span>
            <span className="kpi-sub">From {college.name.split(",")[0]}</span>
          </div>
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
                        type="text"
                        inputMode="decimal"
                        value={coordDraft[k]}
                        onChange={(e) => setCoordDraft({ ...coordDraft, [k]: e.target.value })}
                        onBlur={() => {
                          const raw = coordDraft[k].trim();
                          const num = Number(raw);
                          const [lo, hi] = k === "lat" ? [6, 37.5] : [68, 98];
                          if (!raw || !Number.isFinite(num) || num < lo || num > hi) {
                            setCoordDraft({ lat: String(college.lat), lon: String(college.lon) });
                            setMessage(
                              `${k.toUpperCase()} must be a valid India coordinate (${lo} to ${hi}).`
                            );
                            return;
                          }
                          setCollege({ ...college, [k]: Number(num.toFixed(4)) });
                        }}
                      />
                    </label>
                  ))}
                </div>
              </details>
            </div>

            <label>
              From Hour (IST)
              <select
                value={hours.start}
                onChange={(e) => {
                  const nextStart = Number(e.target.value);
                  setHours({
                    start: nextStart,
                    end: hours.end <= nextStart ? Math.min(24, nextStart + 1) : hours.end,
                  });
                }}
              >
                {Array.from({ length: 24 }, (_, h) => (
                  <option key={h} value={h}>
                    {String(h).padStart(2, "0")}:00
                  </option>
                ))}
              </select>
            </label>

            <label>
              To Hour (IST)
              <select
                value={hours.end}
                onChange={(e) => setHours({ ...hours, end: Number(e.target.value) })}
              >
                {Array.from({ length: 24 }, (_, idx) => idx + 1).map((h) => (
                  <option key={h} value={h} disabled={h <= hours.start}>
                    {String(h).padStart(2, "0")}:00
                  </option>
                ))}
              </select>
            </label>

            <label className="full-width">
              Max Travel Distance (km)
              <input
                type="text"
                inputMode="numeric"
                value={maxKmInput}
                onChange={(e) => {
                  const val = e.target.value;
                  setMaxKmInput(val);
                  const n = Number(val);
                  if (val.trim() !== "" && Number.isFinite(n) && n >= 1 && n <= 1000) {
                    setMaxKm(n);
                  }
                }}
                onBlur={() => {
                  const n = Number(maxKmInput);
                  if (!maxKmInput.trim() || !Number.isFinite(n) || n < 1 || n > 1000) {
                    setMaxKmInput(String(maxKm));
                    setMessage("Max Travel Distance must be between 1 and 1000 km.");
                  } else {
                    setMaxKm(n);
                    setMaxKmInput(String(n));
                  }
                }}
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
                    onClick={() => {
                      if (key !== practiceMode) {
                        setPracticeMode(key);
                        if (data) {
                          setData(null);
                          setMessage("Practice mode changed. Click 'Find best window' to refresh the recommendation.");
                        }
                      }
                    }}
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
                Searches near your selected college. Or use "Verify Spot on Map" above the map.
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
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
              <span className="hint-text" style={{ margin: 0, fontWeight: 600 }}>
                Suggested Grounds Nearby (15 km)
              </span>
              <button
                type="button"
                className="btn-secondary"
                style={{ padding: "4px 10px", fontSize: "0.78rem" }}
                onClick={() => loadSuggestedGrounds(college.lat, college.lon)}
                disabled={suggesting}
              >
                {suggesting ? "Finding…" : "Find Nearby Grounds"}
              </button>
            </div>
            {suggestedGrounds.length > 0 && (
              <ul className="grounds-list" style={{ marginBottom: 10 }}>
                {suggestedGrounds.map((item) => {
                  const alreadyAdded = grounds.some(
                    (g) => g.ground_name.toLowerCase() === item.ground_name.toLowerCase()
                  );
                  return (
                    <li key={item.ground_id}>
                      <button
                        type="button"
                        className="btn-secondary"
                        style={{ padding: "4px 10px", fontSize: "0.8rem", opacity: alreadyAdded ? 0.5 : 1 }}
                        disabled={alreadyAdded || grounds.length >= 5}
                        onClick={() => addSuggestedGround(item)}
                      >
                        {alreadyAdded ? "✓ " : "+ "}
                        {item.ground_name} ({item.distance_km} km)
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
            <h3 className="card-title" style={{ marginBottom: 4 }}>
              Grounds to Compare ({grounds.length}/5)
            </h3>
            {grounds.length === 0 ? (
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <p className="hint-text" style={{ margin: 0 }}>
                  No grounds added yet. Search above or click "Find Nearby Grounds".
                </p>
                <button
                  type="button"
                  className="btn-secondary"
                  style={{ padding: "4px 10px", fontSize: "0.78rem" }}
                  onClick={loadDemoSample}
                >
                  Load Demo Data
                </button>
              </div>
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
          <h2 className="card-title" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span>
              Interactive Map{" "}
              <span className="hint-text">
                {pinMode
                  ? "Click a cricket ground/stadium on the map to verify & add"
                  : "Showing verified grounds & matched stations"}
              </span>
            </span>
            <button
              type="button"
              className={pinMode ? "btn-primary" : "btn-secondary"}
              style={{ width: "auto", padding: "5px 12px", fontSize: "0.8rem", margin: 0 }}
              onClick={() => setPinMode((prev) => !prev)}
            >
              {pinMode ? "Cancel Map Verify" : "Verify Spot on Map"}
            </button>
          </h2>
          <MapView
            college={college}
            grounds={data?.grounds ?? grounds}
            pinMode={pinMode}
            onAdd={addGround}
            onMoveGround={moveGround}
          />
          {best && (
            <div className="map-float-card">
              <div className="map-float-tag">Best Window</div>
              <div className="map-float-aqi">
                {best.predicted_aqi}
                <span>AQI</span>
              </div>
              <div className="map-float-name">{best.ground_name}</div>
            </div>
          )}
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

      {data && data.forecast_status && data.forecast_status !== "complete" && (
        <section
          className="card"
          role="alert"
          style={{ borderLeft: "5px solid #d97706", background: "#fffbeb" }}
        >
          <strong>
            {data.forecast_status === "unavailable"
              ? "No forecast data could be loaded."
              : "Some forecast hours are missing."}
          </strong>{" "}
          Grounds without data show “No data” below. They are not rated as safe or unsafe. Try again in a few minutes.
        </section>
      )}

      {data && (
        <section className="card" id = "comparison">
          <h2 className="card-title">Ground Comparison</h2>
          {data.grounds.some((g) => g.trust === "Low") && (
            <div className="warning-callout" role="alert">
              <span>
                <strong>Captain’s Heads-Up:</strong> One or more grounds (
                {data.grounds
                  .filter((g) => g.trust === "Low")
                  .map((g) => g.ground_name)
                  .join(", ")}
                ) are relying on a distant monitoring station (we widen the search until one reports) or an outdated one. Treat
                those AQI numbers as rough estimates—consider choosing a
                High-trust ground or shortening high-intensity drills if smog
                looks heavy.
              </span>
            </div>
          )}
          <div className="bento-ground-grid">
            {data.grounds.map((g) => {
              const top = topSlot(g);
              const aqi = top ? top.predicted_aqi : null;
              const pct = aqi == null ? 0 : Math.min(100, Math.round((aqi / 300) * 100));
              return (
                <div key={g.ground_id} className="bento-ground-card">
                  <div className="bento-ground-top">
                    <div>
                      <div className="bento-ground-title">{g.ground_name}</div>
                      <div className="bento-ground-sub">
                        {g.college_distance_km} km away · Station {stationDistanceText(g)}
                      </div>
                    </div>
                    <Badge trust={g.trust} />
                  </div>
                  <div className="pill-meter-row">
                    <div className="pill-meter-labels">
                      <span>{aqi == null ? "Predicted AQI: No data" : `Predicted AQI: ${aqi}`}</span>
                      <span style={aqi == null ? { color: NO_DATA_COLOR } : undefined}>
                        {aqi == null ? "No data" : aqiCategory(aqi)}
                      </span>
                    </div>
                    <div className="pill-meter-track">
                      {aqi != null && (
                        <div
                          className="pill-meter-fill"
                          style={{ width: `${pct}%`, background: aqiColor(aqi) }}
                        />
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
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
                  const top = topSlot(g);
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
                        <span className="cell-primary">{currentPm25(g).value}</span>
                        {currentPm25(g).note && (
                          <span className="cell-sub">{currentPm25(g).note}</span>
                        )}
                      </td>
                      <td>{g.college_distance_km} km</td>
                      <td>{stationDistanceText(g)}</td>
                      <td>
                        {g.station ? (
                          <>
                            <span className="cell-primary">
                              {age(g.station.reported_at || g.station.last_reported)}
                            </span>
                            <span className="cell-sub">
                              {time(g.station.reported_at || g.station.last_reported)}
                            </span>
                          </>
                        ) : (
                          <>
                            <span className="cell-primary">No station reading</span>
                            <span className="cell-sub">Using model estimate</span>
                          </>
                        )}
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
        <section className="card forecast-section" id = "timeline">
          <h2 className="card-title">Hourly Forecast Timeline</h2>
          {data.grounds.map((g) => {
            const forecast = g.hourly_forecast ?? [];
            const bestHour = topSlot(g)?.hour;
            return (
              <div key={g.ground_id} className="forecast-ground-block">
                <div className="forecast-ground-header">
                  <span className="forecast-ground-name">{g.ground_name}</span>
                  <Badge trust={g.trust} />
                </div>
                {forecast.length === 0 ? (
                  <p className="hint-text">No hourly forecast available.</p>
                ) : (
                  <>
                    <div className="forecast-strip">
                      {forecast.map((h) => {
                        const overLimit = h.predicted_aqi > PRACTICE_MODES[practiceMode].cautionMax;
                        const isBest = h.hour === bestHour && !overLimit;
                        const color = aqiColor(h.predicted_aqi);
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
                            {(h.rain_pct != null || h.humidity_pct != null) && (
                              <div className="hour-weather-sub">
                                {h.rain_pct != null && (
                                  <span className={h.rain_pct >= 30 ? "rain-warn" : ""}>
                                    💧 {h.rain_pct}%
                                  </span>
                                )}
                                {h.humidity_pct != null && <span>RH {h.humidity_pct}%</span>}
                              </div>
                            )}
                            {overLimit && (
                              <span className="limit-tag">Above {PRACTICE_MODES[practiceMode].label} limit</span>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </>
                )}
              </div>
            );
          })}
        </section>
      )}
      {data && (
        <section className="charts-bento-grid" id = "charts">
          {/* Card 1: Full-width or 1/2-width Ground Comparison Bar Chart */}
          <div className="card chart-card chart-card-full">
            <h2 className="card-title">Ground Comparison Chart</h2>
            <GroundComparisonBars
              grounds={data.grounds}
              limitAqi={PRACTICE_MODES[practiceMode].cautionMax}
              modeLabel={PRACTICE_MODES[practiceMode].label}
            />
          </div>

          {/* Cards 2+: Two grounds per row (Line Chart + Wind Bars together) */}
          {data.grounds.map((g) => {
            const forecast = g.hourly_forecast ?? [];
            return (
              <div key={g.ground_id} className="card chart-card">
                <div className="forecast-ground-header">
                  <span className="forecast-ground-name">{g.ground_name}</span>
                  <Badge trust={g.trust} />
                </div>
                {forecast.length === 0 ? (
                  <p className="hint-text">No forecast data available.</p>
                ) : (
                  <>
                    <ForecastLineChart forecast={forecast} />
                    <WindMiniBars forecast={forecast} />
                  </>
                )}
              </div>
            );
          })}
        </section>
      )}
    </main>
  );
}