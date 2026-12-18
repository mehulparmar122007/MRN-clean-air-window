import { useState } from "react";
import mockData from "./mockData.json";
import MapView from "./MapView.jsx";

const API_URL = import.meta.env.VITE_PLANNER_URL;

const time = (iso) =>
  iso ? new Date(iso).toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short",
    hour: "numeric", minute: "2-digit",
  }) : "—";

function age(iso) {
  if (!iso) return "No reading";
  const m = Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000));
  return m < 60 ? `${m} min ago` : `${Math.floor(m / 60)} h ${m % 60} min ago`;
}

const Badge = ({ trust }) => (
  <span className={`badge ${trust}`}>{trust === "Low" ? "Low / Rough estimate" : trust}</span>
);

export default function App() {
  const [college, setCollege] = useState({
    name: "Saurashtra University, Rajkot", lat: 22.2904, lon: 70.7429,
  });
  const [grounds, setGrounds] = useState(
    mockData.grounds.map(({ ground_id, ground_name, lat, lon }) => ({ ground_id, ground_name, lat, lon }))
  );
  const [newName, setNewName] = useState("");
  const [hours, setHours] = useState({ start: 14, end: 18 });
  const [maxKm, setMaxKm] = useState(10);
  const [data, setData] = useState(null);
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);

  function addGround(lat, lon) {
    if (!newName.trim()) return setMessage("Type the ground name first, then click the map.");
    if (grounds.length >= 5) return setMessage("You can compare up to 5 grounds.");
    setGrounds([...grounds, { ground_id: `ground-${Date.now()}`, ground_name: newName.trim(), lat, lon }]);
    setNewName("");
    setMessage("");
    setData(null);
  }

  async function findWindow() {
    if (!grounds.length) return setMessage("Add at least one ground.");
    if (hours.start >= hours.end) return setMessage("End hour must be after start hour.");
    setMessage("");
    setData(null);
    if (!API_URL) {
      setData(mockData);
      return setMessage("SAMPLE data: not real readings, and your inputs are not used yet.");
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

  return (
    <main>
      <h1>Clear Air Window</h1>
      <p>Pick the best time and ground for cricket practice.</p>

      <section className="card">
        <label>College
          <input value={college.name} onChange={(e) => setCollege({ ...college, name: e.target.value })} />
        </label>
        {["lat", "lon"].map((k) => (
          <label key={k}>College {k}
            <input type="number" step="0.0001" value={college[k]}
              onChange={(e) => setCollege({ ...college, [k]: Number(e.target.value) })} />
          </label>
        ))}
        <label>From hour (0–23)
          <input type="number" min="0" max="23" value={hours.start}
            onChange={(e) => setHours({ ...hours, start: Number(e.target.value) })} />
        </label>
        <label>To hour (0–23)
          <input type="number" min="0" max="23" value={hours.end}
            onChange={(e) => setHours({ ...hours, end: Number(e.target.value) })} />
        </label>
        <label>Max travel (km)
          <input type="number" min="1" value={maxKm} onChange={(e) => setMaxKm(Number(e.target.value))} />
        </label>
        <label>New ground name (then click the map)
          <input value={newName} onChange={(e) => setNewName(e.target.value)} />
        </label>
      </section>

      <ul>
        {grounds.map((g) => (
          <li key={g.ground_id}>
            {g.ground_name}{" "}
            <button onClick={() => { setGrounds(grounds.filter((x) => x.ground_id !== g.ground_id)); setData(null); }}>
              Remove
            </button>
          </li>
        ))}
      </ul>

      <button onClick={findWindow} disabled={loading}>
        {loading ? "Checking…" : "Find best window"}
      </button>
      <p role="status">{message}</p>

      {best && (
        <section className="card best">
          <h2>Best Practice Window</h2>
          <p><strong>{best.ground_name}</strong>, {time(best.recommended_hour)}</p>
          <p>Predicted AQI {best.predicted_aqi} ({best.aqi_category}) <Badge trust={best.trust} /></p>
          <p>{best.note}</p>
        </section>
      )}

      <MapView college={college} grounds={data?.grounds ?? grounds} onAdd={addGround} />

      {data && (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Ground</th><th>Predicted AQI</th><th>Current PM2.5</th><th>From college</th>
                <th>Station distance</th><th>Last reported</th><th>Trust</th>
              </tr>
            </thead>
            <tbody>
              {data.grounds.map((g) => {
                const top = [...(g.hourly_forecast ?? [])].sort((a, b) => b.score - a.score)[0];
                return (
                  <tr key={g.ground_id}>
                    <td>{g.ground_name}</td>
                    <td>{top ? `${top.predicted_aqi} at ${time(top.hour)}` : "—"}</td>
                    <td>{g.station?.pm25 ?? "—"}</td>
                    <td>{g.college_distance_km} km</td>
                    <td>{g.station ? `${g.station.distance_km} km` : "—"}</td>
                    <td>{age(g.station?.last_reported)}<br /><small>{time(g.station?.last_reported)}</small></td>
                    <td><Badge trust={g.trust} /><br /><small>{g.trust_reason}</small></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}