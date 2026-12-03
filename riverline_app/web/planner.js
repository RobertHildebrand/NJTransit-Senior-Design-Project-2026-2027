"use strict";
/* Planner: retime trains by hand, see the cost and every broken rule at once, and ask a heuristic or
   the optimiser for a proposal that respects what you froze or bounded. Uses app.js helpers at call time. */
const PL = { base: null, plan: null, sel: null, ev: null, zoom: 2, proposal: null, show: "draft", run: null, history: [], seq: 0, evalTimer: 0, drag: null };

function plNew(v) {
  PL.base = v.name; PL.sel = null; PL.proposal = null; PL.show = "draft"; PL.history = []; PL.ev = null;
  PL.plan = { base: v.name, slack: 10, may_drop: false, scope: "near", removed: [],
    trips: v.trips.map((t) => ({ id: ++PL.seq, dir: t.dir === "NB" ? "N" : "S", dep: t.dep, orig: t.dep, frozen: false, lo: null, hi: null, train: t.train, car: t.car })) };
  $("plName").value = stamp("draft");
}
function plSettings() { PL.plan.slack = Math.max(1, Number($("plSlack").value || 10)); PL.plan.scope = $("plScope").value; PL.plan.may_drop = $("plDrop").checked; }
function plPush() { PL.history.push(JSON.stringify(PL.plan)); if (PL.history.length > 60) PL.history.shift(); }
const plTrip = (id) => PL.plan.trips.find((t) => t.id === id);
const plName = (t) => `${t.dir === "N" ? "NB" : "SB"} ${hhmm(t.dep)}`;

async function renderPlanner() {
  if (window.RL_LIBRARY || !S.view || !$("tab-planner").classList.contains("on")) return;
  if (PL.base !== S.name) plNew(S.view);
  $("plTitle").textContent = "Draft based on " + PL.base;
  plDraw(); plPanel(); await plEvaluate();
}
async function plEvaluate() {
  plSettings();
  try { PL.ev = await api("/api/plan/evaluate", { plan: PL.plan }); } catch (e) { fail(e); return; }
  plDraw(); plScore(); plIssues();
}
function plEvalSoon() { clearTimeout(PL.evalTimer); PL.evalTimer = setTimeout(plEvaluate, 90); }

