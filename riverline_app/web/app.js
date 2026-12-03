"use strict";
/* River LINE Scheduler dashboard. Plain JavaScript, no libraries, works offline. */
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hhmm = (m) => (m == null ? "" : String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(Math.round(m) % 60).padStart(2, "0"));
const toMin = (t) => { const k = /^(\d{1,2}):(\d{2})$/.exec(String(t).trim()); return k ? +k[1] * 60 + +k[2] : 0; };
const stamp = (prefix) => { const d = new Date(), p = (n) => String(n).padStart(2, "0"); return `${prefix}_${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`; };
const NB = "#257de0", SB = "#f47230";

const S = { state: null, view: null, name: null, compare: null, sched: "string", cache: new Map(), anMode: "further", anBase: null, cmpDir: "NB", picked: new Set(), demand: [], rules: [], watch: null, jobStart: 0, ttDir: "NB", boardStation: null, boardDir: "" };

async function api(path, body) {
  if (window.RL_LIBRARY) return libraryApi(path, body);        // library edition: answers are built in, no server
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-RiverLINE": "1" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const data = await r.json().catch(() => ({ error: "Unexpected reply from the program." }));
  if (!r.ok) throw new Error(data.error || "Request failed");
  return data;
}
let toastTimer;
function toast(msg, err) {
  const t = $("toast"); t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => (t.hidden = true), err ? 12000 : 5000);
}
const fail = (e) => toast(e.message || String(e), true);

/* ---------------- tooltips ---------------- */
document.addEventListener("mousemove", (e) => {
  const el = e.target.closest ? e.target.closest("[data-tip]") : null, tip = $("tip");
  if (!el) { tip.hidden = true; return; }
  tip.textContent = el.getAttribute("data-tip"); tip.hidden = false;
  const w = tip.offsetWidth; let x = e.clientX + 14; if (x + w > innerWidth - 8) x = e.clientX - w - 14;
  tip.style.left = x + "px"; tip.style.top = e.clientY + 14 + "px";
});

/* ---------------- loading ---------------- */
async function refreshState() {
  const st = await api("/api/state");
  const first = !S.state; S.state = st;
  const names = st.scenarios.map((s) => s.name);
  if (!S.name || !names.includes(S.name)) S.name = names.includes("optimized_8_LRV") ? "optimized_8_LRV" : names[0];
  if (!S.compare || !names.includes(S.compare)) S.compare = names.includes("NJT Gaps") && S.name !== "NJT Gaps" ? "NJT Gaps" : names.find((n) => n !== S.name) || S.name;
  if (S.namesKey !== names.join("\n")) { S.cache.clear(); S.namesKey = names.join("\n"); }
  fillSelect($("selScenario"), names, S.name); fillSelect($("selCompare"), names, S.compare);
  $("homePath").textContent = st.home; $("ver").textContent = "Version " + st.version;
  if (first) { S.demand = st.defaults.demand.map((r) => r.slice()); fillNewForm(st.defaults.inputs); renderDemand(); renderRules(); }
  renderJob(); renderScenarioTables(); renderJobs();
  return st;
}
function fillSelect(sel, names, value) {
  const want = names.join("\n");
  if (sel.dataset.names !== want) { sel.innerHTML = names.map((n) => `<option>${esc(n)}</option>`).join(""); sel.dataset.names = want; }
  sel.value = value;
}
async function getView(name) {
  if (!S.cache.has(name)) S.cache.set(name, await api("/api/scenario?name=" + encodeURIComponent(name)));
  return S.cache.get(name);
}
async function loadScenario(name) {
  S.name = name; $("selScenario").value = name;
  S.view = await getView(name);
  const hasParent = S.view.parent && S.state.scenarios.some((x) => x.name === S.view.parent);
  await setAnnulMode(hasParent ? "revise" : "further");
  renderAll();
}
function renderAll() { renderOverview(); renderSchedule(); renderAnnul(); renderScenarioTables(); renderExport(); renderMap(true); renderCompare(); renderPlanner(); }
const row = (name) => S.state.scenarios.find((s) => s.name === name);

