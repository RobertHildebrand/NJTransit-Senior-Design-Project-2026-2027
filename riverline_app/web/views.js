"use strict";
/* Map and Compare views. Loaded before app.js; uses its helpers ($, esc, hhmm, toMin, S, row) at call time. */

/* ================= riders: who is waiting, who is on board =================
   The schedule model only knows riders per hour for each direction. To show
   people at stations, that rate is split between stations in proportion to
   2024 average weekday boardings, and each rider's destination is assumed
   proportional to the boardings of the stations ahead. Illustrative, not a
   ridership forecast. */
function buildFlow(v) {
  if (v._flow) return v._flow;
  const geo = v.geo, n = v.stations.length;
  const b = v.stations.map((_, i) => (geo && geo.stations[i] && geo.stations[i].weekday_boardings) || 0);
  const lo = toMin(v.inputs.service.window_start), hi = Math.max(toMin(v.inputs.service.window_end), ...v.trips.map((t) => t.arr));
  const ahead = { NB: b.map((_, i) => b.slice(i + 1).reduce((a, x) => a + x, 0)), SB: b.map((_, i) => b.slice(0, i).reduce((a, x) => a + x, 0)) };
  const share = {}, cum = {};
  for (const [dir, key] of [["NB", "N"], ["SB", "S"]]) {
    const w = b.map((x, i) => x * ahead[dir][i]), tot = w.reduce((a, x) => a + x, 0) || 1;
    share[dir] = w.map((x) => x / tot);
    const rows = (v.inputs.demand[key] || []).map(([t, r]) => [toMin(t), +r]).sort((a, c) => a[0] - c[0]);
    const c = new Float64Array(hi - lo + 2); let acc = 0;
    for (let m = lo; m <= hi; m++) { c[m - lo] = acc; let r = 0; for (const [t0, rr] of rows) if (t0 <= m) r = rr; acc += r / 60; }
    c[hi - lo + 1] = acc; cum[dir] = c;
  }
  const C = (dir, m) => cum[dir][Math.max(0, Math.min(hi - lo + 1, Math.round(m) - lo))];
  // times each station is served, per direction, and what each train picks up there
  const served = { NB: Array.from({ length: n }, () => []), SB: Array.from({ length: n }, () => []) };
  v.trips.forEach((t) => t.stops.forEach(([si, m]) => served[t.dir][si].push(m)));
  for (const d of ["NB", "SB"]) served[d].forEach((a) => a.sort((x, y) => x - y));
  const load = new Map();
  v.trips.forEach((t) => {
    const after = []; const boarded = [];
    t.stops.forEach(([si, m], k) => {
      const list = served[t.dir][si], prev = list[list.indexOf(m) - 1];
      boarded.push(share[t.dir][si] * (C(t.dir, m) - C(t.dir, prev === undefined ? lo : prev)));
      let on = 0;
      for (let j = 0; j <= k; j++) { const sj = t.stops[j][0], a0 = ahead[t.dir][sj]; on += a0 ? boarded[j] * (ahead[t.dir][si] / a0) : 0; }
      after.push(on);
    });
    load.set(t.key, after);
  });
  const waitingAt = (dir, si, m) => {
    const list = served[dir][si]; let last = lo;
    for (const x of list) { if (x <= m) last = x; else break; }
    return { riders: share[dir][si] * (C(dir, m) - C(dir, last)), since: list.length && list[0] <= m ? m - last : null };
  };
  const totals = (m) => {
    let waiting = 0, onboard = 0, running = 0;
    for (let i = 0; i < n; i++) waiting += waitingAt("NB", i, m).riders + waitingAt("SB", i, m).riders;
    v.trips.forEach((t) => { if (t.dep <= m && m < t.arr) { running++; onboard += loadNow(t, m); } });
    return { waiting, onboard, running };
  };
  const loadNow = (t, m) => { const a = load.get(t.key); let k = -1; for (let j = 0; j < t.stops.length; j++) if (t.stops[j][1] <= m) k = j; return k < 0 ? 0 : a[k]; };
  return (v._flow = { lo, hi, share, waitingAt, totals, loadNow, hasBoardings: b.some((x) => x > 0) });
}