/* ---------------- chart ---------------- */
function plGeom() {
  const v = S.view, all = PL.plan.trips.map((t) => t.dep).concat(PL.proposal ? PL.proposal.plan.trips.map((t) => t.dep) : []);
  const lo = Math.floor(Math.min(toMin(v.inputs.service.window_start), ...all) / 60) * 60, hi = Math.ceil((Math.max(...all) + 70) / 60) * 60;
  const L = 132, R = 16, T = 46, B = 30, H = 600, pxh = 62 * PL.zoom, W = L + R + ((hi - lo) / 60) * pxh, mps = v.stations.map((s) => s.mp), m0 = Math.min(...mps), m1 = Math.max(...mps);
  return { v, lo, hi, L, R, T, B, H, W, pxh, x: (m) => L + ((m - lo) / 60) * pxh, y: (mp) => T + (H - T - B) * (1 - (mp - m0) / (m1 - m0)), m0, m1 };
}
function plDraw() {
  if (!PL.plan) return;
  const G = plGeom(), { v, x, y } = G, ev = PL.ev, prof = {}; let g = "";
  ["NB", "SB"].forEach((d) => { const like = v.trips.find((t) => t.dir === d); prof[d === "NB" ? "N" : "S"] = like.stops.map(([si, m]) => [v.stations[si].mp, m - like.dep]); });
  const path = (t, dep) => prof[t.dir].map(([mp, off]) => x(dep + off).toFixed(1) + "," + y(mp).toFixed(1)).join(" ");
  v.passing.forEach((p) => { const a = y(Math.min(p.to_mp, G.m1)), b = y(Math.max(p.from_mp, G.m0)); g += `<rect x="${G.L}" y="${a}" width="${G.W - G.L - G.R}" height="${Math.max(1.5, b - a)}" fill="#f1f5fa"/>`; });
  for (let m = G.lo; m <= G.hi; m += 60 / (PL.zoom >= 4 ? 4 : PL.zoom >= 2 ? 2 : 1)) g += `<line x1="${x(m)}" x2="${x(m)}" y1="${G.T}" y2="${G.H - G.B}" stroke="${m % 60 ? "#eef0f3" : "#dfe3ea"}"/>` + (m % 60 === 0 || PL.zoom >= 4 ? `<text x="${x(m)}" y="${G.T - 26}" text-anchor="middle">${hhmm(m)}</text>` : "");
  let lastY = 1e9; v.stations.slice().sort((a, b) => a.mp - b.mp).forEach((s) => { const yy = y(s.mp); if (lastY - yy >= 13) { g += `<text class="lab" x="${G.L - 8}" y="${yy + 4}" text-anchor="end">${esc(s.name)}</text>`; lastY = yy; } });
  // gap strips: SB departures along the top (Trenton), NB along the bottom (WEC)
  if (ev) {
    const maxc = Math.max(1, ...ev.gaps.map((q) => q.cost));
    ev.gaps.forEach((q) => { const yy = q.dir === "SB" ? G.T - 16 : G.H - G.B + 6, bad = q.state !== "ok";
      g += `<rect x="${x(q.from) + 1}" y="${yy}" width="${Math.max(1, x(q.to) - x(q.from) - 2)}" height="9" rx="2" fill="${bad ? "#b3261e" : "#257de0"}" fill-opacity="${bad ? 0.9 : 0.12 + 0.75 * (q.cost / maxc)}" data-tip="${esc(`${q.dir} ${hhmm(q.from)} → ${hhmm(q.to)}: ${q.gap} min gap, ${Math.round(q.cost)} rider-minutes of waiting` + (q.state === "long" ? " · too long" : q.state === "short" ? " · too short" : ""))}"/>`; });
    g += `<text x="${G.L - 8}" y="${G.T - 8}" text-anchor="end">SB gaps</text><text x="${G.L - 8}" y="${G.H - G.B + 15}" text-anchor="end">NB gaps</text>`;
    ev.issues.filter((i) => i.kind === "fleet" && i.span).forEach((i) => { g += `<rect x="${x(i.span[0])}" y="${G.T - 40}" width="${Math.max(2, x(i.span[1]) - x(i.span[0]))}" height="5" fill="#b3261e" data-tip="${esc(i.text)}"/>`; });
  }
  const held = new Set((ev ? ev.held : []).map(([d, t]) => d + t)), dim = PL.show === "proposal" && PL.proposal;
  const propDep = new Map(dim ? PL.proposal.plan.trips.map((t) => [t.id, t.dep]) : []), propChanged = new Set(dim ? PL.plan.trips.filter((t) => propDep.get(t.id) !== t.dep).map((t) => t.id) : []);
  PL.plan.trips.forEach((t) => {
    const sel = t.id === PL.sel, moved = t.orig != null && t.dep !== t.orig;
    if (moved) g += `<polyline class="ptrip" points="${path(t, t.orig)}" stroke="#8b93a0" stroke-dasharray="3 4" stroke-width="1" pointer-events="none"/>`;
    const col = t.frozen ? "#1f3a5f" : held.has(t.dir + t.dep) ? "#b9c0cb" : t.dir === "N" ? "#257de0" : "#f47230";
    g += `<polyline class="ptrip" points="${path(t, t.dep)}" stroke="${col}" stroke-width="${sel ? 4 : t.frozen ? 2.6 : 1.6}" opacity="${dim && propChanged.has(t.id) ? 0.25 : 1}" ${dim && propChanged.has(t.id) ? 'stroke-dasharray="3 3"' : ""} pointer-events="none"/>` +
      `<polyline class="ptrip hit" data-id="${t.id}" points="${path(t, t.dep)}" data-tip="${esc(`${plName(t)}` + (t.train ? ` · train ${t.train}` : "") + (moved ? ` · was ${hhmm(t.orig)}` : "") + (t.frozen ? " · frozen" : held.has(t.dir + t.dep) ? " · held" : ""))}"/>`;
    if (sel) { const lo = t.frozen ? t.dep : t.lo ?? t.dep - PL.plan.slack, hi = t.frozen ? t.dep : t.hi ?? t.dep + PL.plan.slack, yy = t.dir === "S" ? G.T - 4 : G.H - G.B + 18;
      g += `<line x1="${x(lo)}" x2="${x(hi)}" y1="${yy}" y2="${yy}" stroke="#191919" stroke-width="2"/><line x1="${x(lo)}" x2="${x(lo)}" y1="${yy - 4}" y2="${yy + 4}" stroke="#191919" stroke-width="2"/><line x1="${x(hi)}" x2="${x(hi)}" y1="${yy - 4}" y2="${yy + 4}" stroke="#191919" stroke-width="2"/>`; }
  });
  if (dim) { const cur = new Map(PL.plan.trips.map((t) => [t.id, t.dep]));          // only the trains the proposal would change
    PL.proposal.plan.trips.filter((t) => cur.get(t.id) !== t.dep).forEach((t) => { g += `<polyline class="ptrip" points="${path(t, t.dep)}" stroke="#0a7a2f" stroke-width="2.4" pointer-events="none"/>`; }); }
  if (ev && !dim) ev.issues.filter((i) => i.kind === "meet" && i.mp != null).forEach((i) => { g += `<circle cx="${x(i.minute)}" cy="${y(i.mp)}" r="7" fill="#b3261e" fill-opacity=".85" stroke="#fff" stroke-width="1.5" data-tip="${esc(i.text)}"/>`; });
  const box = $("plChart"), keep = box.scrollLeft;
  box.innerHTML = `<svg id="plSvg" width="${G.W}" height="${G.H}" role="img" aria-label="Draft timetable; drag a train to retime it">${g}</svg>`;
  box.scrollLeft = keep; PL.geom = G;
}
function plScrollTo(minute) { const G = PL.geom, box = $("plChart"); if (G) box.scrollLeft = Math.max(0, G.x(minute) - box.clientWidth / 2); }