/* ---------------- overview ---------------- */
function renderOverview() {
  const v = S.view, a = row(S.name), b = row(S.compare); if (!v || !a) return;
  let note = `<strong>${esc(v.name)}</strong> · ${esc(a.method)}`;
  if (v.parent) note += ` · replanned from <strong>${esc(v.parent)}</strong> (${esc(v.reason)})`;
  if (v.issues.length) note += `<span class="flag">${v.issues.length} validation exception${v.issues.length > 1 ? "s" : ""}: see Schedule › Validation</span>`;
  $("scenarioNote").innerHTML = note;
  const kpi = (lab, x, y, better, unit) => {
    let d = "";
    if (b && b.name !== a.name && x != null && y != null) {
      const diff = Math.round((x - y) * 100) / 100;
      const cls = diff === 0 || !better ? "" : (diff < 0) === (better === "low") ? "up" : "down";
      d = `<span class="${cls}">${diff > 0 ? "+" : ""}${diff}</span> vs ${esc(b.name)}`;
    }
    return `<div class="kpi"><div class="lab">${lab}</div><div class="val">${x ?? "–"}${unit ? `<span class="unit">${unit}</span>` : ""}</div><div class="delta">${d || "&nbsp;"}</div></div>`;
  };
  $("kpis").innerHTML = kpi("Full-line trips", a.trips, b && b.trips, "high") + kpi("Vehicles required", a.fleet, b && b.fleet, "low") +
    kpi("Mean rider wait", a.wait, b && b.wait, "low", "min") + kpi("Longest gap", a.max_gap, b && b.max_gap, "low", "min") +
    kpi("Track conflicts", a.conflicts, b && b.conflicts, "low") + kpi("Validation exceptions", a.issues, b && b.issues, "low");
  headwayChart(a, b && b.name !== a.name ? b : null);
  const i = v.inputs, rules = [];
  if (i.availability.length) rules.push("Fleet availability: " + i.availability.map((r) => `${r.vehicles} from ${r.from}`).join(", "));
  if (i.rules.max_trips) rules.push(`Trip cap ${i.rules.max_trips.per_direction} per direction`);
  if (i.rules.directional_trip_cap) rules.push(`Trip budget NB ${i.rules.directional_trip_cap.N}, SB ${i.rules.directional_trip_cap.S}`);
  if (i.rules.no_departures) rules.push(`${i.rules.no_departures.windows.length} departure blackout(s)`);
  if (i.rules.min_trips_in_period) rules.push(`${i.rules.min_trips_in_period.periods.length} minimum-trips rule(s)`);
  $("inputsBox").innerHTML = `<dl class="kv">
    <dt>Vehicles available</dt><dd>${esc(i.fleet)}</dd>
    <dt>Service window</dt><dd>${esc(i.service.window_start)} – ${esc(i.service.window_end)}</dd>
    <dt>First / last departure</dt><dd>by ${esc(i.service.first_departure_by)} / after ${esc(i.service.last_departure_after)}</dd>
    <dt>Gap between trains</dt><dd>${esc(i.headway_min)} to ${esc(i.headway_max.map((h) => h.minutes).join("/"))} min</dd>
    <dt>Turnaround</dt><dd>WEC ${esc(i.turn_min.WEC)} min · Trenton ${esc(i.turn_min.Trenton)} min</dd>
    <dt>Clearance at meets</dt><dd>${esc(i.buffer)} min</dd>
    <dt>Running time</dt><dd>NB ${esc(v.run_time.N)} min · SB ${esc(v.run_time.S)} min</dd>
    <dt>Rules</dt><dd>${rules.length ? esc(rules.join("; ")) : "None"}</dd>
    <dt>Source</dt><dd>${esc(v.provenance)}</dd>
    <dt>Search</dt><dd>${esc(v.metrics.solver_status || "")}${v.metrics.solve_seconds ? ` in ${esc(v.metrics.solve_seconds)} s` : ""}</dd></dl>`;
}
function headwayChart(a, b) {
  const periods = [["AM peak 6–9", "am"], ["Midday 9–15", "midday"], ["PM peak 15–18:30", "pm"]];
  const series = [[a, NB]].concat(b ? [[b, SB]] : []);
  const W = 560, H = 270, L = 40, R = 10, T = 14, B = 34, vals = series.flatMap(([s]) => periods.map(([, k]) => s[k] || 0));
  const top = Math.max(10, Math.ceil(Math.max(...vals) / 10) * 10), y = (v) => T + (H - T - B) * (1 - v / top), gw = (W - L - R) / periods.length, bw = Math.min(54, gw / (series.length + 1.2));
  let g = "";
  for (let t = 0; t <= top; t += 10) g += `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" stroke="#eceff3"/><text x="${L - 6}" y="${y(t) + 4}" text-anchor="end">${t}</text>`;
  periods.forEach(([lab, k], i) => {
    const cx = L + gw * (i + 0.5), x0 = cx - (series.length * bw + (series.length - 1) * 2) / 2;
    series.forEach(([s, col], j) => {
      const v = s[k]; if (v == null) return; const x = x0 + j * (bw + 2), yy = y(v), h = y(0) - yy;
      g += `<path class="bar" d="M${x},${y(0)}v${-(h - 4)}a4,4 0 0 1 4,-4h${bw - 8}a4,4 0 0 1 4,4v${h - 4}z" fill="${col}" data-tip="${esc(s.name)} · ${lab}: ${v} min"/><text class="lab" x="${x + bw / 2}" y="${yy - 5}" text-anchor="middle">${v}</text>`;
    });
    g += `<text x="${cx}" y="${H - 12}" text-anchor="middle">${lab}</text>`;
  });
  $("headwayChart").innerHTML = `<div class="legend">${series.map(([s, c]) => `<span><i style="background:${c}"></i>${esc(s.name)}</span>`).join("")}</div>
    <svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Mean headway by period">${g}<line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="#b9c0cb"/></svg>`;
}
function renderScenarioTables() {
  if (!S.state) return;
  const head = `<tr><th>Scenario</th><th class="num">Trips NB</th><th class="num">Trips SB</th><th class="num">Vehicles</th><th class="num">Mean wait</th><th class="num">Longest gap</th><th class="num">AM</th><th class="num">Midday</th><th class="num">PM</th><th class="num">Conflicts</th><th>Checks</th><th>Method</th><th>Based on</th></tr>`;
  $("tblScenarios").innerHTML = head + S.state.scenarios.map((s) => `<tr class="click ${s.name === S.name ? "sel" : ""}" data-name="${esc(s.name)}"><td>${esc(s.name)}</td><td class="num">${s.trips_nb}</td><td class="num">${s.trips_sb}</td><td class="num">${s.fleet}</td><td class="num">${s.wait ?? ""}</td><td class="num">${s.max_gap}</td><td class="num">${s.am ?? ""}</td><td class="num">${s.midday ?? ""}</td><td class="num">${s.pm ?? ""}</td><td class="num">${s.conflicts}</td><td>${s.issues ? `<span class="pill warn">${s.issues} exception${s.issues > 1 ? "s" : ""}</span>` : `<span class="pill ok">Passed</span>`}</td><td>${esc(s.method)}</td><td>${esc(s.parent || "–")}</td></tr>`).join("");
  $("tblManage").innerHTML = `<tr><th>Scenario</th><th>Created (UTC)</th><th>Based on</th><th>Reason</th><th></th></tr>` + S.state.scenarios.map((s) => `<tr><td>${esc(s.name)}</td><td>${esc(s.created.replace("T", " ").slice(0, 16))}</td><td>${esc(s.parent || "–")}</td><td class="wrap">${esc(s.reason)}</td><td><button class="link" data-view="${esc(s.name)}">View</button> &nbsp; <button class="link" data-del="${esc(s.name)}" style="color:#b3261e">Delete</button></td></tr>`).join("");
}