/* ================= map geometry ================= */
function buildGeo(v) {
  if (v._geo) return v._geo;
  const g = v.geo; if (!g) return null;
  const W = 560, pad = 30, room = 110, lat0 = 40.08, kx = Math.cos((lat0 * Math.PI) / 180);   // room: space for station names on the right
  const lats = g.shape.map((p) => p[0]), lons = g.shape.map((p) => p[1]);
  const x0 = Math.min(...lons) * kx, x1 = Math.max(...lons) * kx, y0 = Math.min(...lats), y1 = Math.max(...lats);
  const sc = (W - 2 * pad - room) / (x1 - x0), H = Math.round(2 * pad + (y1 - y0) * sc + 14);
  const P = (lat, lon) => [pad + (lon * kx - x0) * sc, H - pad - 14 - (lat - y0) * sc];
  const pts = g.shape.map(([la, lo, mi]) => [...P(la, lo), mi]);
  const off = g.stations.reduce((a, s, i) => a + (s.shape_mi - v.stations[i].mp), 0) / g.stations.length;   // milepost → distance along the shape
  const at = (mp) => {
    const mi = Math.max(pts[0][2], Math.min(pts[pts.length - 1][2], mp + off)); let a = 0, c = pts.length - 1;
    while (c - a > 1) { const h = (a + c) >> 1; pts[h][2] <= mi ? (a = h) : (c = h); }
    const f = (mi - pts[a][2]) / ((pts[c][2] - pts[a][2]) || 1); return [pts[a][0] + f * (pts[c][0] - pts[a][0]), pts[a][1] + f * (pts[c][1] - pts[a][1])];
  };
  const seg = (m0, m1) => { const out = [at(m0)]; pts.forEach((p) => { if (p[2] > m0 + off && p[2] < m1 + off) out.push(p); }); out.push(at(m1)); return out.map((p) => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" "); };
  const st = g.stations.map((s, i) => ({ i, name: v.stations[i].name, xy: at(v.stations[i].mp), b: s.weekday_boardings || 0 }));
  // label the busiest stations first and skip any label that would collide
  const placed = []; st.slice().sort((a, c) => c.b - a.b).forEach((s) => { const [x, y] = s.xy; if (!placed.some((q) => Math.abs(q[1] - y) < 12 && Math.abs(q[0] - x) < 78)) { placed.push([x, y]); s.label = true; } });
  let base = `<polyline points="${pts.map((p) => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" ")}" fill="none" stroke="#9aa3af" stroke-width="2" stroke-linecap="round"/>`;
  v.passing.forEach((p) => { base += `<polyline points="${seg(p.from_mp, p.to_mp)}" fill="none" stroke="#1f3a5f" stroke-width="5" stroke-linecap="round" data-tip="${esc(p.name)}: trains can pass here"/>`; });
  st.forEach((s) => { base += `<circle cx="${s.xy[0].toFixed(1)}" cy="${s.xy[1].toFixed(1)}" r="3" fill="#fff" stroke="#1f3a5f" stroke-width="1.5"/>` + (s.label ? `<text class="stn" x="${(s.xy[0] + 9).toFixed(1)}" y="${(s.xy[1] + 13).toFixed(1)}">${esc(s.name)}</text>` : ""); });
  return (v._geo = { W, H, at, st, base });
}
function tripPosition(v, t, m) {
  for (let j = 0; j < t.stops.length - 1; j++) {
    const [s0, m0] = t.stops[j], [s1, m1] = t.stops[j + 1];
    if (m0 <= m && m <= m1) { const f = m1 > m0 ? (m - m0) / (m1 - m0) : 0, a = v.stations[s0].mp, c = v.stations[s1].mp; return { mp: a + f * (c - a), next: f >= 1 ? s1 : s1, nextAt: m1 }; }
  }
  return null;
}
function drawMap(v, m, title, wide) {
  const G = buildGeo(v), F = buildFlow(v);
  if (!G) return `<div class="mapbox"><h3>${esc(title)}</h3><p class="muted">Map data (data/stations_geo.json) is missing from the data folder.</p></div>`;
  const tot = F.totals(m); let dyn = "";
  G.st.forEach((s) => {
    const a = F.waitingAt("NB", s.i, m), c = F.waitingAt("SB", s.i, m), w = a.riders + c.riders, r = Math.sqrt(w) * 2.6;
    const tip = `${s.name}: ${Math.round(w)} waiting (${Math.round(a.riders)} northbound, ${Math.round(c.riders)} southbound)` + (a.since != null || c.since != null ? ` · last train ${Math.min(a.since ?? 1e9, c.since ?? 1e9)} min ago` : " · no train yet");
    dyn += `<circle cx="${s.xy[0].toFixed(1)}" cy="${s.xy[1].toFixed(1)}" r="${Math.max(6, r).toFixed(1)}" fill="${w >= 0.5 ? "rgba(91,100,112,.26)" : "transparent"}" stroke="${w >= 0.5 ? "#5b6470" : "none"}" stroke-width="1" data-tip="${esc(tip)}"/>`;
    if (w >= 10) dyn += `<text class="cnt" x="${(s.xy[0] - Math.max(6, r) - 3).toFixed(1)}" y="${(s.xy[1] + 4).toFixed(1)}" text-anchor="end" pointer-events="none">${Math.round(w)}</text>`;
  });
  v.trips.forEach((t) => {
    if (!(t.dep <= m && m <= t.arr)) return; const p = tripPosition(v, t, m); if (!p) return;
    const [x, y] = G.at(p.mp), on = F.loadNow(t, m), r = 6 + Math.sqrt(on) * 0.55, col = t.dir === "NB" ? "#257de0" : "#f47230";
    dyn += `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r.toFixed(1)}" fill="${col}" stroke="#fff" stroke-width="2" data-tip="${esc(`${t.dir} train ${t.train} · LRV ${t.car} · ${Math.round(on)} on board · next stop ${v.stations[p.next].name} ${hhmm(p.nextAt)}`)}"/>` +
      (r >= 9 ? `<text x="${x.toFixed(1)}" y="${(y + 3.5).toFixed(1)}" text-anchor="middle" pointer-events="none" style="fill:#fff;font-size:10px;font-weight:700">${Math.round(on)}</text>` : "");
  });
  const stat = (lab, val) => `<div><div class="lab">${lab}</div><div class="val">${val}</div></div>`;
  return `<div class="mapbox"><h3>${esc(title)}</h3><div class="mapstats">${stat("Trains running", tot.running)}${stat("Riders on board", Math.round(tot.onboard))}${stat("Riders waiting", Math.round(tot.waiting))}${stat("Vehicles in plan", v.metrics.cars_needed)}</div>
    <svg class="mapsvg" viewBox="0 0 ${G.W} ${G.H}" width="${wide ? 780 : G.W}" role="img" aria-label="Map of the River LINE with trains and waiting riders at ${hhmm(m)}">${G.base}${dyn}</svg></div>`;
}