/* ---------------- drag, click, keys ---------------- */
function plPointerDown(e) {
  const el = e.target.closest ? e.target.closest("[data-id]") : null;
  if (!el) { if (e.target.id === "plSvg" || e.target.tagName === "rect") { PL.sel = null; plDraw(); plPanel(); } return; }
  const t = plTrip(Number(el.dataset.id)); PL.sel = t.id; PL.show = "draft";
  PL.drag = { id: t.id, x0: e.clientX, dep0: t.dep, pushed: false }; $("plSvg").classList.add("dragging"); plDraw(); plPanel(); e.preventDefault();
}
function plPointerMove(e) {
  const d = PL.drag; if (!d) return; const t = plTrip(d.id), dep = d.dep0 + Math.round(((e.clientX - d.x0) / PL.geom.pxh) * 60);
  if (dep === t.dep || t.frozen) return;
  if (PL.plan.trips.some((o) => o !== t && o.dir === t.dir && o.dep === dep)) return;
  if (!d.pushed) { plPush(); d.pushed = true; }
  t.dep = dep; plDraw(); plPanel(); plEvalSoon();
}
function plPointerUp() { if (!PL.drag) return; PL.drag = null; const s = $("plSvg"); if (s) s.classList.remove("dragging"); plEvalSoon(); }
function plMove(t, delta) {
  if (!t || t.frozen) return; const dep = t.dep + delta;
  if (PL.plan.trips.some((o) => o !== t && o.dir === t.dir && o.dep === dep)) return;
  plPush(); t.dep = dep; plDraw(); plPanel(); plEvalSoon();
}