/* ---------------- schedule views ---------------- */
function renderSchedule() {
  const v = S.view; if (!v) return;
  document.querySelectorAll("#schedTabs button").forEach((b) => b.classList.toggle("on", b.dataset.view === S.sched));
  const body = $("schedBody");
  ({ string: stringChart, vehicles: vehicleChart, timetable: timetableView, board: boardView, gaps: gapsView, changes: changesView, validation: validationView }[S.sched])(v, body);
}
function timeAxis(v) {
  const lo = Math.floor(toMin(v.inputs.service.window_start) / 60) * 60, hi = Math.ceil(Math.max(toMin(v.inputs.service.window_end), ...v.trips.map((t) => t.arr)) / 60) * 60;
  return { lo, hi, pxh: 68 };
}
const tripTip = (t) => `${t.dir} train ${t.train} · LRV ${t.car} · ${hhmm(t.dep)} → ${hhmm(t.arr)}`;
function stringChart(v, body) {
  const ax = timeAxis(v), L = 138, R = 16, T = 26, B = 14, H = 600, W = L + R + ((ax.hi - ax.lo) / 60) * ax.pxh;
  const mps = v.stations.map((s) => s.mp), m0 = Math.min(...mps), m1 = Math.max(...mps);
  const x = (m) => L + ((m - ax.lo) / 60) * ax.pxh, y = (mp) => T + (H - T - B) * (1 - (mp - m0) / (m1 - m0));
  let g = "";
  v.passing.forEach((p) => { const a = y(Math.min(p.to_mp, m1)), b = y(Math.max(p.from_mp, m0)); g += `<rect x="${L}" y="${a}" width="${W - L - R}" height="${Math.max(1.5, b - a)}" fill="#eef4fb" data-tip="${esc(p.name)}: trains can pass here"/>`; });
  for (let m = ax.lo; m <= ax.hi; m += 60) g += `<line x1="${x(m)}" x2="${x(m)}" y1="${T}" y2="${H - B}" stroke="#e3e7ed"/><text x="${x(m)}" y="${T - 9}" text-anchor="middle">${hhmm(m)}</text>`;
  let lastY = 1e9;
  v.stations.slice().sort((a, b) => a.mp - b.mp).forEach((s) => {
    const yy = y(s.mp); g += `<line x1="${L - 4}" x2="${W - R}" y1="${yy}" y2="${yy}" stroke="#f0f2f5"/>`;
    if (lastY - yy >= 13) { g += `<text class="lab" x="${L - 8}" y="${yy + 4}" text-anchor="end">${esc(s.name)}</text>`; lastY = yy; }
  });
  v.annulled_trips.forEach((t) => {            // annulled trips stay visible, dashed, at their old times
    const like = v.trips.find((k) => k.dir === t.dir); if (!like) return;
    const pts = like.stops.map(([si, m]) => `${x(m - like.dep + t.dep).toFixed(1)},${y(v.stations[si].mp).toFixed(1)}`).join(" ");
    g += `<polyline class="trip" points="${pts}" stroke="#b3261e" stroke-dasharray="6 4" data-tip="${esc(`${t.dir} ${hhmm(t.dep)} · annulled`)}"/>`;
  });
  v.trips.forEach((t) => {
    const pts = t.stops.map(([si, m]) => `${x(m).toFixed(1)},${y(v.stations[si].mp).toFixed(1)}`).join(" ");
    g += `<polyline class="trip" points="${pts}" stroke="${t.dir === "NB" ? NB : SB}" data-tip="${esc(tripTip(t))}"/>`;
  });
  body.innerHTML = `<h2>Time–distance chart <span class="unit">${esc(v.name)} · each line is one train; lines may only cross inside a shaded band</span></h2>
    <div class="legend"><span><i style="background:${NB}"></i>Northbound (WEC → Trenton)</span><span><i style="background:${SB}"></i>Southbound (Trenton → WEC)</span><span><i class="band"></i>Double track or siding</span>${v.annulled_trips.length ? `<span><i class="sw dash" style="border-top-color:#b3261e;background:none;width:22px;height:0;border-radius:0"></i>Annulled</span>` : ""}</div>
    <div class="chartscroll"><svg width="${W}" height="${H}" role="img" aria-label="Time-distance chart of all trains">${g}</svg></div>
    <p class="muted small">Hover a line for the train, vehicle and times. Scroll sideways for the rest of the day. The same data is in the Timetable view.</p>`;
}
function vehicleChart(v, body) {
  const ax = timeAxis(v), cars = [...new Set(v.trips.map((t) => t.car))].sort((a, b) => a - b), L = 70, R = 16, T = 26, rh = 30, H = T + cars.length * rh + 10, W = L + R + ((ax.hi - ax.lo) / 60) * ax.pxh;
  const x = (m) => L + ((m - ax.lo) / 60) * ax.pxh; let g = "";
  for (let m = ax.lo; m <= ax.hi; m += 60) g += `<line x1="${x(m)}" x2="${x(m)}" y1="${T}" y2="${H - 6}" stroke="#e3e7ed"/><text x="${x(m)}" y="${T - 9}" text-anchor="middle">${hhmm(m)}</text>`;
  cars.forEach((c, i) => {
    const yy = T + i * rh; g += `<text class="lab" x="${L - 10}" y="${yy + rh / 2 + 4}" text-anchor="end">LRV ${c}</text>`;
    v.trips.filter((t) => t.car === c).forEach((t) => { g += `<rect class="bar" x="${x(t.dep) + 1}" y="${yy + 6}" width="${Math.max(2, x(t.arr) - x(t.dep) - 2)}" height="${rh - 12}" rx="4" fill="${t.dir === "NB" ? NB : SB}" data-tip="${esc(tripTip(t))}"/>`; });
  });
  const rows = v.trips.slice().sort((a, b) => a.car - b.car || a.order - b.order);
  body.innerHTML = `<h2>Vehicle plan <span class="unit">${esc(v.name)} · ${cars.length} vehicles · gaps between bars are turnarounds</span></h2>
    <div class="legend"><span><i style="background:${NB}"></i>Northbound trip</span><span><i style="background:${SB}"></i>Southbound trip</span></div>
    <div class="chartscroll"><svg width="${W}" height="${H}" role="img" aria-label="Vehicle plan">${g}</svg></div>
    <div class="scroll" style="margin-top:14px"><table class="data"><tr><th>LRV</th><th class="num">Trip</th><th>Direction</th><th>Depart</th><th>Arrive</th><th class="num">Wait before next (min)</th></tr>${rows.map((t, i) => { const n = rows[i + 1]; return `<tr><td>LRV ${t.car}</td><td class="num">${t.order}</td><td><span class="dot ${t.dir}"></span>${t.dir}</td><td>${hhmm(t.dep)}</td><td>${hhmm(t.arr)}</td><td class="num">${n && n.car === t.car ? n.dep - t.arr : ""}</td></tr>`; }).join("")}</table></div>`;
}
function timetableView(v, body) {
  const d = S.ttDir, order = v.stations.map((s, i) => i); if (d === "SB") order.reverse();
  const trips = v.trips.filter((t) => t.dir === d).sort((a, b) => a.dep - b.dep);
  body.innerHTML = `<h2>Station timetable <span class="unit">${esc(v.name)}</span></h2>
    <div class="toolbar"><label>Direction <select id="ttDir"><option ${d === "NB" ? "selected" : ""}>NB</option><option ${d === "SB" ? "selected" : ""}>SB</option></select></label><span class="muted small">${trips.length} trips. A blank station has no time in the supplied running-time profile.</span></div>
    <div class="scroll tall"><table class="data"><tr><th>Train</th><th>LRV</th>${order.map((i) => `<th>${esc(v.stations[i].name)}</th>`).join("")}</tr>${trips.map((t) => { const at = new Map(t.stops); return `<tr><td>${esc(t.train)}</td><td>${t.car}</td>${order.map((i) => `<td>${hhmm(at.get(i))}</td>`).join("")}</tr>`; }).join("")}</table></div>`;
  $("ttDir").onchange = (e) => { S.ttDir = e.target.value; renderSchedule(); };
}
function boardView(v, body) {
  if (S.boardStation == null || !v.stations[S.boardStation]) S.boardStation = 0;
  const rows = []; v.trips.forEach((t) => { if (S.boardDir && t.dir !== S.boardDir) return; const at = new Map(t.stops); if (at.has(S.boardStation)) rows.push([at.get(S.boardStation), t]); });
  rows.sort((a, b) => a[0] - b[0]);
  body.innerHTML = `<h2>Stop board <span class="unit">${esc(v.name)}</span></h2>
    <div class="toolbar"><label>Station <select id="bdSt">${v.stations.map((s, i) => `<option value="${i}" ${i === S.boardStation ? "selected" : ""}>${esc(s.name)}</option>`).join("")}</select></label>
    <label>Direction <select id="bdDir"><option value="">Both</option><option ${S.boardDir === "NB" ? "selected" : ""}>NB</option><option ${S.boardDir === "SB" ? "selected" : ""}>SB</option></select></label><span class="muted small">${rows.length} trains</span></div>
    <div class="scroll tall"><table class="data"><tr><th>Time</th><th>Direction</th><th>Train</th><th>LRV</th></tr>${rows.map(([m, t]) => `<tr><td>${hhmm(m)}</td><td><span class="dot ${t.dir}"></span>${t.dir}</td><td>${esc(t.train)}</td><td>${t.car}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">No times at this station in the running-time profile.</td></tr>`}</table></div>`;
  $("bdSt").onchange = (e) => { S.boardStation = +e.target.value; renderSchedule(); }; $("bdDir").onchange = (e) => { S.boardDir = e.target.value; renderSchedule(); };
}
function gapsView(v, body) {
  const max = Math.max(...v.gaps.map((g) => g.gap));
  body.innerHTML = `<h2>Departures and gaps <span class="unit">${esc(v.name)} · terminal departures and time to the next train in the same direction</span></h2>
    <div class="scroll tall"><table class="data"><tr><th>Direction</th><th>Departure</th><th>Next departure</th><th class="num">Gap (min)</th><th></th></tr>${v.gaps.map((g) => `<tr><td><span class="dot ${g.dir}"></span>${g.dir}</td><td>${hhmm(g.from)}</td><td>${hhmm(g.to)}</td><td class="num">${g.gap}</td><td>${g.gap === max ? `<span class="pill warn">Longest</span>` : ""}</td></tr>`).join("")}</table></div>`;
}
function changesView(v, body) {
  if (!v.parent) { body.innerHTML = `<h2>Changes</h2><p class="muted">This schedule was not replanned from another one, so there is nothing to compare.</p>`; return; }
  const rows = v.changes.slice().sort((a, b) => (a.dir < b.dir ? -1 : a.dir > b.dir ? 1 : (a.old ?? a.new) - (b.old ?? b.new)));
  const n = (s) => rows.filter((r) => r.status === s).length;
  const pill = { Annulled: "bad", "Removed by optimizer": "bad", "Retimed match": "warn", Added: "ok", Unchanged: "" };
  body.innerHTML = `<h2>Changes from ${esc(v.parent)} <span class="unit">${n("Annulled")} annulled · ${n("Retimed match")} retimed · ${n("Removed by optimizer")} removed by optimizer · ${n("Unchanged")} unchanged</span></h2>
    <p class="muted small">Reason: ${esc(v.reason)}. Retimed trips are matched to the nearest remaining departure in the same direction; the match is an estimate, not a fixed train identity.</p>
    <div class="scroll tall"><table class="data"><tr><th>Direction</th><th>Previous departure</th><th>New departure</th><th class="num">Shift (min)</th><th>Change</th></tr>${rows.map((c) => `<tr><td><span class="dot ${c.dir}"></span>${c.dir}</td><td>${hhmm(c.old)}</td><td>${hhmm(c.new)}</td><td class="num">${c.shift == null ? "" : (c.shift > 0 ? "+" : "") + c.shift}</td><td><span class="pill ${pill[c.status] || ""}">${esc(c.status)}</span></td></tr>`).join("")}</table></div>`;
}
function validationView(v, body) {
  body.innerHTML = `<h2>Validation <span class="unit">${esc(v.name)}</span></h2>` + (v.issues.length
    ? `<p class="muted small">These are exceptions under the model's rules. Supplied historical timetables can have them; newly computed schedules must pass every check before they are saved.</p><div class="scroll"><table class="data"><tr><th>Check</th><th>Direction</th><th>Detail</th></tr>${v.issues.map((i) => `<tr><td>${esc(i[0])}</td><td>${esc(i[1])}</td><td class="wrap">${esc(i[2])}</td></tr>`).join("")}</table></div>`
    : `<p><span class="pill ok">Passed</span> No exceptions: service window, headways, single-track meets, fleet and rules all check out.</p>`);
}

