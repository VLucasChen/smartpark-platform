// SmartPark web client. Plain JavaScript, no build step: every number shown comes from the API.
"use strict";

const $ = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";

function build(node, attrs, children) {
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.setAttribute("class", v);
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) if (c !== null && c !== undefined) node.append(c);
  return node;
}
const el = (tag, attrs = {}, ...children) => build(document.createElement(tag), attrs, children);
const svg = (tag, attrs = {}, ...children) => build(document.createElementNS(SVG_NS, tag), attrs, children);

// One anonymous id per browser tab, so the operations panel can count distinct users.
const USER_ID = (() => {
  const make = () => (crypto.randomUUID ? crypto.randomUUID() : "web-" + Math.random().toString(36).slice(2));
  try {
    let id = sessionStorage.getItem("smartpark-uuid");
    if (!id) { id = make(); sessionStorage.setItem("smartpark-uuid", id); }
    return id;
  } catch { return make(); }
})();

async function api(path) {
  const t0 = performance.now();
  let res;
  try {
    res = await fetch(path, { headers: { Accept: "application/json" } });
  } catch (err) {
    return { ok: false, status: 0, body: { msg: "network error: " + err.message }, ms: 0 };
  }
  let body = null;
  try { body = await res.json(); } catch { body = { msg: res.statusText }; }
  return {
    ok: res.ok, status: res.status, body, ms: performance.now() - t0,
    retryAfter: res.headers.get("Retry-After"),
    requestId: res.headers.get("x-request-id") || body?.request_id,
  };
}

// Each failure mode has its own status code; say which one happened.
const STATUS_TEXT = {
  0: "Could not reach the service",
  404: "Unknown car park",
  422: "Invalid parameters",
  499: "Request cancelled",
  502: "A camera failed",
  503: "Service busy (load shedding)",
  504: "Request passed its 60 s deadline",
};

function errorBox(res) {
  const title = STATUS_TEXT[res.status] || `Error ${res.status}`;
  const parts = [el("strong", {}, `${res.status || ""} ${title}. `.trim() + " "), res.body?.msg || ""];
  if (res.retryAfter) parts.push(` Retry after ${res.retryAfter} s.`);
  if (res.requestId) parts.push(" ", el("code", {}, `request ${res.requestId}`));
  return el("div", { class: "error", role: "alert" }, ...parts);
}

const pct = (x) => `${Math.round(x * 100)}%`;

// How full a car park is. The thresholds are a presentation choice, not something the detector reports.
function level(free, total) {
  const share = total ? free / total : 0;
  if (share > 0.5) return { key: "plenty", label: "plenty" };
  if (share > 0.15) return { key: "filling", label: "filling" };
  return { key: "full", label: "nearly full" };
}

// ---- State -------------------------------------------------------------------------------
const state = {
  carparks: [],      // every car park, from /api/ops/carparks
  results: [],       // the last answer from /api/find-carparks
  sort: "free",
  minFree: 0,
  selected: null,
};

const known = (c) => c.available_spaces !== null && c.available_spaces !== undefined;
const totalOf = (c) => c.available_spaces + c.occupied_spaces;
const passes = (c) => known(c) && c.available_spaces >= state.minFree;

function syncUrl(extra = {}) {
  const q = new URLSearchParams(location.search);
  q.set("n", $("n").value);
  state.minFree ? q.set("min", state.minFree) : q.delete("min");
  state.sort !== "free" ? q.set("sort", state.sort) : q.delete("sort");
  for (const [k, v] of Object.entries(extra)) v === null ? q.delete(k) : q.set(k, v);
  history.replaceState(null, "", `?${q}`);   // the view is shareable
}

// ---- Schematic map -----------------------------------------------------------------------
// The platform has no coordinates for its car parks, so the map is a schematic: one block per car
// park, laid out in order. It says nothing about where a car park is.
function renderMap() {
  const map = $("map");
  const list = state.carparks;
  map.replaceChildren(svg("title", {}, "Schematic map of the car parks"));
  if (!list.length) return;

  const cols = Math.min(12, Math.max(3, Math.ceil(Math.sqrt(list.length * 1.6))));
  const rows = Math.ceil(list.length / cols);
  const cw = 64, ch = 58, pad = 10;
  map.setAttribute("viewBox", `0 0 ${cols * cw + pad * 2} ${rows * ch + pad * 2}`);
  const ranked = new Set(state.results.map((r) => r.carpark_id));

  list.forEach((c, i) => {
    const x = pad + (i % cols) * cw, y = pad + Math.floor(i / cols) * ch;
    const cx = x + cw / 2, cy = y + ch / 2;
    map.append(svg("rect", { class: "block", x: x + 4, y: y + 4, width: cw - 8, height: ch - 8, rx: 7 }));

    const isKnown = known(c);
    const lv = isKnown ? level(c.available_spaces, totalOf(c)) : { key: "unknown", label: "not scanned yet" };
    const cls = ["pin", lv.key];
    if (ranked.has(c.carpark_id)) cls.push("ranked");
    if (c.carpark_id === state.selected) cls.push("selected");
    if (state.minFree > 0 && !passes(c)) cls.push("dim");

    const label = isKnown
      ? `${c.name}, ${c.available_spaces} free of ${totalOf(c)}, ${lv.label}`
      : `${c.name}, not scanned yet`;
    map.append(svg("g", {
      class: cls.join(" "), tabindex: "0", role: "button", "aria-label": `${label}. Show its camera frame.`,
      onclick: () => choose(c.carpark_id),
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(c.carpark_id); } },
    },
      svg("title", {}, label),
      svg("circle", { class: "ring", cx, cy, r: 19 }),
      svg("circle", { class: "disc", cx, cy, r: 15 }),
      svg("text", { x: cx, y: cy + 4 }, isKnown ? String(c.available_spaces) : "–")));
  });
}