/* ---------------- side panels ---------------- */
function plScore() {
  const ev = PL.ev, b = row(PL.base); if (!ev) return;
  const m = ev.metrics || {}, w = m.avg_wait_per_rider_min, dw = w != null && b ? Math.round((w - b.wait) * 100) / 100 : null, kinds = { gap_long: "Gap too long", gap_short: "Too close", meet: "Single-track conflict", fleet: "Vehicles", blackout: "Blocked period", service: "Service hours", rule: "Rule", bound: "Your bounds" };
  const count = {}; ev.issues.forEach((i) => (count[i.kind] = (count[i.kind] || 0) + 1));
  const moved = PL.plan.trips.filter((t) => t.orig != null && t.dep !== t.orig).length;
  $("plScore").innerHTML = `<h2>This draft</h2><div class="plscore">
      <div><div class="muted small">Rules</div><div class="big" style="color:${ev.legal ? "var(--good)" : "var(--bad)"}">${ev.legal ? "All met" : ev.issues.length + " broken"}</div></div>
      <div><div class="muted small">Mean rider wait</div><div class="big">${w ?? "–"}<span class="unit">min</span></div><div class="small ${dw > 0 ? "worse" : dw < 0 ? "better" : "muted"}" style="${dw > 0 ? "color:var(--bad)" : dw < 0 ? "color:var(--good)" : ""}">${dw == null ? "" : (dw > 0 ? "+" : "") + dw + " vs " + esc(PL.base)}</div></div>
      <div><span class="muted">Trips</span> ${ev.trips.N} NB · ${ev.trips.S} SB</div><div><span class="muted">Vehicles needed</span> ${m.cars_needed ?? "–"}</div>
      <div><span class="muted">Trains moved</span> ${moved}</div><div><span class="muted">Waiting</span> ${ev.cost.toLocaleString()} rider-min</div></div>
    <div class="chips">${Object.entries(count).map(([k, n]) => `<span class="pill ${k === "bound" ? "warn" : "bad"}">${kinds[k] || k}: ${n}</span>`).join("") || `<span class="pill ok">No broken rules</span>`}</div>`;
}
function plIssues() {
  const ev = PL.ev; if (!ev) return;
  const blk = ev.blockers.map((b) => `<button class="issue block" data-at="${(b.at || [])[0] ?? ""}">${esc(b.text)}</button>`).join("");
  const iss = ev.issues.slice(0, 40).map((i) => `<button class="issue ${i.kind === "bound" ? "warn" : ""}" data-at="${i.minute ?? i.at[0] ?? ""}">${esc(i.text)}</button>`).join("");
  $("plIssues").innerHTML = `<h2>What is wrong ${ev.issues.length ? `<span class="unit">click to find it on the chart</span>` : ""}</h2>` +
    (blk ? `<p class="small" style="margin:0 0 6px"><strong>Cannot work as set up.</strong> No search will fix these; change a freeze or a bound:</p>${blk}` : "") +
    (iss || (blk ? "" : `<p class="muted small" style="margin:0">Nothing. Every rule holds.</p>`)) + (ev.issues.length > 40 ? `<p class="muted small">…and ${ev.issues.length - 40} more.</p>` : "");
}
function plPanel() {
  const t = plTrip(PL.sel), box = $("plTrip");
  if (!t) { box.innerHTML = `<h2>Selected train</h2><p class="muted small" style="margin:0">Click a train on the chart to move it, freeze it or give it bounds.</p>`; return; }
  const moved = t.orig != null && t.dep !== t.orig, hm = (x) => (x == null ? "" : hhmm(x));
  box.innerHTML = `<h2>${esc(plName(t))}${t.train ? ` <span class="unit">train ${esc(t.train)} · LRV ${esc(t.car)}</span>` : ""}</h2>
    <div class="nudge"><button data-nudge="-5">−5</button><button data-nudge="-1">−1</button><input id="plDep" type="text" class="hm" value="${hhmm(t.dep)}" maxlength="5" aria-label="Departure time" ${t.frozen ? "disabled" : ""}><button data-nudge="1">+1</button><button data-nudge="5">+5</button></div>
    <p class="small muted" style="margin:6px 0">${t.orig == null ? "Added train." : moved ? `Was ${hhmm(t.orig)} (${t.dep > t.orig ? "+" : ""}${t.dep - t.orig} min). <button class="link" data-act="reset">Put back</button>` : "At its original time."}</p>
    <label class="check"><input id="plFrozen" type="checkbox" ${t.frozen ? "checked" : ""}> Freeze at ${hhmm(t.dep)} <span class="muted small">(no search may move it)</span></label>
    <div class="form" style="grid-template-columns:1fr 1fr;gap:8px;margin:8px 0 6px"><label>Earliest <input id="plLo" type="text" class="hm" placeholder="${hhmm(t.dep - PL.plan.slack)}" value="${hm(t.lo)}" maxlength="5" ${t.frozen ? "disabled" : ""}></label><label>Latest <input id="plHi" type="text" class="hm" placeholder="${hhmm(t.dep + PL.plan.slack)}" value="${hm(t.hi)}" maxlength="5" ${t.frozen ? "disabled" : ""}></label></div>
    <button class="link" data-act="remove" style="color:var(--bad)">Remove this train</button>`;
}
const plTime = (s) => (/^\d{1,2}:\d{2}$/.test(String(s).trim()) ? toMin(s) : null);

