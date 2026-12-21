import { useEffect, useRef } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";

const trustColor = (trust) => {
  if (trust === "High") return "#0f766e";
  if (trust === "Medium") return "#d97706";
  return "#dc2626";
};

export default function MapView({ college, grounds, pinMode, onAdd, onMoveGround }) {
  const box = useRef(null);
  const map = useRef(null);
  const layer = useRef(null);
  const add = useRef(onAdd);
  const move = useRef(onMoveGround);

  useEffect(() => {
    add.current = onAdd;
    move.current = onMoveGround;
  });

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
    if (!map.current) return;
    map.current.setView([college.lat, college.lon], map.current.getZoom(), {
      animate: true,
    });
  }, [college.lat, college.lon]);

  useEffect(() => {
    if (!map.current || !layer.current) return;
    layer.current.clearLayers();

    const dot = (lat, lon, text, color) => {
      const label = document.createElement("span");
      label.textContent = text;
      L.circleMarker([lat, lon], {
        radius: 8,
        color: "#ffffff",
        weight: 2,
        fillColor: color,
        fillOpacity: 0.95,
      })
        .bindTooltip(label, { direction: "top", offset: [0, -8] })
        .addTo(layer.current);
    };

    // College marker
    dot(college.lat, college.lon, college.name, "#1d4ed8");

    grounds.forEach((g) => {
      const s = g.station;
      const lineColor = trustColor(g.trust);

      if (s?.lat != null && s?.lon != null) {
        if (g.trust === "Low") {
          L.circle([s.lat, s.lon], {
            radius: 1500,
            color: "#dc2626",
            weight: 1,
            dashArray: "4 4",
            fillColor: "#dc2626",
            fillOpacity: 0.08,
            interactive: false,
          }).addTo(layer.current);
        }

        L.polyline(
          [
            [g.lat, g.lon],
            [s.lat, s.lon],
          ],
          {
            color: lineColor,
            weight: 2.5,
            dashArray: "6 6",
            opacity: 0.85,
          }
        ).addTo(layer.current);

        if (s.distance_km != null) {
          const midLat = (g.lat + s.lat) / 2;
          const midLon = (g.lon + s.lon) / 2;
          const pillIcon = L.divIcon({
            className: "map-distance-label",
            html: `<span style="border-color:${lineColor}; color:${lineColor};">${s.distance_km} km</span>`,
            iconSize: null,
          });
          L.marker([midLat, midLon], {
            icon: pillIcon,
            interactive: false,
          }).addTo(layer.current);
        }

        dot(s.lat, s.lon, `${s.station_name} (${g.trust} trust)`, "#b45309");
      }

      // Verified ground marker (locked to verified coordinates)
      const groundIcon = L.divIcon({
        className: "",
        html: `<div style="width:18px;height:18px;border-radius:50%;background:#0f766e;border:2.5px solid #fff;box-shadow:0 2px 6px rgba(15,23,42,0.35);"></div>`,
        iconSize: [18, 18],
        iconAnchor: [9, 9],
      });

      // H13: Pass a DOM node with textContent (never raw HTML string) to prevent XSS on hover
      const tip = document.createElement("span");
      tip.textContent = `${g.ground_name || "Unnamed ground"} (${g.verified === false ? "Unverified" : "Verified Ground"})`;

      L.marker([g.lat, g.lon], {
        icon: groundIcon,
        draggable: false,
        alt: g.ground_name || "Cricket ground",
        title: g.ground_name || "Cricket ground",
      })
        .bindTooltip(tip, {
          direction: "top",
          offset: [0, -10],
        })
        .addTo(layer.current);
    });
  }, [college, grounds]);

  useEffect(() => {
    if (!box.current) return;
    box.current.style.cursor = pinMode ? "crosshair" : "";
  }, [pinMode]);

  return <div id="map" ref={box} />;
}