/* ================= map tab ================= */
const MAP = { t: 480, playing: false, last: 0, side: false, raf: 0 };
async function renderMap(full) {
  const v = S.view; if (!v || !$("tab-map").classList.contains("on")) return;
  const F = buildFlow(v); let cmp = null;
  $("mpCmpName").textContent = S.compare; $("mpSide").disabled = S.compare === S.name;
  if (MAP.side && S.compare !== S.name) { try { cmp = await getView(S.compare); } catch (e) { cmp = null; } }
  const lo = Math.min(F.lo, cmp ? buildFlow(cmp).lo : F.lo), hi = Math.max(F.hi, cmp ? buildFlow(cmp).hi : F.hi);
  const sl = $("mpTime"); sl.min = lo; sl.max = hi; MAP.t = Math.max(lo, Math.min(hi, MAP.t)); sl.value = Math.round(MAP.t);
  $("mpClock").textContent = hhmm(Math.floor(MAP.t));
  $("mpMaps").className = "maps" + (cmp ? " two" : "");
  $("mpMaps").innerHTML = drawMap(v, MAP.t, v.name, !cmp) + (cmp ? drawMap(cmp, MAP.t, cmp.name, false) : "");
  if (full !== false || MAP.chartKey !== v.name + "|" + (cmp ? cmp.name : "")) { waitChart(v, cmp, lo, hi); MAP.chartKey = v.name + "|" + (cmp ? cmp.name : ""); }
  const cur = document.getElementById("mpCursor"); if (cur && MAP.cx) { const x = MAP.cx(MAP.t); cur.setAttribute("x1", x); cur.setAttribute("x2", x); }
  $("mpNote").textContent = F.hasBoardings
    ? "Illustrative. The demand profile (riders per hour by direction) is split between stations by 2024 average weekday boardings, and destinations are assumed proportional to boardings at the stations ahead. A platform's count returns to zero when a train in that direction calls. Riders who arrive after the last train stay waiting."
    : "No station boardings found, so riders cannot be placed at stations.";
}
function waitChart(v, cmp, lo, hi) {
  const W = 1100, H = 190, L = 44, R = 12, T = 10, B = 26, step = 3, series = [[v, "#257de0"]].concat(cmp ? [[cmp, "#f47230"]] : []);
  const data = series.map(([s]) => { const F = buildFlow(s), a = []; for (let m = lo; m <= hi; m += step) a.push([m, F.totals(m).waiting]); return a; });
  const top = Math.max(20, Math.ceil(Math.max(...data.flat().map((p) => p[1])) / 20) * 20), x = (m) => L + ((m - lo) / (hi - lo)) * (W - L - R), y = (w) => T + (H - T - B) * (1 - w / top);
  MAP.cx = x; let g = "";
  for (let k = 0; k <= 4; k++) { const w = (top * k) / 4; g += `<line x1="${L}" x2="${W - R}" y1="${y(w)}" y2="${y(w)}" stroke="#eceff3"/><text x="${L - 6}" y="${y(w) + 4}" text-anchor="end">${Math.round(w)}</text>`; }
  for (let m = Math.ceil(lo / 60) * 60; m <= hi; m += 60) g += `<text x="${x(m)}" y="${H - 8}" text-anchor="middle">${hhmm(m)}</text>`;
  data.forEach((a, i) => { g += `<polyline points="${a.map((p) => x(p[0]).toFixed(1) + "," + y(p[1]).toFixed(1)).join(" ")}" fill="none" stroke="${series[i][1]}" stroke-width="2" stroke-linejoin="round"/>`; });
  for (let m = lo; m < hi; m += 15) { const tip = hhmm(m) + " · " + series.map(([s], i) => `${s.name}: ${Math.round(data[i][Math.round((m - lo) / step)][1])} waiting`).join(" · "); g += `<rect x="${x(m)}" y="${T}" width="${x(m + 15) - x(m)}" height="${H - T - B}" fill="transparent" data-tip="${esc(tip)}" data-min="${m}" style="cursor:pointer"/>`; }
  g += `<line id="mpCursor" x1="${x(MAP.t)}" x2="${x(MAP.t)}" y1="${T}" y2="${H - B}" stroke="#191919" stroke-width="1.5" pointer-events="none"/>`;
  const mean = data.map((a) => a.reduce((s, p) => s + p[1], 0) / a.length);
  $("mpWaitChart").innerHTML = `<div class="legend">${series.map(([s, c], i) => `<span><i style="background:${c}"></i>${esc(s.name)} · average ${Math.round(mean[i])} waiting</span>`).join("")}<span>Click the chart to jump to a time.</span></div><svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Riders waiting through the day">${g}</svg>`;
}
function mapFrame(now) {
  if (!MAP.playing) return;
  const dt = Math.min(0.25, (now - MAP.last) / 1000); MAP.last = now;
  MAP.t += dt * Number($("mpSpeed").value);
  if (MAP.t >= Number($("mpTime").max)) { MAP.t = Number($("mpTime").max); mapPlay(false); }
  renderMap(false); MAP.raf = requestAnimationFrame(mapFrame);
}
function mapPlay(on) {
  MAP.playing = on; $("mpPlay").textContent = on ? "Pause" : "Play";
  if (on) { if (MAP.t >= Number($("mpTime").max) - 1) MAP.t = Number($("mpTime").min); MAP.last = performance.now(); MAP.raf = requestAnimationFrame(mapFrame); } else cancelAnimationFrame(MAP.raf);
}