/* ---------------- help: repair, optimise, proposal ---------------- */
function plPropose(res, how) {
  const box = $("plProposal"); box.hidden = false; setTimeout(() => box.scrollIntoView({ block: "nearest", behavior: "smooth" }), 50);
  if (!res.ok) {
    PL.proposal = null; PL.show = "draft";
    box.innerHTML = `<div class="propbox bad"><strong>${esc(how)}: no proposal.</strong> ${esc(res.error || "")}${(res.blockers || []).map((b) => `<div style="margin-top:4px">• ${esc(b.text)}</div>`).join("")}${res.status === "infeasible" ? `<div style="margin-top:4px">Try allowing the solver to drop trains, a wider ± movement, or unfreezing a train.</div>` : ""}</div>`;
    plDraw(); return;
  }
  PL.proposal = { plan: res.plan, ev: res.evaluation, how }; PL.show = "proposal";
  const cur = PL.ev, ev = res.evaluation, byId = new Map(PL.plan.trips.map((t) => [t.id, t])), changed = res.plan.trips.filter((t) => !byId.has(t.id) || byId.get(t.id).dep !== t.dep);
  const dropped = PL.plan.trips.length - res.plan.trips.filter((t) => byId.has(t.id)).length, dc = ev.cost - cur.cost, w = (ev.metrics || {}).avg_wait_per_rider_min;
  box.innerHTML = `<div class="propbox ${ev.legal ? "" : "bad"}"><strong>${esc(how)} proposes:</strong> ${ev.legal ? "all rules met" : ev.issues.length + " rules still broken"}, mean wait ${w ?? "–"} min
      (${dc > 0 ? "+" : ""}${Math.round(dc).toLocaleString()} rider-min vs your draft), ${changed.length} train${changed.length === 1 ? "" : "s"} retimed${dropped ? `, ${dropped} dropped` : ""}.
      ${res.status ? `<div class="muted small">${esc(res.status === "optimal" ? "Proven best within your freezes and bounds" : res.status)}${res.seconds ? ` · ${res.seconds} s` : ""}${res.in_play != null ? ` · ${res.in_play} trains were free to move` + (res.reach ? ` (within ${res.reach / 60} h of a change)` : " (whole day)") : ""}</div>` : ""}
      ${changed.length ? `<div class="scroll" style="max-height:150px;margin:8px 0;background:#fff"><table class="data"><tr><th>Train</th><th>Draft</th><th>Proposal</th><th class="num">Shift</th></tr>${changed.slice(0, 60).map((t) => { const o = byId.get(t.id); return `<tr><td>${t.dir === "N" ? "NB" : "SB"}</td><td>${o ? hhmm(o.dep) : "–"}</td><td>${hhmm(t.dep)}</td><td class="num">${o ? (t.dep > o.dep ? "+" : "") + (t.dep - o.dep) : "new"}</td></tr>`; }).join("")}</table></div>` : ""}
      <div class="toolbar" style="margin:6px 0 0"><button class="primary" data-prop="adopt">Adopt</button><button data-prop="toggle">Show my draft</button><button data-prop="discard">Discard</button></div></div>`;
  plDraw();
}
async function plRepair() {
  plSettings(); $("plRepair").disabled = true;
  try { plPropose(await api("/api/plan/repair", { plan: PL.plan, seconds: 3 }), "Quick repair"); } catch (e) { fail(e); }
  $("plRepair").disabled = false;
}
async function plOptimise() {
  plSettings();
  try {
    const r = await api("/api/plan/optimise", { plan: PL.plan, limit: Number($("plLimit").value) });
    PL.run = r.id; $("plProgress").hidden = false; $("plProposal").hidden = true; $("plOptimise").disabled = $("plRepair").disabled = true; $("plStop").disabled = false; $("plAdvice").textContent = "Setting up the model."; $("plProgChart").innerHTML = "";
    $("plProgress").scrollIntoView({ block: "nearest", behavior: "smooth" });
    plPoll();
  } catch (e) { fail(e); }
}
async function plPoll() {
  if (!PL.run) return;
  let s; try { s = await api("/api/plan/status?id=" + PL.run); } catch (e) { setTimeout(plPoll, 1000); return; }
  progressChart($("plProgChart"), s.points); $("plAdvice").textContent = s.advice.text; $("plAdvice").style.fontWeight = s.advice.state === "proving" || s.advice.state === "stalled" ? "600" : "400";
  if (s.running) { setTimeout(plPoll, 700); return; }
  PL.run = null; $("plOptimise").disabled = $("plRepair").disabled = false; $("plStop").disabled = true;
  if (!s.points.length) $("plProgress").hidden = true;
  plPropose(s.result, "Reoptimise");
}
/* best answer and proof bound against time: used by the planner and by the job banner */
function progressChart(el, pts) {
  const have = pts.filter((p) => p[1] != null || p[2] != null); if (!have.length) { el.innerHTML = ""; return; }
  const W = 340, H = 110, L = 52, R = 8, T = 8, B = 20, tmax = Math.max(2, pts[pts.length - 1][0]), vals = have.flatMap((p) => [p[1], p[2]]).filter((x) => x != null && x > 0);
  let lo = Math.min(...vals), hi = Math.max(...vals); const bests = have.map((p) => p[1]).filter((x) => x != null); if (bests.length) hi = Math.min(hi, Math.min(...bests) * 1.03 + 1); if (hi - lo < 1) { hi += 1; lo -= 1; }
  const x = (t) => L + (t / tmax) * (W - L - R), y = (v) => T + (H - T - B) * (1 - (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo));
  const line = (k, col, dash) => { const p = pts.filter((q) => q[k] != null); if (!p.length) return ""; let d = ""; p.forEach((q, i) => { d += `${i ? "L" : "M"}${x(q[0]).toFixed(1)},${y(q[k]).toFixed(1)}`; if (i + 1 < p.length) d += `L${x(p[i + 1][0]).toFixed(1)},${y(q[k]).toFixed(1)}`; }); d += `L${x(tmax).toFixed(1)},${y(p[p.length - 1][k]).toFixed(1)}`; return `<path d="${d}" fill="none" stroke="${col}" stroke-width="2" ${dash ? 'stroke-dasharray="4 3"' : ""}/>`; };
  el.innerHTML = `<div class="legend" style="margin:0 0 2px"><span><i class="sw" style="border-top-color:#257de0"></i>Best timetable found</span><span><i class="sw dash" style="border-top-color:#5b6470"></i>Best that could exist</span></div>
    <svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Solver progress"><text x="${L - 6}" y="${y(hi) + 4}" text-anchor="end">${Math.round(hi).toLocaleString()}</text><text x="${L - 6}" y="${y(lo) + 4}" text-anchor="end">${Math.round(lo).toLocaleString()}</text><line x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}" stroke="#b9c0cb"/><text x="${L}" y="${H - 5}">0 s</text><text x="${W - R}" y="${H - 5}" text-anchor="end">${Math.round(tmax)} s</text>${line(2, "#5b6470", true)}${line(1, "#257de0", false)}</svg>`;
}

