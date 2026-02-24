/**
 * app.js – Leaflet frontend for the Coffee Plantation Mapper Flask API.
 *
 * Data flow (matching app.py comments):
 *   1. User picks a year and clicks "Load layers".
 *   2. Browser calls GET /api/map-layers?start=YYYY-01-01&end=YYYY-12-31.
 *   3. Flask runs the GEE analysis and returns XYZ tile URL strings.
 *   4. Each URL is wrapped in L.tileLayer() and added to the Leaflet map.
 *   5. Checkboxes show/hide individual layers without re-running the analysis.
 *
 * Area chart:
 *   Calls GET /api/area-stats once on page load to draw a Chart.js line chart
 *   showing suitable vs. existing coffee hectares per year (2018-2023).
 */

// ---------------------------------------------------------------------------
// 1. Map – centred on Ermera, Timor-Leste
// ---------------------------------------------------------------------------
const map = L.map("map", { center: [-8.82, 125.5], zoom: 11 });

L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  attribution: "© OpenStreetMap contributors",
  maxZoom: 19,
}).addTo(map);

// ---------------------------------------------------------------------------
// 2. Layer registry
//    Each slot holds the active Leaflet TileLayer (null until first load).
// ---------------------------------------------------------------------------
const LAYER_KEYS = ["rgb", "suitable", "coffee", "forest", "urban"];
const layerMap   = Object.fromEntries(LAYER_KEYS.map(k => [k, null]));

/**
 * Build a Leaflet TileLayer from a GEE tile URL string.
 * The EE Python client's tile_fetcher.url_format is already in {z}/{x}/{y}
 * form, so it drops straight into L.tileLayer with no modification.
 */
function geeLayer(tileUrl) {
  return L.tileLayer(tileUrl, {
    attribution: "Google Earth Engine",
    opacity: 0.85,
    maxZoom: 20,
  });
}

/** Replace an existing layer with a new one, respecting checkbox state. */
function setLayer(key, tileUrl) {
  if (layerMap[key]) map.removeLayer(layerMap[key]);
  layerMap[key] = geeLayer(tileUrl);
  const chk = document.getElementById(`chk-${key}`);
  if (chk && chk.checked) layerMap[key].addTo(map);
}

// ---------------------------------------------------------------------------
// 3. Checkbox event listeners – toggling without re-fetching from GEE
// ---------------------------------------------------------------------------
LAYER_KEYS.forEach(key => {
  const el = document.getElementById(`chk-${key}`);
  if (!el) return;
  el.addEventListener("change", () => {
    if (!layerMap[key]) return;
    el.checked ? layerMap[key].addTo(map) : map.removeLayer(layerMap[key]);
  });
});

// ---------------------------------------------------------------------------
// 4. Load layers from Flask API
// ---------------------------------------------------------------------------
const statusEl = document.getElementById("layer-status");

/** Build ISO date strings for a full calendar year. */
function yearToRange(year) {
  return { start: `${year}-01-01`, end: `${year}-12-31` };
}

async function loadMapLayers(year) {
  const { start, end } = yearToRange(year);
  statusEl.textContent = `Running GEE analysis for ${year}…`;
  try {
    const res  = await fetch(`/api/map-layers?start=${start}&end=${end}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();

    LAYER_KEYS.forEach(k => { if (data[k]) setLayer(k, data[k]); });
    statusEl.textContent = `Layers loaded for ${year}.`;
  } catch (err) {
    statusEl.textContent = "Error – is the Flask server running?";
    console.error(err);
  }
}

document.getElementById("btn-load").addEventListener("click", () =>
  loadMapLayers(document.getElementById("sel-year").value)
);

// Load default year on startup
loadMapLayers(2022);

// ---------------------------------------------------------------------------
// 5. Area-statistics chart
// ---------------------------------------------------------------------------
async function buildAreaChart() {
  try {
    const res   = await fetch("/api/area-stats");
    const stats = await res.json();

    new Chart(document.getElementById("area-chart").getContext("2d"), {
      type: "line",
      data: {
        labels: stats.map(d => d.year),
        datasets: [
          {
            label: "Suitable",
            data: stats.map(d => d.suitable_ha),
            borderColor: "#49cc47",
            backgroundColor: "rgba(73,204,71,.15)",
            fill: true, tension: 0.4,
          },
          {
            label: "Existing coffee",
            data: stats.map(d => d.coffee_ha),
            borderColor: "#2ff5ff",
            backgroundColor: "rgba(47,245,255,.15)",
            fill: true, tension: 0.4,
          },
        ],
      },
      options: {
        plugins: { legend: { labels: { color: "#e0e0e0", font: { size: 11 } } } },
        scales: {
          x: { ticks: { color: "#9a9a9a" }, grid: { color: "#2d2d50" } },
          y: {
            ticks: { color: "#9a9a9a" },
            grid:  { color: "#2d2d50" },
            title: { display: true, text: "Area (ha)", color: "#7a7acc" },
          },
        },
      },
    });
  } catch (err) {
    console.error("Could not load area stats:", err);
  }
}

buildAreaChart();
