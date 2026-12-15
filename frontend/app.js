/* UG-21 Land Cover Explorer - frontend logic.
 *
 * 1. Loads the options (classifiers, years, legend) from the backend.
 * 2. Lets the user draw an area on a Leaflet map.
 * 3. Sends it to the backend (/classify or /change) and shows the returned
 *    Earth Engine map tiles, accuracy and change statistics.
 *
 * Security: every value that comes from the backend is inserted with textContent
 * (never innerHTML), so it can't inject HTML or scripts into the page.
 */
"use strict";

const API_URL = ((window.UG21_CONFIG && window.UG21_CONFIG.API_URL) || "").replace(/\/+$/, "");
const REQUEST_TIMEOUT_MS = 11 * 60 * 1000;   // backend allows 10 minutes

// Small example area (the same one used to test the backend, so it is often cached)
const EXAMPLE_AREA = {
  type: "Polygon",
  coordinates: [[[-7.65, 33.55], [-7.55, 33.55], [-7.55, 33.62], [-7.65, 33.62], [-7.65, 33.55]]],
};

const state = {
  options: null,
  area: null,          // GeoJSON geometry of the drawn shape
  areaKm2: 0,
  mode: "classify",    // "classify" or "change"
  running: false,
  resultLayers: [],
};

// ------------------------------------------------------------------------------------
// Small helpers
// ------------------------------------------------------------------------------------
const $ = (id) => document.getElementById(id);

/** Create an element. Text children are added as text, so they are never parsed as HTML. */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "style") Object.assign(node.style, value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const pct = (x) => (x === null || x === undefined ? "–" : `${(x * 100).toFixed(1)}%`);
const num = (x, digits = 2) => (x === null || x === undefined ? "–" : Number(x).toFixed(digits));
const km2 = (x) => `${Number(x).toLocaleString(undefined, { maximumFractionDigits: 2 })} km²`;

/** Turn a FastAPI error body into a readable message. */
function errorMessage(body, status) {
  const detail = body && body.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => d.msg).join("; ");   // 422 validation errors
  return `Request failed (HTTP ${status}).`;
}

async function api(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_URL}${path}`, { ...options, signal: controller.signal });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(errorMessage(body, response.status));
      error.status = response.status;
      throw error;
    }
    return body;
  } catch (err) {
    if (err.name === "AbortError") throw new Error("The request took too long. Try a smaller area.");
    if (err instanceof TypeError) throw new Error("Can't reach the backend. Check your connection and try again.");
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

// ------------------------------------------------------------------------------------
// Map
// ------------------------------------------------------------------------------------
const map = L.map("map", { zoomControl: true }).setView([33.58, -7.6], 11);

const satellite = L.tileLayer(
  "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
  { maxZoom: 19, attribution: "Imagery © Esri" });
const streets = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
  { maxZoom: 19, attribution: "© OpenStreetMap contributors" });
satellite.addTo(map);

const layerControl = L.control.layers({ "Satellite": satellite, "Street map": streets }, {},
  { collapsed: false, position: "topright" }).addTo(map);

const drawnItems = new L.FeatureGroup().addTo(map);
const shapeStyle = { color: "#ffd400", weight: 2, fillOpacity: 0.05 };
map.addControl(new L.Control.Draw({
  position: "topleft",
  draw: {
    // showArea is off: Leaflet.draw 1.0.4 has a bug in its area tooltip. We show the area in the panel instead.
    polygon: { allowIntersection: false, showArea: false, shapeOptions: shapeStyle },
    rectangle: { showArea: false, shapeOptions: shapeStyle },
    polyline: false, circle: false, marker: false, circlemarker: false,
  },
  edit: { featureGroup: drawnItems },
}));

function setArea(layer) {
  drawnItems.clearLayers();
  if (!layer) {
    state.area = null;
    state.areaKm2 = 0;
  } else {
    drawnItems.addLayer(layer);
    state.area = layer.toGeoJSON().geometry;
    state.areaKm2 = L.GeometryUtil.geodesicArea(layer.getLatLngs()[0]) / 1e6;
  }
  clearResults();       // old results belong to the old area, so remove them
  showStatus("");
  updateAreaInfo();
  updateRunButton();
}

function updateAreaInfo() {
  const info = $("area-info");
  info.classList.remove("warn");
  if (!state.area) {
    info.textContent = "No area selected yet.";
    return;
  }
  const limit = state.options ? state.options.max_area_km2 : Infinity;
  if (state.areaKm2 > limit) {
    info.classList.add("warn");
    info.textContent = `Area: ${km2(state.areaKm2)}. That's over the ${km2(limit)} limit, so draw a smaller area.`;
  } else {
    info.textContent = `Area: ${km2(state.areaKm2)} (any sea is removed automatically).`;
  }
}

