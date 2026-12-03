"use strict";
/* Library edition. When the page carries window.RL_LIBRARY (a set of timetables worked out in
   advance), the dashboard reads from it instead of asking a program on this computer. Nothing is
   solved here, so the page needs no install and can be opened from a folder, an email or a website. */
function libraryApi(path, body) {
  const L = window.RL_LIBRARY, url = new URL(path, "http://x/"), q = Object.fromEntries(url.searchParams);
  if (url.pathname === "/api/state") return Promise.resolve({ scenarios: L.summaries, jobs: [], running: null, log: "", home: "(built in)", version: L.version + " library", defaults: L.defaults });
  if (url.pathname === "/api/scenario") {
    const e = L.scenarios[q.name]; if (!e) return Promise.reject(new Error("That schedule is not in the library."));
    return Promise.resolve(libraryExpand(q.name, e));
  }
  return Promise.reject(new Error("Not available in the library edition: answers are built in and nothing is solved on this computer."));
}
function libraryExpand(name, e) {
  const L = window.RL_LIBRARY, sh = L.shared, DIRS = ["NB", "SB"], KEY = { NB: "N", SB: "S" }, STATUS = sh.statuses;
  const trips = e.trips.map(([di, dep, car, order, train]) => {
    const dir = DIRS[di];
    return { key: `${name}|${KEY[dir]}|${dep}`, dir, dep, arr: dep + sh.run_time[KEY[dir]], car, order, train, stops: sh.profile[KEY[dir]].map(([si, off]) => [si, dep + off]) };
  });
  const gaps = [];
  DIRS.forEach((dir) => { const t = trips.filter((x) => x.dir === dir).map((x) => x.dep).sort((a, b) => a - b); for (let i = 0; i + 1 < t.length; i++) gaps.push({ dir, from: t[i], to: t[i + 1], gap: t[i + 1] - t[i] }); });
  return { name, metrics: e.metrics, issues: e.issues, parent: e.parent, reason: e.reason, annulled: [], frozen_before: e.frozen_before, created: e.created, provenance: e.provenance,
    inputs: { ...e.inputs, demand: sh.demand }, stations: sh.stations, geo: sh.geo, passing: sh.passing, run_time: sh.run_time, request: e.request || {},
    annulled_trips: e.annulled_trips, trips, gaps, changes: e.changes.map(([di, o, n, s, st]) => ({ dir: DIRS[di], old: o, new: n, shift: s, status: STATUS[st] })) };
}
function initLibrary() {
  const L = window.RL_LIBRARY; if (!L) return;
  document.querySelectorAll('.tabs button[data-tab="replan"], .tabs button[data-tab="new"], .tabs button[data-tab="data"]').forEach((b) => (b.hidden = true));
  document.querySelector('.tabs button[data-tab="library"]').hidden = false;
  $("btnQuit").hidden = true; $("jobBanner").hidden = true;
  document.querySelector(".brand span").textContent = "Scheduler · library edition";
  $("libDir").onchange = renderLibrary;
  const open = async (e) => { const id = e.target.dataset.open; if (!id) return; try { S.compare = L.base; await loadScenario(id); $("selCompare").value = S.compare; renderOverview(); showTab("compare"); } catch (err) { fail(err); } };
  $("libTrips").addEventListener("click", open); $("libFleet").addEventListener("click", open);
}
function renderLibrary() {
  const L = window.RL_LIBRARY; if (!L) return;
  const base = L.summaries.find((s) => s.name === L.base), dir = $("libDir").value, fmt = (x) => (x == null ? "–" : x);
  const delta = (x, y) => { const d = Math.round((x - y) * 100) / 100; return d === 0 ? "0" : (d > 0 ? "+" : "") + d; };
  $("libNote").innerHTML = `Ready-made replans for <strong>${esc(L.base)}</strong> (${base.trips} trips, mean wait ${base.wait} min). ${L.cases.filter((c) => c.ok).length} cases, worked out in advance on ${esc(L.built.slice(0, 10))} and each checked against the full rule set. Pick one to see the new timetable, what changed, and the map.`;
  const rowsOf = (kind) => L.cases.filter((c) => c.kind === kind);
  $("libTrips").innerHTML = `<tr><th>Direction</th><th>Depart</th><th>Decided by</th><th class="num">Trips run</th><th class="num">Mean wait</th><th class="num">Retimed</th><th></th></tr>` + rowsOf("annul").filter((c) => !dir || c.dir === dir).map((c) => `<tr><td><span class="dot ${c.dir}"></span>${c.dir}</td><td>${hhmm(c.dep)}</td><td>${esc(c.effective)}</td>` + (c.ok ? `<td class="num">${c.trips}</td><td class="num">${c.wait} <span class="muted">(${delta(c.wait, base.wait)})</span></td><td class="num">${c.retimed}</td><td><button class="link" data-open="${esc(c.id)}">View replan</button></td>` : `<td colspan="4" class="muted">No legal replan found in the time allowed</td>`) + `</tr>`).join("");
  $("libFleet").innerHTML = `<tr><th>Vehicles</th><th>From</th><th>Until</th><th class="num">Trips run</th><th class="num">Mean wait</th><th class="num">Longest gap</th><th></th></tr>` + (rowsOf("fleet").map((c) => `<tr><td>${c.remaining}</td><td>${esc(c.from)}${c.actual && c.actual !== c.from ? ` <span class="muted">(takes effect ${esc(c.actual)})</span>` : ""}</td><td>${esc(c.to || "end of day")}</td>` + (c.ok ? `<td class="num">${c.trips}</td><td class="num">${c.wait} <span class="muted">(${delta(c.wait, base.wait)})</span></td><td class="num">${fmt(c.max_gap)}</td><td><button class="link" data-open="${esc(c.id)}">View replan</button></td>` : `<td colspan="4" class="muted">No legal replan found in the time allowed</td>`) + `</tr>`).join("") || `<tr><td colspan="7" class="muted">No fleet cases in this library.</td></tr>`);
}