// ---- Ranked list -------------------------------------------------------------------------
function sorted(list) {
  const out = [...list];
  if (state.sort === "free") out.sort((a, b) => b.available_spaces - a.available_spaces);
  if (state.sort === "share") out.sort((a, b) => b.available_spaces / totalOf(b) - a.available_spaces / totalOf(a));
  if (state.sort === "name") out.sort((a, b) => a.name.localeCompare(b.name));
  return out;
}

function renderList() {
  const ul = $("find-results");
  ul.replaceChildren();
  const all = state.results;
  if (!all.length) {
    $("list-meta").textContent = "";
    ul.append(el("li", { class: "empty" }, el("strong", {}, "No results yet"), "Press Find spaces to rank car parks."));
    return;
  }
  const shown = sorted(all.filter((r) => r.available_spaces >= state.minFree));
  const hidden = all.length - shown.length;
  $("list-meta").textContent = `Showing ${shown.length} of ${all.length}` +
    (hidden ? ` · ${hidden} hidden by the filter` : "");
  if (!shown.length) {
    ul.append(el("li", { class: "empty" },
      el("strong", {}, `No car park here has ${state.minFree} or more free`),
      "Lower the filter, or ask for more car parks."));
    return;
  }
  shown.forEach((r, i) => {
    const total = r.available_spaces + r.occupied_spaces;
    const lv = level(r.available_spaces, total);
    const share = total ? r.available_spaces / total : 0;
    ul.append(el("li", {
      class: `result ${lv.key}${r.carpark_id === state.selected ? " selected" : ""}`,
      tabindex: "0", role: "button", "aria-label": `${r.name}, ${r.available_spaces} free of ${total}. Show its camera frame.`,
      onclick: () => choose(r.carpark_id),
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(r.carpark_id); } },
    },
      el("div", { class: "result-top" }, el("h3", {}, r.name), el("span", { class: "rank" }, `#${i + 1}`)),
      el("div", { class: "free-row" },
        el("div", { class: "free-count" }, String(r.available_spaces), " ", el("small", {}, `free of ${total} · ${pct(share)}`)),
        el("span", { class: "tag" }, lv.label)),
      el("div", { class: "bar", role: "img", "aria-label": `${pct(share)} free` },
        el("span", { style: `width:${(share * 100).toFixed(1)}%` })),
      el("div", { class: "result-foot" },
        el("span", {}, `${r.carpark_id} · confidence ${r.confidence_score.toFixed(2)}`),
        el("span", {}, "View frame"))));
  });
}

function refresh() { renderMap(); renderList(); }

// ---- Controls ----------------------------------------------------------------------------
document.querySelectorAll(".sorts .pill").forEach((b) => b.addEventListener("click", () => {
  state.sort = b.dataset.sort;
  document.querySelectorAll(".sorts .pill").forEach((p) => {
    const on = p === b;
    p.classList.toggle("on", on);
    p.setAttribute("aria-checked", String(on));
  });
  syncUrl();
  renderList();
}));

$("minfree").addEventListener("input", (e) => {
  state.minFree = Number(e.target.value);
  $("minfree-out").textContent = String(state.minFree);
  syncUrl();
  refresh();
});

// ---- Find a car park ---------------------------------------------------------------------
async function find() {
  const n = $("n").value;
  const btn = $("find-btn");
  btn.disabled = true;
  $("find-meta").textContent = `Sampling ${2 * n} car parks and running the detector…`;
  const res = await api(`/api/find-carparks?uuid=${encodeURIComponent(USER_ID)}&n=${encodeURIComponent(n)}`);
  btn.disabled = false;
  if (!res.ok) {
    $("find-meta").replaceChildren(errorBox(res));
    return [];
  }
  const b = res.body;
  state.results = b.results;
  const bits = [
    `${b.returned_n} of ${b.requested_n} returned`,
    `${b.queried_carparks} cameras sampled`,
    b.cached ? "answered from the response cache"
      : parseFloat(b.speed_inference) === 0 ? "every count from the detection cache"
        : `inference ${b.speed_inference}`,
    `round trip ${Math.round(res.ms)} ms`,
  ];
  if (b.msg && b.msg !== "success" && b.msg !== "served from cache") bits.push(b.msg);
  $("find-meta").textContent = bits.join(" · ");
  syncUrl();
  await loadCarparks();
  return b.results;
}