map.on(L.Draw.Event.CREATED, (e) => setArea(e.layer));
map.on(L.Draw.Event.EDITED, (e) => e.layers.eachLayer((layer) => setArea(layer)));
map.on(L.Draw.Event.DELETED, () => setArea(null));

$("example-btn").addEventListener("click", () => {
  const layer = L.geoJSON(EXAMPLE_AREA, { style: shapeStyle }).getLayers()[0];
  setArea(layer);
  map.fitBounds(layer.getBounds(), { padding: [40, 40] });
});
$("clear-btn").addEventListener("click", () => setArea(null));

// ------------------------------------------------------------------------------------
// Options and form
// ------------------------------------------------------------------------------------
function fillSelect(select, values, selected) {
  select.replaceChildren(...values.map((v) => el("option", { value: v }, v)));
  if (selected !== undefined) select.value = String(selected);
}

async function loadOptions() {
  const status = $("api-status");
  try {
    const options = await api("/options");
    state.options = options;
    const years = [];
    for (let y = options.max_year; y >= options.min_year; y--) years.push(y);
    fillSelect($("year"), years, Math.min(2021, options.max_year));
    fillSelect($("year-a"), years, options.min_year);
    fillSelect($("year-b"), years, Math.min(2023, options.max_year));
    fillSelect($("classifier"), options.classifiers, options.default_classifier);
    renderLegend(options.legend, false);
    status.textContent = "Backend online";
    status.className = "status-pill ok";
  } catch (err) {
    status.textContent = "Backend offline";
    status.className = "status-pill down";
    showStatus(err.message, true);
  }
  updateAreaInfo();
  updateRunButton();
}

function setMode(mode) {
  state.mode = mode;
  $("tab-classify").setAttribute("aria-selected", String(mode === "classify"));
  $("tab-change").setAttribute("aria-selected", String(mode === "change"));
  $("classify-fields").hidden = mode !== "classify";
  $("change-fields").hidden = mode !== "change";
}
$("tab-classify").addEventListener("click", () => setMode("classify"));
$("tab-change").addEventListener("click", () => setMode("change"));

function updateRunButton() {
  const tooBig = state.options && state.areaKm2 > state.options.max_area_km2;
  $("run-btn").disabled = state.running || !state.options || !state.area || tooBig;
}

function showStatus(message, isError = false) {
  const status = $("run-status");
  status.textContent = message;
  status.classList.toggle("error", isError);
}

// ------------------------------------------------------------------------------------
// Running an analysis
// ------------------------------------------------------------------------------------
async function run() {
  const classifier = $("classifier").value;
  let path, body;
  if (state.mode === "classify") {
    path = "/classify";
    body = { area: state.area, year: Number($("year").value), classifier };
  } else {
    const yearA = Number($("year-a").value);
    const yearB = Number($("year-b").value);
    if (yearA === yearB) {
      showStatus("Choose two different years.", true);
      return;
    }
    path = "/change";
    body = { area: state.area, year_a: Math.min(yearA, yearB), year_b: Math.max(yearA, yearB), classifier };
  }

  clearResults();        // never leave an old result on screen while a new one runs or fails
  state.running = true;
  updateRunButton();
  const started = Date.now();
  const tick = () => showStatus(`Running on Google Earth Engine… ${Math.round((Date.now() - started) / 1000)} s. ` +
    "Small areas take seconds; large ones can take a few minutes.");
  tick();
  const timer = setInterval(tick, 1000);

  try {
    const result = await api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const seconds = ((Date.now() - started) / 1000).toFixed(1);
    showStatus(result.cached ? `Done in ${seconds} s (from cache).` : `Done in ${seconds} s.`);
    if (state.mode === "classify") showClassifyResult(result);
    else showChangeResult(result);
  } catch (err) {
    let message = err.message;
    if (err.status === 502 && classifier !== state.options.default_classifier) {
      message += ` ${classifier} can fail when the area has very few examples of some land cover ` +
        `classes. Try ${state.options.default_classifier}.`;
    }
    showStatus(message, true);
  } finally {
    clearInterval(timer);
    state.running = false;
    updateRunButton();
    loadHistory();
  }
}
$("run-btn").addEventListener("click", run);