function initPlanner() {
  if (window.RL_LIBRARY) { document.querySelector('.tabs button[data-tab="planner"]').hidden = true; return; }
  const chart = $("plChart");
  chart.addEventListener("pointerdown", plPointerDown); window.addEventListener("pointermove", plPointerMove); window.addEventListener("pointerup", plPointerUp);
  document.addEventListener("keydown", (e) => {
    if (!$("tab-planner").classList.contains("on") || PL.sel == null || /INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") { plMove(plTrip(PL.sel), (e.key === "ArrowLeft" ? -1 : 1) * (e.shiftKey ? 5 : 1)); e.preventDefault(); }
  });
  $("plZoom").onchange = (e) => { const t = plTrip(PL.sel); PL.zoom = Number(e.target.value); plDraw(); if (t) plScrollTo(t.dep); };
  $("plUndo").onclick = () => { const s = PL.history.pop(); if (s) { PL.plan = JSON.parse(s); plDraw(); plPanel(); plEvaluate(); } };
  $("plReset").onclick = () => { if (confirm("Throw away this draft and start again from " + PL.base + "?")) { plNew(S.view); $("plProposal").hidden = true; $("plProgress").hidden = true; renderPlanner(); } };
  ["plSlack", "plScope", "plDrop"].forEach((id) => $(id).addEventListener("change", plEvaluate));
  $("plTrip").addEventListener("click", (e) => {
    const t = plTrip(PL.sel), d = e.target.dataset; if (!t) return;
    if (d.nudge) plMove(t, Number(d.nudge));
    if (d.act === "reset") { plPush(); t.dep = t.orig; plDraw(); plPanel(); plEvaluate(); }
    if (d.act === "remove") { plPush(); PL.plan.removed.push(t.dep); PL.plan.trips = PL.plan.trips.filter((o) => o !== t); PL.sel = null; plDraw(); plPanel(); plEvaluate(); }
  });
  $("plTrip").addEventListener("change", (e) => {
    const t = plTrip(PL.sel); if (!t) return; plPush();
    if (e.target.id === "plFrozen") t.frozen = e.target.checked;
    if (e.target.id === "plDep") { const m = plTime(e.target.value); if (m != null && !PL.plan.trips.some((o) => o !== t && o.dir === t.dir && o.dep === m)) t.dep = m; }
    if (e.target.id === "plLo") t.lo = plTime(e.target.value);
    if (e.target.id === "plHi") t.hi = plTime(e.target.value);
    plDraw(); plPanel(); plEvaluate();
  });
  $("plIssues").addEventListener("click", (e) => { const at = e.target.dataset.at; if (!at) return; const m = Number(at), t = PL.plan.trips.slice().sort((a, b) => Math.abs(a.dep - m) - Math.abs(b.dep - m))[0]; PL.show = "draft"; plScrollTo(m); if (t && Math.abs(t.dep - m) <= 2) { PL.sel = t.id; plPanel(); } plDraw(); });
  $("plRepair").onclick = plRepair; $("plOptimise").onclick = plOptimise;
  $("plStop").onclick = async () => { if (PL.run) { $("plStop").disabled = true; $("plAdvice").textContent = "Stopping; keeping the best timetable found so far…"; try { await api("/api/stop", { id: PL.run }); } catch (e) { fail(e); } } };
  $("plProposal").addEventListener("click", (e) => {
    const a = e.target.dataset.prop; if (!a || !PL.proposal) return;
    if (a === "toggle") { PL.show = PL.show === "proposal" ? "draft" : "proposal"; e.target.textContent = PL.show === "proposal" ? "Show my draft" : "Show the proposal"; plDraw(); return; }
    if (a === "adopt") { plPush(); PL.plan = { ...PL.plan, trips: PL.proposal.plan.trips.map((t) => ({ ...t })) }; toast("Proposal adopted. Undo brings your draft back."); }
    PL.proposal = null; PL.show = "draft"; $("plProposal").hidden = true; plDraw(); plPanel(); plEvaluate();
  });
  $("plFreezeBtn").onclick = () => { const m = plTime($("plFreezeAt").value); if (m == null) return fail(new Error("Enter a time as HH:MM.")); plPush(); PL.plan.trips.forEach((t) => { if (t.dep < m) t.frozen = true; }); plDraw(); plPanel(); plEvaluate(); };
  $("plUnfreezeAll").onclick = () => { plPush(); PL.plan.trips.forEach((t) => (t.frozen = false)); plDraw(); plPanel(); plEvaluate(); };
  $("plSave").onclick = async () => {
    try {
      const r = await api("/api/plan/save", { plan: PL.plan, name: $("plName").value.trim(), reason: "Edited in the planner" });
      await refreshState(); S.compare = PL.base; await loadScenario(r.name); $("selCompare").value = S.compare; renderOverview(); showTab("compare");
      toast(r.issues ? `Saved ${r.name} with ${r.issues} rule exception(s) recorded.` : `Saved ${r.name}. All rules met.`);
    } catch (e) { fail(e); }
  };
}