/* ---------------- annul & replan ----------------
   Two ways to work:
   "further": annul trips of the schedule being viewed (a new disruption).
   "revise":  the schedule being viewed is itself a replan. Show the plan it came from with the
              annulled trips crossed out; tick more, or untick one to restore it, and replan
              again from that original plan. */
async function setAnnulMode(mode) {
  const v = S.view; S.anMode = mode; S.picked.clear();
  $("anName").value = stamp("replan");
  if (mode === "revise") {
    S.anBase = await getView(v.parent);
    v.annulled_trips.forEach((t) => { const k = S.anBase.trips.find((x) => x.dir === t.dir && x.dep === t.dep); if (k) S.picked.add(k.key); });
    const q = v.request || {};
    $("anReason").value = q.reason || v.reason || "";
    $("anTime").value = q.effective_time ? hhmm(toMin(q.effective_time)) : hhmm(v.frozen_before || toMin(v.inputs.service.window_start));
    $("anFleet").value = q.remaining_vehicles || 0; $("anRestore").value = q.restore_time ? hhmm(toMin(q.restore_time)) : "";
    $("anGap").value = q.maximum_gap || 0; $("anBlackout").value = q.blackout_minutes || 1; $("anEffort").value = q.effort === "standard" ? "standard" : "quick";
  } else {
    S.anBase = v;
    $("anReason").value = ""; $("anFleet").value = 0; $("anRestore").value = ""; $("anGap").value = 0; $("anBlackout").value = 1;
    $("anTime").value = hhmm(Math.max(toMin(v.inputs.service.window_start), v.frozen_before || 0));
  }
  S.anOriginal = new Set(S.picked);
}
function renderAnnul() {
  const v = S.view, base = S.anBase; if (!v || !base) return;
  const cut = toMin($("anTime").value || "00:00"), dir = $("anDir").value, revise = S.anMode === "revise";
  const canRevise = v.parent && S.state.scenarios.some((x) => x.name === v.parent);
  $("anMode").innerHTML = (revise
    ? `Revising the annulment of <strong>${esc(base.name)}</strong>. Crossed-out trips are annulled in <strong>${esc(v.name)}</strong>. Untick one to restore it, or tick more, then replan. The search starts again from ${esc(base.name)}.`
    : `Annulling trips of <strong>${esc(base.name)}</strong>. Tick the trips to cancel. Trips before the effective time stay exactly as they are.`)
    + (canRevise ? `<div class="seg"><button data-mode="revise" class="${revise ? "on" : ""}">Revise this annulment</button><button data-mode="further" class="${revise ? "" : "on"}">Annul further trips of ${esc(v.name)}</button></div>` : "");
  [...S.picked].forEach((k) => { const t = base.trips.find((x) => x.key === k); if (!t || t.dep < cut) S.picked.delete(k); });
  $("tblAnnul").innerHTML = `<tr><th>Annul</th><th>Direction</th><th>Depart</th><th>Arrive</th><th>Train</th><th>LRV</th><th></th></tr>` + base.trips.filter((t) => !dir || t.dir === dir).map((t) => {
    const off = t.dep < cut, on = S.picked.has(t.key);
    return `<tr class="${off ? "off" : ""} ${on ? "struck" : ""}"><td><input type="checkbox" data-key="${esc(t.key)}" ${on ? "checked" : ""} ${off ? "disabled title='Already departed before the effective time'" : ""} aria-label="Annul ${t.dir} ${hhmm(t.dep)}"></td><td><span class="dot ${t.dir}"></span>${t.dir}</td><td class="t">${hhmm(t.dep)}</td><td class="t">${hhmm(t.arr)}</td><td class="t">${esc(t.train)}</td><td>${t.car}</td><td class="st">${annulLabel(t.key)}</td></tr>`;
  }).join("");
  annulCount();
}
function annulLabel(key) {
  const on = S.picked.has(key), was = S.anOriginal.has(key);
  if (on) return was ? `<span class="pill bad">Annulled</span>` : `<span class="pill bad">To annul</span>`;
  return was ? `<span class="pill ok">To restore</span>` : "";
}
function annulCount() {
  const add = [...S.picked].filter((k) => !S.anOriginal.has(k)).length, restore = [...S.anOriginal].filter((k) => !S.picked.has(k)).length;
  $("anCount").textContent = S.anMode === "revise" ? `  ${S.picked.size} annulled` + (add || restore ? ` (${add} added, ${restore} restored)` : " (no changes yet)") : S.picked.size ? `  ${S.picked.size} trip${S.picked.size > 1 ? "s" : ""} selected` : "  No trips selected";
}
$("tblAnnul").addEventListener("change", (e) => {
  const k = e.target.dataset.key; if (!k) return; e.target.checked ? S.picked.add(k) : S.picked.delete(k);
  const tr = e.target.closest("tr"); tr.classList.toggle("struck", e.target.checked); tr.querySelector(".st").innerHTML = annulLabel(k); annulCount();
});
$("anMode").addEventListener("click", async (e) => { const m = e.target.dataset.mode; if (m && m !== S.anMode) { try { await setAnnulMode(m); renderAnnul(); } catch (err) { fail(err); } } });
function annulCutoff() {
  // Update rows in place. Rebuilding the table here would swallow the user's next click on a checkbox.
  const cut = toMin($("anTime").value || "00:00");
  $("tblAnnul").querySelectorAll("input[data-key]").forEach((box) => {
    const t = S.anBase.trips.find((x) => x.key === box.dataset.key), off = !t || t.dep < cut, tr = box.closest("tr");
    if (off && S.picked.has(box.dataset.key)) { S.picked.delete(box.dataset.key); box.checked = false; tr.classList.remove("struck"); tr.querySelector(".st").innerHTML = annulLabel(box.dataset.key); }
    box.disabled = off; box.title = off ? "Already departed before the effective time" : ""; tr.classList.toggle("off", off);
  });
  annulCount();
}
$("anTime").addEventListener("input", annulCutoff); $("anTime").addEventListener("change", annulCutoff); $("anDir").addEventListener("change", renderAnnul);
$("anClear").onclick = () => { S.picked.clear(); renderAnnul(); };
$("btnAnnul").onclick = async () => {
  try {
    if (!S.picked.size && !Number($("anFleet").value || 0)) throw new Error(S.anMode === "revise" ? `Nothing is annulled any more, so there is nothing to replan. View ${S.anBase.name} instead: it is the plan with every trip running.` : "Tick at least one trip to annul in the list on the right, or enter how many vehicles are still available.");
    const name = $("anName").value.trim();
    const r = await api("/api/annul", { name, base: S.anBase.name, selected: [...S.picked], use_library: $("anLibrary").checked, options: { reason: $("anReason").value, effective_time: $("anTime").value, remaining_vehicles: Number($("anFleet").value || 0), restore_time: $("anRestore").value || "", maximum_gap: Number($("anGap").value || 0), blackout_minutes: Number($("anBlackout").value || 1), effort: $("anEffort").value } });
    if (r.library) {                                   // this disruption was worked out in advance: no waiting
      await refreshState(); await loadScenario(r.name); S.compare = S.view.parent; $("selCompare").value = S.compare; renderOverview(); showTab("compare");
      toast(`Prepared answer used (${r.case}). Checked against the rules just now; no search was needed.`);
      return;
    }
    startWatching(r.job, "Replanning: " + name);
  } catch (e) { fail(e); }
};

