"use strict";
const $ = (id) => document.getElementById(id);
const form = $("form");
const f = form.elements;
const PAGE = 30, TOWNS = 12;
const BADGES = { TOP_X_GUEST_FAVORITE: "Top guest favourite", GUEST_FAVORITE: "Guest favourite", SUPERHOST: "Superhost" };
const PARTS = { rating: ["Rating", 55], volume: ["Number of reviews", 15], host: ["Trusted host", 15], cancellation: ["Free cancellation", 15], complaints: ["Recent complaints", null] };
const SORT_HELP = {
  value: "Half price, half reliability, compared with the other places shown.",
  price: "Lowest total first, among places that meet your rating and review limits.",
  trust: "Highest reliability score first, then price.",
  drive: "Closest first.",
};
let data = null, town = null, shown = PAGE, allTowns = false, timer = null, dots = new Map();

/* Listing text comes from strangers, so it only ever enters the page as text, never as HTML. */
function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null) continue;
    if (k in n && k !== "list") n[k] = v; else n.setAttribute(k, v);
  }
  n.append(...kids.filter((k) => k != null));
  return n;
}
const rupees = (n) => "₹" + Math.round(n).toLocaleString("en-IN");
const drive = (m) => (m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`);
const day = (s) => new Date(s + "T00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
const iso = (d) => new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const median = (xs) => xs.slice().sort((a, b) => a - b)[Math.floor(xs.length / 2)];

/* map */
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const map = L.map("map", { preferCanvas: false }).setView([28.2, 77.6], 7);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 18, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
}).addTo(map);
const layer = L.layerGroup().addTo(map);

/* form */
function syncMode() {
  const flex = f.mode.value === "flexible";
  document.querySelectorAll("[data-flex]").forEach((n) => (n.hidden = !flex));
  $("start-label").textContent = flex ? "Any time from" : "Check in";
  $("end-label").textContent = flex ? "Until" : "Check out";
}
function setDefaults() {
  const friday = new Date();
  friday.setDate(friday.getDate() + 14);
  friday.setDate(friday.getDate() + ((5 - friday.getDay() + 7) % 7));
  const sunday = new Date(friday);
  sunday.setDate(sunday.getDate() + 2);
  f.start.min = f.end.min = iso(new Date());
  f.start.value = iso(friday);
  f.end.value = iso(sunday);
  const saved = new URLSearchParams(location.search);
  if (saved.size) {
    for (const n of form.querySelectorAll("[name]")) {
      if (n.type === "checkbox") n.checked = saved.has(n.name);
      else if (saved.has(n.name)) n.value = saved.get(n.name);
    }
    if (f.start.value < f.start.min) { f.start.value = iso(friday); f.end.value = iso(sunday); }
  }
  syncMode();
}
const saveForm = () => history.replaceState(null, "", "?" + new URLSearchParams(new FormData(form)));
function payload() {
  const num = (k) => Number(f[k].value || 0);
  const flex = f.mode.value === "flexible";
  return {
    origin: f.origin.value.trim(), mode: f.mode.value, place_type: f.place_type.value,
    min_hours: num("min_hours"), max_hours: num("max_hours"), traffic_pct: num("traffic_pct"),
    adults: num("adults"), children: num("children"), max_price: num("max_price"),
    min_rating: num("min_rating"), min_reviews: num("min_reviews"),
    review_checks: num("review_checks"), max_requests: num("max_requests"),
    free_cancel_only: f.free_cancel_only.checked, meals: f.meals.checked, nights: num("nights"), weekends: f.weekends.checked,
    ...(flex ? { from_date: f.start.value || null, to_date: f.end.value || null }
             : { check_in: f.start.value || null, check_out: f.end.value || null }),
  };
}
async function call(url, options) {
  let r;
  try { r = await fetch(url, options); } catch { throw new Error("Within Reach isn’t running. Start it again from the terminal."); }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = body.detail;
    throw new Error(Array.isArray(d)
      ? d.map((e) => (e.type === "value_error" ? e.msg.replace("Value error, ", "") : `${e.loc.at(-1)}: ${e.msg}`)).join(" ")
      : d || `Something went wrong (${r.status}).`);
  }
  return body;
}

/* scanning */
function running(on) {
  $("go").disabled = on;
  $("stop").hidden = $("progress").hidden = !on;
  $("stop").disabled = false;
}
async function poll() {
  try {
    const s = await call("/api/scan");
    if (s.state === "running") {
      running(true);
      $("step").textContent = s.step;
      $("count").textContent = s.found ? `${s.found.toLocaleString("en-IN")} places found so far` : "";
      if (s.total) { $("meter").max = s.total; $("meter").value = s.done; } else $("meter").removeAttribute("value");
      timer = setTimeout(poll, 1000);
      return;
    }
    running(false);
    if (s.state === "error") $("form-error").textContent = s.step;
    else if (s.state !== "idle") setTimeout(load, 300);
  } catch (e) {
    running(false);
    $("form-error").textContent = e.message;
  }
}
async function load() {
  const r = await call("/api/result");
  if (!r.listings) return;
  data = r; town = null; shown = PAGE; allTowns = false;
  render(true);
}
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  $("form-error").textContent = "";
  for (const n of form.querySelectorAll("input")) n.removeAttribute("aria-invalid");
  const bad = [...form.querySelectorAll("input")].find((n) => !n.closest("[hidden]") && !n.checkValidity());
  if (bad) {
    const more = bad.closest("details");
    if (more) more.open = true;
    bad.setAttribute("aria-invalid", "true");
    bad.focus();
    $("form-error").textContent = bad.validationMessage;
    return;
  }
  saveForm();
  running(true);
  $("step").textContent = "Starting"; $("count").textContent = "";
  try {
    await call("/api/scan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload()) });
    clearTimeout(timer);
    poll();
  } catch (err) {
    running(false);
    $("form-error").textContent = err.message;
  }
});
$("stop").addEventListener("click", () => { $("stop").disabled = true; $("step").textContent = "Stopping"; call("/api/scan/stop", { method: "POST" }).catch(() => {}); });
f.mode.addEventListener("change", syncMode);
f.start.addEventListener("change", () => {
  if (f.mode.value === "exact" && f.end.value <= f.start.value) {
    const d = new Date(f.start.value + "T00:00");
    d.setDate(d.getDate() + 2);
    f.end.value = iso(d);
  }
});
form.querySelectorAll("[data-live]").forEach((n) => n.addEventListener("input", () => { if (data) { shown = PAGE; saveForm(); render(); } }));
$("sort").addEventListener("change", () => { shown = PAGE; render(); });
$("all-towns").addEventListener("click", () => pickTown(null));
$("more-towns").addEventListener("click", () => { allTowns = !allTowns; render(); });
$("more-list").addEventListener("click", () => { shown += PAGE; render(); });
function pickTown(name) { town = name; shown = PAGE; render(true); }

/* results */
function good() {
  const rating = Number(f.min_rating.value || 0), reviews = Number(f.min_reviews.value || 0);
  const rows = data.listings.filter((r) => (r.rating || 0) >= rating && r.reviews >= reviews);
  const byPrice = rows.slice().sort((a, b) => a.total - b.total);
  byPrice.forEach((r, i) => (r.value = r.reliability.score / 2 + 50 * (1 - i / Math.max(1, rows.length - 1))));
  return rows;
}
const ORDER = {
  value: (a, b) => b.value - a.value,
  price: (a, b) => a.total - b.total,
  trust: (a, b) => b.reliability.score - a.reliability.score || a.total - b.total,
  drive: (a, b) => a.drive_min - b.drive_min || a.total - b.total,
};
function render(refit) {
  const p = data.params, rows = good();
  $("empty").hidden = true;
  $("full").hidden = false;
  $("bar-note").textContent = `From ${data.origin.name.split(",")[0]}, ${p.min_hours} to ${p.max_hours} hours away, ` +
    (p.mode === "exact" ? `${day(p.stays[0][0])} to ${day(p.stays[0][1])}` : `${p.nights} nights between ${day(p.from_date)} and ${day(p.to_date)}`);
  $("warnings").replaceChildren(...data.warnings.map((w) => el("li", {}, w)));
  $("warnings").hidden = !data.warnings.length;
  renderTowns(rows, p);
  const list = rows.filter((r) => !town || r.town === town).sort(ORDER[$("sort").value]);
  $("list-title").textContent = `${list.length.toLocaleString("en-IN")} ${list.length === 1 ? "place" : "places"}${town ? " in " + town : ""}`;
  $("sort-help").textContent = list.length ? SORT_HELP[$("sort").value]
    : `${data.listings.length} places were found, but none meet your limits. Lower the rating or review limit under “Reliability and scan settings”.`;
  $("list").replaceChildren(...list.slice(0, shown).map((r) => placeRow(r, p)));
  $("more-list").hidden = list.length <= shown;
  renderMap(list, refit);
}
function renderTowns(rows, p) {
  const groups = new Map();
  for (const r of rows) groups.set(r.town, [...(groups.get(r.town) || []), r]);
  const towns = [...groups].map(([name, rs]) => ({
    name, n: rs.length, drive: median(rs.map((r) => r.drive_min)),
    low: Math.min(...rs.map((r) => r.total)) / p.nights, mid: median(rs.map((r) => r.total)) / p.nights,
  })).sort((a, b) => b.n - a.n || a.low - b.low);
  const visible = allTowns ? towns : towns.slice(0, TOWNS);
  $("towns").tBodies[0].replaceChildren(...visible.map((t) => el("tr", { "aria-selected": String(t.name === town) },
    el("td", {}, el("button", { type: "button", className: "link", onclick: () => pickTown(t.name === town ? null : t.name) }, t.name)),
    el("td", {}, drive(t.drive)), el("td", {}, String(t.n)), el("td", {}, el("strong", {}, rupees(t.low))), el("td", {}, rupees(t.mid)))));
  $("all-towns").hidden = !town;
  $("more-towns").hidden = towns.length <= TOWNS;
  $("more-towns").textContent = allTowns ? "Show fewer towns" : `Show all ${towns.length} towns`;
}
function bookingUrl(r, p) {
  const q = new URLSearchParams({ check_in: r.check_in, check_out: r.check_out, adults: p.adults });
  if (p.children) q.set("children", p.children);
  return `https://www.airbnb.com/rooms/${encodeURIComponent(r.id)}?${q}`;
}
function placeRow(r, p) {
  const guests = p.adults + p.children, checked = r.review_check;
  const link = { href: bookingUrl(r, p), target: "_blank", rel: "noopener noreferrer" };
  const tags = r.badges.filter((b) => BADGES[b]).map((b) => el("li", { className: "tag in" }, BADGES[b]));
  tags.push(el("li", { className: r.free_cancel ? "tag in" : "tag" }, r.free_cancel ? "Free cancellation" : "No free cancellation"));
  if (p.meals) tags.push(el("li", { className: "tag in" }, "Breakfast provided, may cost extra"));
  if (checked && checked.checked) {
    const n = checked.unhappy;
    tags.push(el("li", { className: n ? "tag" : "tag in" }, `${n || "No"} ${n === 1 ? "complaint" : "complaints"} in ${checked.checked} recent reviews`));
  } else tags.push(el("li", { className: "tag" }, "Reviews not read yet"));
  const dates = Object.values(r.prices).sort((a, b) => a.total - b.total);
  const why = el("details", { className: "why" },
    el("summary", {}, `Reliability ${r.reliability.score} out of 100`),
    el("dl", {}, ...Object.entries(PARTS).flatMap(([k, [label, max]]) =>
      [el("dt", {}, label), el("dd", {}, k === "complaints" && !checked ? "Not checked" : max ? `${r.reliability.parts[k]} of ${max}` : String(r.reliability.parts[k]))])),
    ...(checked ? checked.flags.slice(0, 6).map((x) => el("blockquote", {}, x.quote,
      el("cite", {}, `${x.type === "other" ? "Low rating" : "About " + x.type}, ${x.stars ? x.stars + " stars, " : ""}${x.date}`))) : []));
  if (!checked) why.append(el("button", { type: "button", onclick: (e) => checkReviews(r, e.target) }, "Read its recent reviews"));
  const row = el("li", { className: "place", id: "place-" + r.id },
    el("a", { ...link, tabIndex: -1, "aria-hidden": "true" }, el("img", { className: "photo", alt: "", loading: "lazy", width: 168, height: 126, referrerPolicy: "no-referrer", src: r.images[0] ? r.images[0] + "?im_w=480" : null })),
    el("div", {}, el("h3", {}, el("a", link, r.name)),
      el("ul", { className: "facts" }, el("li", {}, `${r.kind} in ${r.town}`), el("li", {}, `${drive(r.drive_min)} drive`),
        el("li", {}, r.rating ? `${r.rating.toFixed(2)} from ${r.reviews} reviews` : "No rating yet"), ...r.facts.map((x) => el("li", {}, x))),
      el("ul", { className: "tags" }, ...tags), why),
    el("div", { className: "price" }, el("strong", {}, `${rupees(r.total / p.nights)} a night`),
      r.original_total > r.total ? el("div", {}, el("s", {}, rupees(r.original_total / p.nights))) : null,
      el("div", {}, `${rupees(r.total)} total before taxes`),
      guests > 1 ? el("div", {}, `${rupees(r.total / guests)} each for the stay`) : null,
      p.mode === "flexible" ? el("div", {}, `${day(r.check_in)} to ${day(r.check_out)}`) : null,
      dates.length > 1 ? el("details", {}, el("summary", {}, `${dates.length} dates priced`), ...dates.map((d) => el("div", {}, `${day(d.check_in)}: ${rupees(d.total)}`))) : null));
  const light = (on) => () => { const dot = dots.get(r.id); if (dot) { dot.setStyle(on ? lit() : plain()); if (on) dot.bringToFront(); } };
  row.addEventListener("mouseenter", light(true));
  row.addEventListener("mouseleave", light(false));
  return row;
}
async function checkReviews(r, button) {
  button.disabled = true;
  button.textContent = "Reading reviews";
  try {
    Object.assign(r, await call(`/api/reviews/${r.id}`, { method: "POST" }));
    render();
    const why = document.querySelector(`#place-${CSS.escape(r.id)} .why`);
    if (why) why.open = true;
  } catch (e) {
    button.disabled = false;
    button.textContent = "Try again";
    button.after(el("p", { className: "form-error", role: "alert" }, e.message));
  }
}
const plain = () => ({ radius: 6, weight: 1.5, color: css("--color-paper"), fillColor: css("--color-accent"), fillOpacity: 0.85 });
const lit = () => ({ radius: 10, weight: 2, color: css("--color-paper"), fillColor: css("--color-ink"), fillOpacity: 1 });
function renderMap(list, refit) {
  layer.clearLayers();
  dots = new Map();
  const start = [data.origin.lat, data.origin.lng];
  L.circleMarker(start, { radius: 8, weight: 3, color: css("--color-ink"), fillColor: css("--color-paper"), fillOpacity: 1 })
    .bindTooltip("Start").addTo(layer);
  list.forEach((r, i) => {
    const dot = L.circleMarker([r.lat, r.lng], plain()).addTo(layer);
    dot.bindPopup(() => el("div", { className: "leaflet-popup-content-inner" }, el("strong", {}, r.name),
      el("div", {}, `${rupees(r.total / data.params.nights)} a night, reliability ${r.reliability.score}`),
      el("button", { type: "button", className: "link", onclick: () => focusRow(r, i) }, "See it in the list")));
    dots.set(r.id, dot);
  });
  if (refit) map.fitBounds(L.latLngBounds([...(town ? [] : [start]), ...list.map((r) => [r.lat, r.lng])].concat(list.length ? [] : [start])), { padding: [24, 24], maxZoom: 13, animate: false });
}
function focusRow(r, i) {
  if (i >= shown) { shown = i + 1; render(); }
  const row = $("place-" + r.id);
  document.querySelectorAll(".place.lit").forEach((n) => n.classList.remove("lit"));
  row.classList.add("lit");
  row.scrollIntoView({ block: "center" });
  row.querySelector("h3 a").focus({ preventScroll: true });
}

/* With no search in the address bar, show the form as it was for the saved results. */
function restoreForm(p) {
  for (const n of form.querySelectorAll("[name]")) {
    if (p[n.name] == null) continue;
    if (n.type === "checkbox") n.checked = p[n.name]; else n.value = p[n.name];
  }
  if (!p.max_price) f.max_price.value = "";
  const flex = p.mode === "flexible", start = flex ? p.from_date : p.check_in;
  if (start >= f.start.min) { f.start.value = start; f.end.value = flex ? p.to_date : p.check_out; }
  syncMode();
}

setDefaults();
load().then(() => { if (data && !location.search) { restoreForm(data.params); render(); } }).catch(() => {});
poll();