/* ================= compare tab ================= */
function diffTrips(a, b) {
  /* a = the schedule being viewed, b = the one it is compared with. Per direction:
     same minute = unchanged; otherwise pair the nearest departures within 10 minutes = retimed;
     what is left exists in only one of the two. */
  const out = []; const annulled = new Set((a.parent === b.name ? a.annulled_trips : []).map((t) => t.dir + t.dep));
  for (const d of ["NB", "SB"]) {
    const A = a.trips.filter((t) => t.dir === d), B = b.trips.filter((t) => t.dir === d), usedA = new Set(), usedB = new Set();
    B.forEach((tb) => { const ta = A.find((x) => x.dep === tb.dep); if (ta) { usedA.add(ta); usedB.add(tb); out.push({ dir: d, status: "Unchanged", a: ta, b: tb, shift: 0 }); } });
    const pairs = []; B.forEach((tb) => { if (!usedB.has(tb) && !annulled.has(d + tb.dep)) A.forEach((ta) => { if (!usedA.has(ta) && Math.abs(ta.dep - tb.dep) <= 10) pairs.push([Math.abs(ta.dep - tb.dep), ta, tb]); }); });
    pairs.sort((p, q) => p[0] - q[0]).forEach(([, ta, tb]) => { if (!usedA.has(ta) && !usedB.has(tb)) { usedA.add(ta); usedB.add(tb); out.push({ dir: d, status: "Retimed", a: ta, b: tb, shift: ta.dep - tb.dep }); } });
    B.forEach((tb) => { if (!usedB.has(tb)) out.push({ dir: d, status: annulled.has(d + tb.dep) ? "Annulled" : "Removed", b: tb }); });
    A.forEach((ta) => { if (!usedA.has(ta)) out.push({ dir: d, status: "Added", a: ta }); });
  }
  return out.sort((p, q) => (p.dir < q.dir ? -1 : p.dir > q.dir ? 1 : (p.b || p.a).dep - (q.b || q.a).dep));
}
const DIFF_STYLE = { Unchanged: ["#c5cad2", ""], Retimed: ["#257de0", ""], Added: ["#0a7a2f", ""], Annulled: ["#b3261e", "6 4"], Removed: ["#8a5a00", "6 4"] };
async function renderCompare() {
  const body = $("cmpBody"); if (!$("tab-compare").classList.contains("on")) return;
  const a = S.view, ra = row(S.name), rb = row(S.compare); if (!a || !ra) return;
  if (S.compare === S.name || !rb) { body.innerHTML = `<div class="card"><h2>Compare</h2><p class="muted">Choose a different schedule under “Compare with” at the top.</p></div>`; return; }
  let b; try { b = await getView(S.compare); } catch (e) { body.innerHTML = `<div class="card"><p class="muted">${esc(e.message)}</p></div>`; return; }
  if (a !== S.view) return;                                  // the user moved on while loading
  const diff = diffTrips(a, b), n = (s) => diff.filter((x) => x.status === s).length, related = a.parent === b.name;
  const M = [["Full-line trips", "trips", "high"], ["Trips northbound", "trips_nb", "high"], ["Trips southbound", "trips_sb", "high"], ["Vehicles required", "fleet", "low"], ["Mean rider wait (min)", "wait", "low"], ["Longest gap (min)", "max_gap", "low"], ["Mean headway, AM peak (min)", "am", "low"], ["Mean headway, midday (min)", "midday", "low"], ["Mean headway, PM peak (min)", "pm", "low"], ["Single-track conflicts", "conflicts", "low"], ["Validation exceptions", "issues", "low"]];
  const mrows = M.map(([lab, k, good]) => { const x = ra[k], y = rb[k], d = x != null && y != null ? Math.round((x - y) * 100) / 100 : null; const cls = !d ? "" : (d < 0) === (good === "low") ? "better" : "worse"; return `<tr><td>${lab}</td><td class="num">${x ?? "–"}</td><td class="num">${y ?? "–"}</td><td class="num ${cls}">${d == null ? "" : (d > 0 ? "+" : "") + d}</td></tr>`; }).join("");
  const head = related
    ? `<strong>${esc(a.name)}</strong> was replanned from <strong>${esc(b.name)}</strong>${a.reason ? ` (${esc(a.reason)})` : ""}. Trips before ${hhmm(a.frozen_before)} were kept as they were.`
    : `<strong>${esc(a.name)}</strong> compared with <strong>${esc(b.name)}</strong>. Trips are matched by direction and departure time.`;
  const changed = diff.filter((x) => x.status !== "Unchanged");
  const pill = { Annulled: "bad", Removed: "warn", Retimed: "", Added: "ok" };
  body.innerHTML = `<div class="card"><h2>What changed</h2><p>${head}</p>
      <div class="kpis" style="grid-template-columns:repeat(5,1fr);margin-bottom:0">${[["Unchanged", "kept at the same minute"], ["Retimed", "moved by up to 10 min"], ["Annulled", "cancelled by you"], ["Removed", related ? "dropped by the replan" : "only in " + b.name], ["Added", related ? "new in the replan" : "only in " + a.name]].map(([s, note]) => `<div class="kpi"><div class="lab">${s}</div><div class="val">${n(s)}</div><div class="delta">${esc(note)}</div></div>`).join("")}</div></div>
    <div class="grid2"><div class="card"><h2>Measures</h2><table class="data"><tr><th></th><th class="num">${esc(a.name)}</th><th class="num">${esc(b.name)}</th><th class="num">Difference</th></tr>${mrows}</table><p class="muted small">Green is better, red is worse. Mean wait is a model estimate from the demand profile.</p></div>
      <div class="card"><h2>Gap to the next train through the day <span class="unit">minutes</span></h2><div class="toolbar" style="margin-top:0"><label>Direction <select id="cmpDir"><option ${S.cmpDir !== "SB" ? "selected" : ""}>NB</option><option ${S.cmpDir === "SB" ? "selected" : ""}>SB</option></select></label></div><div id="cmpGap"></div></div></div>
    <div class="card"><h2>Trains that differ <span class="unit">time–distance chart; grey trains are identical in both</span></h2><div id="cmpChart"></div></div>
    <div class="card"><h2>List of changes <span class="unit">${changed.length} of ${diff.length} trips</span></h2>${changed.length ? `<div class="scroll tall"><table class="data"><tr><th>Direction</th><th>In ${esc(b.name)}</th><th>In ${esc(a.name)}</th><th class="num">Shift (min)</th><th>Change</th></tr>${changed.map((x) => `<tr><td><span class="dot ${x.dir}"></span>${x.dir}</td><td>${x.b ? hhmm(x.b.dep) : "–"}</td><td>${x.a ? hhmm(x.a.dep) : "–"}</td><td class="num">${x.status === "Retimed" ? (x.shift > 0 ? "+" : "") + x.shift : ""}</td><td><span class="pill ${pill[x.status]}">${x.status}</span></td></tr>`).join("")}</table></div>` : `<p class="muted">The two schedules have the same departures.</p>`}</div>`;
  gapChart(a, b); diffChart(a, b, diff);
  $("cmpDir").onchange = (e) => { S.cmpDir = e.target.value; gapChart(a, b); };
}
function gapChart(a, b) {
  const d = S.cmpDir === "SB" ? "SB" : "NB", series = [[a, "#257de0"], [b, "#f47230"]], W = 560, H = 270, L = 38, R = 22, T = 12, B = 26;
  const pts = series.map(([s]) => s.gaps.filter((g) => g.dir === d).map((g) => [g.from, g.gap]));
  const all = pts.flat(); if (!all.length) { $("cmpGap").innerHTML = `<p class="muted">No departures.</p>`; return; }
  const lo = Math.floor(Math.min(...all.map((p) => p[0])) / 60) * 60, hi = Math.ceil(Math.max(...all.map((p) => p[0])) / 60) * 60, top = Math.ceil(Math.max(...all.map((p) => p[1])) / 10) * 10;
  const x = (m) => L + ((m - lo) / (hi - lo)) * (W - L - R), y = (v) => T + (H - T - B) * (1 - v / top); let g = "";
  for (let t = 0; t <= top; t += 10) g += `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" stroke="#eceff3"/><text x="${L - 6}" y="${y(t) + 4}" text-anchor="end">${t}</text>`;
  for (let m = lo; m <= hi; m += 120) g += `<text x="${x(m)}" y="${H - 8}" text-anchor="middle">${hhmm(m)}</text>`;
  pts.forEach((p, i) => {
    let path = ""; p.forEach(([m, gap], k) => { const nx = k + 1 < p.length ? p[k + 1][0] : m + gap; path += `${k ? "L" : "M"}${x(m).toFixed(1)},${y(gap).toFixed(1)}L${x(Math.min(nx, hi)).toFixed(1)},${y(gap).toFixed(1)}`; });
    g += `<path d="${path}" fill="none" stroke="${series[i][1]}" stroke-width="2" stroke-linejoin="round"/>`;
    p.forEach(([m, gap]) => { g += `<circle cx="${x(m).toFixed(1)}" cy="${y(gap).toFixed(1)}" r="7" fill="transparent" data-tip="${esc(`${series[i][0].name} · ${d} ${hhmm(m)}: next train in ${gap} min`)}"/>`; });
  });
  $("cmpGap").innerHTML = `<div class="legend">${series.map(([s, c]) => `<span><i style="background:${c}"></i>${esc(s.name)}</span>`).join("")}</div><svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Gap to next train">${g}<line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="#b9c0cb"/></svg>`;
}
function diffChart(a, b, diff) {
  const lo = Math.floor(Math.min(...[a, b].flatMap((s) => s.trips.map((t) => t.dep))) / 60) * 60, hi = Math.ceil(Math.max(...[a, b].flatMap((s) => s.trips.map((t) => t.arr))) / 60) * 60;
  const L = 138, R = 16, T = 26, B = 14, H = 560, pxh = 68, W = L + R + ((hi - lo) / 60) * pxh, mps = a.stations.map((s) => s.mp), m0 = Math.min(...mps), m1 = Math.max(...mps);
  const x = (m) => L + ((m - lo) / 60) * pxh, y = (mp) => T + (H - T - B) * (1 - (mp - m0) / (m1 - m0)); let g = "", lastY = 1e9;
  a.passing.forEach((p) => { const ya = y(Math.min(p.to_mp, m1)), yb = y(Math.max(p.from_mp, m0)); g += `<rect x="${L}" y="${ya}" width="${W - L - R}" height="${Math.max(1.5, yb - ya)}" fill="#f3f6fa"/>`; });
  for (let m = lo; m <= hi; m += 60) g += `<line x1="${x(m)}" x2="${x(m)}" y1="${T}" y2="${H - B}" stroke="#e3e7ed"/><text x="${x(m)}" y="${T - 9}" text-anchor="middle">${hhmm(m)}</text>`;
  a.stations.slice().sort((p, q) => p.mp - q.mp).forEach((s) => { const yy = y(s.mp); if (lastY - yy >= 13) { g += `<text class="lab" x="${L - 8}" y="${yy + 4}" text-anchor="end">${esc(s.name)}</text>`; lastY = yy; } });
  if (a.parent === b.name && a.frozen_before > lo) g += `<line x1="${x(a.frozen_before)}" x2="${x(a.frozen_before)}" y1="${T}" y2="${H - B}" stroke="#191919" stroke-dasharray="3 3"/><text class="lab" x="${x(a.frozen_before) + 5}" y="${H - B - 4}">replanned from ${hhmm(a.frozen_before)}</text>`;
  const line = (t, col, dash, w, tip) => `<polyline class="trip" points="${t.stops.map(([si, m]) => x(m).toFixed(1) + "," + y(a.stations[si].mp).toFixed(1)).join(" ")}" stroke="${col}" ${dash ? `stroke-dasharray="${dash}"` : ""} style="stroke-width:${w}" data-tip="${esc(tip)}"/>`;
  const order = ["Unchanged", "Removed", "Annulled", "Retimed", "Added"];
  diff.slice().sort((p, q) => order.indexOf(p.status) - order.indexOf(q.status)).forEach((d) => {
    const [col, dash] = DIFF_STYLE[d.status];
    if (d.status === "Unchanged") g += line(d.a, col, "", 1.1, `${d.dir} ${hhmm(d.a.dep)} · unchanged`);
    else if (d.status === "Retimed") g += line(d.b, "#8b93a0", "3 4", 1.2, `${d.dir} was ${hhmm(d.b.dep)} in ${b.name}`) + line(d.a, col, "", 2, `${d.dir} ${hhmm(d.b.dep)} → ${hhmm(d.a.dep)} (${d.shift > 0 ? "+" : ""}${d.shift} min)`);
    else if (d.status === "Added") g += line(d.a, col, "", 2, `${d.dir} ${hhmm(d.a.dep)} · only in ${a.name}`);
    else g += line(d.b, col, dash, 2, `${d.dir} ${hhmm(d.b.dep)} · ${d.status.toLowerCase()}`);
  });
  const sw = (col, dash, lab) => `<span><i class="sw ${dash ? "dash" : ""}" style="border-top-color:${col};background:none;width:22px;height:0;border-radius:0"></i>${lab}</span>`;
  $("cmpChart").innerHTML = `<div class="legend">${sw("#c5cad2", 0, "Unchanged")}${sw("#257de0", 0, "Retimed (new time)")}${sw("#8b93a0", 1, "Retimed (old time)")}${sw("#b3261e", 1, "Annulled")}${sw("#8a5a00", 1, "Removed")}${sw("#0a7a2f", 0, "Added")}</div><div class="chartscroll"><svg width="${W}" height="${H}" role="img" aria-label="Time-distance chart of differences">${g}</svg></div>`;
}

function initViews() {
  $("mpPlay").onclick = () => mapPlay(!MAP.playing);
  $("mpTime").oninput = (e) => { MAP.t = Number(e.target.value); renderMap(false); };
  $("mpSide").onchange = (e) => { MAP.side = e.target.checked; renderMap(true); };
  $("mpWaitChart").addEventListener("click", (e) => { const m = e.target.dataset && e.target.dataset.min; if (m) { MAP.t = Number(m); renderMap(false); } });
}