// ------------------------------------------------------------------------------------
// Results
// ------------------------------------------------------------------------------------
let opacity = 0.75;

function clearResults() {
  for (const layer of state.resultLayers) {
    map.removeLayer(layer);
    layerControl.removeLayer(layer);
  }
  state.resultLayers = [];
  $("results").hidden = true;
  $("results").replaceChildren();
  if (state.options) renderLegend(state.options.legend, false);
}

function addResultLayer(url, name, visible) {
  const layer = L.tileLayer(url, { opacity, maxZoom: 19, attribution: "Google Earth Engine" });
  if (visible) layer.addTo(map);
  layerControl.addOverlay(layer, name);
  state.resultLayers.push(layer);
}

function stat(value, label) {
  return el("div", { class: "stat" }, el("div", { class: "value" }, value), el("div", { class: "label" }, label));
}

function opacitySlider() {
  const input = el("input", { type: "range", min: "0", max: "100", value: String(Math.round(opacity * 100)) });
  input.addEventListener("input", () => {
    opacity = Number(input.value) / 100;
    state.resultLayers.forEach((layer) => layer.setOpacity(opacity));
  });
  return el("label", { class: "opacity" }, "Map layer opacity", input);
}

function header(title, result) {
  return el("h2", {}, title, " ",
    el("span", { class: result.cached ? "badge cached" : "badge" }, result.cached ? "from cache" : "new run"));
}

function accuracySection(acc) {
  const names = Object.keys(acc.producers_accuracy);
  const short = { "Built-up": "Built", "Cropped": "Crop" };   // keep the matrix narrow enough for the panel

  // Confusion matrix: rows = actual class, columns = predicted class
  const matrix = el("table", { class: "matrix" },
    el("thead", {}, el("tr", {}, el("th", {}, "Actual ↓ / Predicted →"), names.map((n) => el("th", {}, short[n] || n)))),
    el("tbody", {}, acc.confusion_matrix.map((row, i) =>
      el("tr", {}, el("th", {}, names[i]), row.map((v, j) => el("td", i === j ? { class: "diag" } : {}, v))))));

  const perClass = el("table", {},
    el("thead", {}, el("tr", {}, el("th", {}, "Class"), el("th", {}, "Producer's"), el("th", {}, "User's"), el("th", {}, "Points"))),
    el("tbody", {}, names.map((n) => el("tr", {}, el("td", {}, n),
      el("td", {}, pct(acc.producers_accuracy[n])), el("td", {}, pct(acc.users_accuracy[n])),
      el("td", {}, acc.points_per_class[n] ?? 0)))));

  return [
    el("h3", {}, "Accuracy"),
    el("div", { class: "stats" },
      stat(pct(acc.overall_accuracy), "Overall accuracy"),
      stat(num(acc.kappa, 3), "Kappa"),
      stat(acc.train_points, "Training points"),
      stat(acc.test_points, "Test points")),
    el("p", { class: "note" },
      `Measured on ${acc.accuracy_year} test points held back from training (80/20 split). ` +
      "A dash means the area has none of that class."),
    el("h3", {}, "Confusion matrix"),
    matrix,
    el("h3", {}, "Per-class accuracy"),
    perClass,
  ];
}

function showClassifyResult(result) {
  clearResults();
  addResultLayer(result.tile_url, `Land cover ${result.year}`, true);
  renderLegend(result.legend, false);

  const box = $("results");
  box.replaceChildren(
    header(`Land cover ${result.year}`, result),
    el("div", { class: "stats" },
      stat(km2(result.area_km2), "Land area analysed"),
      stat(result.scenes_used, "Landsat scenes used"),
      stat(result.classifier, "Classifier"),
      stat(result.request_id, "Request ID")),
    opacitySlider(),
    ...accuracySection(result.accuracy));
  box.hidden = false;
}

