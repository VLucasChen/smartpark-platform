// SmartPark web client. Plain JavaScript, no build step: every number shown comes from the API.
"use strict";

const $ = (id) => document.getElementById(id);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) if (c !== null && c !== undefined) node.append(c);
  return node;
}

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
const fmtTime = (iso) => {
  if (!iso) return null;
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
};

// ---- Find a car park ---------------------------------------------------------------
async function find() {
  const n = $("n").value;
  const btn = $("find-btn");
  const list = $("find-results");
  btn.disabled = true;
  $("find-meta").textContent = `Sampling ${2 * n} car parks and running the detector…`;
  const res = await api(`/api/find-carparks?uuid=${encodeURIComponent(USER_ID)}&n=${encodeURIComponent(n)}`);
  btn.disabled = false;
  list.replaceChildren();
  if (!res.ok) {
    $("find-meta").replaceChildren(errorBox(res));
    return [];
  }
  const b = res.body;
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
  history.replaceState(null, "", `?n=${encodeURIComponent(n)}`);   // the query is shareable
  b.results.forEach((r, i) => {
    const total = r.available_spaces + r.occupied_spaces;
    const share = total ? r.available_spaces / total : 0;
    list.append(el("li", { class: "result" },
      el("div", { class: "result-top" },
        el("h3", {}, r.name),
        el("span", { class: "rank" }, `#${i + 1}`)),
      el("div", { class: "free-count" }, String(r.available_spaces), " ",
        el("small", {}, `free of ${total}`)),
      el("div", { class: "bar", role: "img", "aria-label": `${pct(share)} free` },
        el("span", { style: `width:${(share * 100).toFixed(1)}%` })),
      el("div", { class: "result-foot" },
        el("span", {}, `${r.carpark_id} · confidence ${r.confidence_score.toFixed(2)}`),
        el("button", { class: "small", type: "button", onclick: () => view(r.carpark_id) }, "View"))));
  });
  loadCarparks();
  return b.results;
}

$("find-form").addEventListener("submit", (e) => { e.preventDefault(); find(); });

// ---- Car parks and the camera viewer ---------------------------------------------------
let activeId = null;

async function loadCarparks() {
  const res = await api("/api/ops/carparks");
  if (!res.ok) { $("cp-summary").replaceChildren(errorBox(res)); return; }
  const b = res.body;
  $("cp-summary").textContent =
    `${b.count} car parks · ${b.scanned} scanned so far · ${b.total_available_spaces} free spaces among those scanned`;
  $("cp-body").replaceChildren(...b.carparks.map((c) => {
    const seen = c.available_spaces !== null;
    return el("tr", { class: c.carpark_id === activeId ? "active" : "" },
      el("td", {}, c.name, el("br"), el("span", { class: "id" }, c.carpark_id)),
      el("td", { class: "num" }, seen ? String(c.available_spaces) : el("span", { class: "dash" }, "–")),
      el("td", { class: "num" }, seen ? String(c.occupied_spaces) : el("span", { class: "dash" }, "–")),
      el("td", {}, fmtTime(c.last_updated) || el("span", { class: "dash" }, "not yet")),
      el("td", {}, el("button", { class: "small", type: "button", onclick: () => view(c.carpark_id) }, "View")));
  }));
}

async function view(id, { scroll = true } = {}) {
  activeId = id;
  const frame = $("viewer-frame");
  const caption = $("viewer-caption");
  frame.replaceChildren(el("p", { class: "placeholder" }, `Running the detector on ${id}…`));
  caption.textContent = "";
  if (scroll) $("carparks").scrollIntoView({ block: "start" });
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

// ---- Operations -----------------------------------------------------------------------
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

loadCarparks();
refreshOps();
schedule();

// A shared link such as /?n=3 repeats the query; &view=top also opens the first result.
(async () => {
  const q = new URLSearchParams(location.search);
  const n = q.get("n");
  if (!n || ![...$("n").options].some((o) => o.value === n)) return;
  $("n").value = n;
  const results = await find();
  if (q.get("view") === "top" && results.length) view(results[0].carpark_id, { scroll: false });
})();