/* ---------------- new schedule ---------------- */
const NEW_KEYS = ["fleet", "min_gap", "max_gap", "buffer", "turn_wec", "turn_trenton", "trip_cap", "start", "end", "first_by", "last_after", "effort"];
function fillNewForm(inp) { NEW_KEYS.forEach((k) => ($("nw_" + k).value = inp[k])); $("nwName").value = stamp("plan"); }
function renderDemand() {
  $("tblDemand").innerHTML = `<tr><th>Direction</th><th>From</th><th>Riders per hour</th><th></th></tr>` + S.demand.map((r, i) => `<tr><td><select data-i="${i}" data-c="0"><option ${r[0] === "NB" ? "selected" : ""}>NB</option><option ${r[0] === "SB" ? "selected" : ""}>SB</option></select></td><td><input type="text" class="hm" placeholder="HH:MM" maxlength="5" inputmode="numeric" data-i="${i}" data-c="1" value="${esc(r[1])}"></td><td><input type="number" min="0" data-i="${i}" data-c="2" value="${esc(r[2])}"></td><td><button class="link" data-rm="${i}" aria-label="Remove row">Remove</button></td></tr>`).join("");
}
$("tblDemand").addEventListener("change", (e) => { const i = e.target.dataset.i; if (i == null) return; const c = +e.target.dataset.c; S.demand[i][c] = c === 2 ? (e.target.value === "" ? null : Number(e.target.value)) : e.target.value; });
$("tblDemand").addEventListener("click", (e) => { if (e.target.dataset.rm != null) { S.demand.splice(+e.target.dataset.rm, 1); renderDemand(); } });
$("dmAdd").onclick = () => { S.demand.push(["NB", "12:00", 0]); renderDemand(); };
$("dmReset").onclick = () => { S.demand = S.state.defaults.demand.map((r) => r.slice()); renderDemand(); };
$("dmFile").onchange = async (e) => { const f = e.target.files[0]; if (!f) return; try { S.demand = (await api("/api/demand-csv", { text: await f.text() })).demand; renderDemand(); toast(`Loaded ${S.demand.length} demand rows from ${f.name}`); } catch (err) { fail(err); } e.target.value = ""; };
const RULE_KINDS = ["Required departure", "Departure blackout", "Minimum trips", "Fleet availability"];
function renderRules() {
  $("tblRules").innerHTML = `<tr><th>Rule</th><th>Direction</th><th>Start</th><th>End</th><th>Value</th><th></th></tr>` + (S.rules.map((r, i) => `<tr><td><select data-i="${i}" data-c="0">${RULE_KINDS.map((k) => `<option ${r[0] === k ? "selected" : ""}>${k}</option>`).join("")}</select></td><td><select data-i="${i}" data-c="1">${["Both", "NB", "SB"].map((k) => `<option ${r[1] === k ? "selected" : ""}>${k}</option>`).join("")}</select></td><td><input type="text" class="hm" placeholder="HH:MM" maxlength="5" inputmode="numeric" data-i="${i}" data-c="2" value="${esc(r[2])}"></td><td><input type="text" class="hm" placeholder="HH:MM" maxlength="5" inputmode="numeric" data-i="${i}" data-c="3" value="${esc(r[3])}"></td><td><input type="number" min="0" data-i="${i}" data-c="4" value="${esc(r[4] ?? "")}"></td><td><button class="link" data-rm="${i}">Remove</button></td></tr>`).join("") || `<tr><td colspan="6" class="muted">No rules. The schedule is limited only by fleet, track and headway policy.</td></tr>`);
}
$("tblRules").addEventListener("change", (e) => { const i = e.target.dataset.i; if (i == null) return; const c = +e.target.dataset.c; S.rules[i][c] = c === 4 ? (e.target.value === "" ? null : Number(e.target.value)) : e.target.value; });
$("tblRules").addEventListener("click", (e) => { if (e.target.dataset.rm != null) { S.rules.splice(+e.target.dataset.rm, 1); renderRules(); } });
$("rlAdd").onclick = () => { S.rules.push(["Departure blackout", "Both", "10:00", "11:00", null]); renderRules(); };
$("btnGenerate").onclick = async () => {
  try {
    const name = $("nwName").value.trim(), inputs = { name };
    NEW_KEYS.forEach((k) => { const el = $("nw_" + k); inputs[k] = el.type === "number" ? (el.value === "" ? null : Number(el.value)) : el.value; });
    const r = await api("/api/generate", { name, inputs, demand: S.demand, rules: S.rules });
    startWatching(r.job, "Generating: " + name);
  } catch (e) { fail(e); }
};