function showChangeResult(result) {
  clearResults();
  addResultLayer(result.tile_url_a, `Land cover ${result.year_a}`, false);
  addResultLayer(result.tile_url_b, `Land cover ${result.year_b}`, true);
  addResultLayer(result.tile_url_change, "Changed pixels", true);
  renderLegend(result.legend, true);

  const a = String(result.year_a);
  const b = String(result.year_b);
  const share = result.area_km2 ? result.changed_km2 / result.area_km2 : null;

  const transitions = el("table", {},
    el("thead", {}, el("tr", {}, el("th", {}, "From → to"), el("th", {}, "Area"))),
    el("tbody", {}, result.transitions.slice(0, 10).map((t) =>
      el("tr", {}, el("td", {}, `${t.from} → ${t.to}`), el("td", {}, km2(t.km2))))));

  const classAreas = el("table", {},
    el("thead", {}, el("tr", {}, el("th", {}, "Class"), el("th", {}, a), el("th", {}, b), el("th", {}, "Change"))),
    el("tbody", {}, Object.keys(result.class_area_km2[a]).map((name) => {
      const before = result.class_area_km2[a][name];
      const after = result.class_area_km2[b][name];
      const diff = after - before;
      return el("tr", {}, el("td", {}, name), el("td", {}, num(before)), el("td", {}, num(after)),
        el("td", {}, `${diff > 0 ? "+" : ""}${num(diff)}`));
    })));

  const box = $("results");
  box.replaceChildren(
    header(`Change ${a} → ${b}`, result),
    el("div", { class: "stats" },
      stat(km2(result.changed_km2), "Area that changed"),
      stat(pct(share), "Share of the area"),
      stat(km2(result.area_km2), "Land area analysed"),
      stat(`${result.scenes_used[a]} / ${result.scenes_used[b]}`, `Scenes (${a} / ${b})`)),
    opacitySlider(),
    el("h3", {}, "Biggest changes"),
    transitions,
    el("p", { class: "note" },
      "Some change can come from classification errors or different conditions between years " +
      "(for example drought), not only real land cover change."),
    el("h3", {}, "Area per class (km²)"),
    classAreas,
    ...accuracySection(result.accuracy));
  box.hidden = false;
}

function renderLegend(legend, withChange) {
  if (!legend || !legend.length) return;
  const items = legend.map((c) =>
    el("div", { class: "legend-item" }, el("span", { class: "swatch", style: { background: c.colour } }), c.name));
  if (withChange) {
    items.push(el("div", { class: "legend-item" }, el("span", { class: "swatch", style: { background: "#ff00ff" } }), "Changed"));
  }
  const box = $("legend");
  box.replaceChildren(el("strong", {}, "Land cover"), ...items);
  box.hidden = false;
}

// ------------------------------------------------------------------------------------
// Request history
// ------------------------------------------------------------------------------------
async function loadHistory() {
  const list = $("history-list");
  try {
    const { requests } = await api("/history?limit=8");
    if (!requests.length) {
      list.replaceChildren(el("p", { class: "hint" }, "No requests yet."));
      return;
    }
    list.replaceChildren(el("ul", {}, requests.map((r) => {
      const when = new Date(r.timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      const what = r.endpoint === "change" ? `Change ${r.year_a}→${r.year_b}` : `Land cover ${r.year}`;
      const outcome = r.status === 200 ? `${r.cached ? "cache" : `${r.duration_s} s`}` : `error ${r.status}`;
      return el("li", {},
        el("span", {}, `${when} · ${what}`),
        el("span", { class: r.status === 200 ? "meta" : "fail" }, outcome));
    })));
  } catch {
    list.replaceChildren(el("p", { class: "hint" }, "History unavailable."));
  }
}

// ------------------------------------------------------------------------------------
// Start
// ------------------------------------------------------------------------------------
if (!API_URL) {
  showStatus("No backend address set in config.js.", true);
} else {
  loadOptions();
  loadHistory();
}