$("find-form").addEventListener("submit", (e) => { e.preventDefault(); find(); });

// ---- Car parks and the camera viewer -----------------------------------------------------
async function loadCarparks() {
  const res = await api("/api/ops/carparks");
  if (!res.ok) { $("cp-summary").replaceChildren(errorBox(res)); return; }
  const b = res.body;
  state.carparks = b.carparks;
  $("cp-summary").textContent =
    `${b.count} car parks · ${b.scanned} scanned so far · ${b.total_available_spaces} free spaces among those scanned`;
  refresh();
}

function choose(id) {
  state.selected = id;
  refresh();
  view(id);
}

async function view(id, { scroll = true } = {}) {
  state.selected = id;
  const frame = $("viewer-frame");
  const caption = $("viewer-caption");
  frame.replaceChildren(el("p", { class: "placeholder" }, `Running the detector on ${id}…`));
  caption.textContent = "";
  if (scroll) $("viewer").scrollIntoView({ block: "nearest", behavior: "smooth" });
  const res = await api(`/api/annotate-carpark?carpark_id=${encodeURIComponent(id)}`);
  if (!res.ok) { frame.replaceChildren(errorBox(res)); loadCarparks(); return; }
  const b = res.body;
  frame.replaceChildren(el("img", {
    src: `data:image/jpeg;base64,${b.image_base64}`,
    alt: `${b.name}: ${b.available_spaces} free and ${b.occupied_spaces} occupied bays marked by the detector`,
  }));
  caption.textContent = [
    `${b.name} (${b.carpark_id})`,
    `${b.available_spaces} free, ${b.occupied_spaces} taken`,
    b.cached ? "from cache" : `inference ${b.speed_inference}`,
  ].join(" · ");
  loadCarparks();
}

// ---- Operations --------------------------------------------------------------------------
function tile(label, value, sub) {
  return el("div", { class: "tile" },
    el("div", { class: "label" }, label),
    el("div", { class: "value" }, value),
    sub ? el("div", { class: "sub" }, sub) : null);
}

async function refreshOps() {
  const [users, stats, parks] = await Promise.all([
    api("/api/ops/active-users"), api("/api/ops/stats"), api("/api/ops/carparks"),
  ]);
  if (!stats.ok) { $("tiles").replaceChildren(errorBox(stats)); return; }
  const s = stats.body;
  $("demo-banner").hidden = s.detector?.backend !== "fake";
  const tiles = [];
  if (users.ok) {
    const u = users.body;
    const pods = u.pods_unreachable ? `${u.pods_counted} pods, ${u.pods_unreachable} unreachable` : `${u.pods_counted} pod${u.pods_counted === 1 ? "" : "s"}`;
    tiles.push(tile(`Active users, last ${u.window_seconds} s`, String(u.active_users), pods));
  }
  if (parks.ok) {
    tiles.push(tile("Free spaces", String(parks.body.total_available_spaces),
      `${parks.body.scanned} of ${parks.body.count} car parks scanned`));
  }
  const dc = s.detection_cache;
  tiles.push(tile("Detection cache hits", pct(dc.hit_rate), `${dc.entries} entries, ${dc.ttl_seconds} s TTL`));
  tiles.push(tile("Response cache hits", pct(s.user_cache.hit_rate), `${s.user_cache.ttl_seconds} s TTL per user`));
  tiles.push(tile("Requests shed", String(s.requests_shed), "answered 503 instead of queuing"));
  tiles.push(tile("Images inferred", String(s.detector.total_images ?? 0),
    `${s.detector.backend} detector, ${s.detector.in_flight ?? 0} in flight`));
  $("tiles").replaceChildren(...tiles);
  $("ops-note").textContent = `Pod ${s.pod}, up ${Math.round(s.uptime_seconds)} s. Caches and the request log are per pod; active users are merged across pods.`;
}

let timer = null;
function schedule() {
  clearInterval(timer);
  if (!document.hidden) timer = setInterval(refreshOps, 5000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshOps(); schedule(); });

// ---- Start-up ----------------------------------------------------------------------------
// A shared link such as /?n=5&min=30&sort=share restores the view. The page always answers one
// query on load, so it never opens empty; &view=top also opens the first result.
(async () => {
  const q = new URLSearchParams(location.search);
  const n = q.get("n");
  if (n && [...$("n").options].some((o) => o.value === n)) $("n").value = n;
  const min = Number(q.get("min"));
  if (Number.isFinite(min) && min >= 0 && min <= 100) {
    state.minFree = Math.round(min / 5) * 5;
    $("minfree").value = String(state.minFree);
    $("minfree-out").textContent = String(state.minFree);
  }
  const sort = q.get("sort");
  if (["free", "share", "name"].includes(sort)) document.querySelector(`.sorts .pill[data-sort="${sort}"]`).click();

  refreshOps();
  schedule();
  await loadCarparks();
  renderList();
  const results = await find();
  if (q.get("view") === "top" && results.length) view(sorted(results.filter(passes))[0]?.carpark_id ?? results[0].carpark_id, { scroll: false });
})();