/* ---------------- jobs ---------------- */
function startWatching(jid, title) { S.watch = jid; S.jobStart = Date.now(); $("jobTitle").textContent = title; refreshState().catch(fail); }
function renderJob() {
  const st = S.state, running = st.running;
  $("jobBanner").hidden = !running; if (!running) $("jobProgress").hidden = true;
  document.querySelectorAll("#btnAnnul,#btnGenerate,#btnImport").forEach((b) => (b.disabled = !!running));
  if (running) {
    if (!S.watch) { S.watch = running; S.jobStart = Date.now(); const j = st.jobs.find((x) => x.id === running); $("jobTitle").textContent = j ? j.action : "Searching…"; }
    const s = Math.floor((Date.now() - S.jobStart) / 1000); $("jobElapsed").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} elapsed. You can keep using the dashboard.`;
    const log = $("jobLog"); log.textContent = st.log || "Starting the optimizer…"; log.scrollTop = log.scrollHeight;
    api("/api/progress?id=" + running).then((p) => {
      $("jobProgress").hidden = !p.points.length; if (!p.points.length) return;
      progressChart($("jobProgChart"), p.points); $("jobAdvice").textContent = (p.solve > 1 ? `Search step ${p.solve}. ` : "") + p.advice.text;
    }).catch(() => {});
  } else if (S.watch) {
    const j = st.jobs.find((x) => x.id === S.watch); S.watch = null;
    if (j && j.status === "Succeeded") {
      toast(`Done. New schedule saved and loaded: ${j.result}`); $("nwName").value = stamp("plan");
      const before = S.name;
      loadScenario(j.result).then(() => {
        S.compare = S.view.parent || before; $("selCompare").value = S.compare; renderOverview();
        showTab(S.view.parent ? "compare" : "overview");
      }).catch(fail);
    }
    else if (j && j.status === "Cancelled") toast("Search cancelled. Existing scenarios are unchanged.");
    else if (j) toast(`${j.action} did not produce a schedule.\n${j.message}\n\nNothing was changed. Try Standard effort, or relax the fleet, gap or rule that conflicts.`, true);
  }
}
function renderJobs() {
  const cls = { Succeeded: "ok", Failed: "bad", Cancelled: "warn", Interrupted: "warn" };
  $("tblJobs").innerHTML = `<tr><th>Started (UTC)</th><th>Request</th><th>Status</th><th>Result</th><th>Message</th><th></th></tr>` + (S.state.jobs.map((j) => `<tr><td>${esc(j.created.replace("T", " ").slice(0, 19))}</td><td>${esc(j.action)}</td><td><span class="pill ${cls[j.status] || ""}">${esc(j.status)}</span></td><td>${esc(j.result || "")}</td><td class="wrap">${esc(j.message || "")}</td><td><button class="link" data-log="${esc(j.id)}">Log</button></td></tr>`).join("") || `<tr><td colspan="6" class="muted">No requests yet.</td></tr>`);
}
$("tblJobs").addEventListener("click", async (e) => { const id = e.target.dataset.log; if (!id) return; try { const r = await api("/api/joblog?id=" + id); const el = $("histLog"); el.hidden = false; el.style.maxHeight = "300px"; el.textContent = r.log || "No log recorded for this request."; } catch (err) { fail(err); } });
$("btnStopKeep").onclick = async () => { if (S.state && S.state.running) { try { await api("/api/stop", { id: S.state.running }); toast("Stopping. The best timetable found so far will be checked and saved."); } catch (e) { fail(e); } } };
$("btnCancel").onclick = async () => { if (confirm("Stop the running search? Existing scenarios are not affected.")) { try { await api("/api/cancel", {}); await refreshState(); } catch (e) { fail(e); } } };

/* ---------------- data tab ---------------- */
function renderExport() { $("expName").textContent = S.name; $("expXlsx").href = "/api/export.xlsx?name=" + encodeURIComponent(S.name); $("expZip").href = "/api/export.zip?name=" + encodeURIComponent(S.name); }
$("openExports").onclick = () => api("/api/open-folder", { which: "exports" }).catch(fail);
$("openHome").onclick = () => api("/api/open-folder", { which: "home" }).catch(fail);
$("btnImport").onclick = async () => {
  try {
    const dep = $("imDep").files[0]; if (!dep) throw new Error("Choose a departures file first.");
    const cfg = $("imCfg").files[0];
    const r = await api("/api/import", { name: $("imName").value.trim(), filename: dep.name, departures: await dep.text(), config: cfg ? await cfg.text() : "" });
    await refreshState(); await loadScenario(r.name); showTab("overview");
    toast(r.issues ? `Loaded ${r.name} with ${r.issues} validation exception(s). See Schedule › Validation.` : `Loaded ${r.name}. All checks passed.`);
    $("imName").value = ""; $("imDep").value = ""; $("imCfg").value = "";
  } catch (e) { fail(e); }
};
$("tblManage").addEventListener("click", async (e) => {
  const d = e.target.dataset;
  try {
    if (d.view) { await loadScenario(d.view); showTab("overview"); }
    if (d.del && confirm(`Delete scenario "${d.del}"? This cannot be undone.`)) { await api("/api/delete", { name: d.del }); await refreshState(); await loadScenario(S.name); toast("Deleted " + d.del); }
  } catch (err) { fail(err); }
});

/* ---------------- navigation ---------------- */
function showTab(name) {
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("on", t.id === "tab-" + name));
  if (name !== "map" && MAP.playing) mapPlay(false);
  if (name === "map") renderMap(true);
  if (name === "compare") renderCompare();
  if (name === "library") renderLibrary();
  if (name === "planner") renderPlanner();
  window.scrollTo(0, 0);
}
document.querySelector(".tabs").addEventListener("click", (e) => e.target.dataset.tab && showTab(e.target.dataset.tab));
$("schedTabs").addEventListener("click", (e) => { if (e.target.dataset.view) { S.sched = e.target.dataset.view; renderSchedule(); } });
$("selScenario").onchange = (e) => loadScenario(e.target.value).catch(fail);
$("selCompare").onchange = (e) => { S.compare = e.target.value; renderOverview(); renderMap(true); renderCompare(); };
$("tblScenarios").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-name]"); if (tr) loadScenario(tr.dataset.name).catch(fail); });
$("btnQuit").onclick = async () => {
  if (!confirm("Stop River LINE Scheduler? Saved schedules are kept." + (S.state && S.state.running ? "\n\nA search is running and will be cancelled." : ""))) return;
  try { await api("/api/quit", {}); } catch (e) { /* server is going away */ }
  stopped = true; document.body.innerHTML = `<div style="padding:60px;text-align:center;font-size:16px">River LINE Scheduler has stopped. You can close this tab.<br><span style="color:#5b6470">Your schedules are saved. Start the program again to continue.</span></div>`;
};

/* ---------------- start ---------------- */
let stopped = false, misses = 0;
async function tick() {
  if (stopped) return;
  try { await refreshState(); misses = 0; }
  catch (e) { if (++misses === 3) toast("Lost contact with the program. If you closed its window, start it again and reload this page.", true); }
  setTimeout(tick, S.state && S.state.running ? 1500 : 5000);
}
(async () => {
  initViews(); initLibrary(); initPlanner();
  try { await refreshState(); await loadScenario(S.name); } catch (e) { fail(e); }
  setTimeout(tick, 1500);
})();
