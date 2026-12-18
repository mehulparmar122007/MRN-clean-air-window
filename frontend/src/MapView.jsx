import { useEffect, useRef } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";

export default function MapView({ college, grounds, onAdd }) {
  const box = useRef(null);
  const map = useRef(null);
  const layer = useRef(null);
  const add = useRef(onAdd);

  useEffect(() => { add.current = onAdd; });

  useEffect(() => {
    map.current = L.map(box.current).setView([college.lat, college.lon], 12);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "© OpenStreetMap contributors",
    }).addTo(map.current);
    layer.current = L.layerGroup().addTo(map.current);
    map.current.on("click", (e) => add.current(e.latlng.lat, e.latlng.lng));
    return () => map.current.remove();
  }, []);

  useEffect(() => {
    layer.current.clearLayers();
    const dot = (lat, lon, text, color) => {
      const label = document.createElement("span");
      label.textContent = text;
      L.circleMarker([lat, lon], { radius: 8, color }).bindTooltip(label).addTo(layer.current);
    };
    dot(college.lat, college.lon, college.name, "#1d4ed8");
    grounds.forEach((g) => {
      dot(g.lat, g.lon, g.ground_name, "#0f766e");
      const s = g.station;
      if (s?.lat != null) dot(s.lat, s.lon, s.station_name, "#b45309");
    });
  }, [college, grounds]);

  return <div id="map" ref={box} />;
}