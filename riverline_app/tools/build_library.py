"""Build a library of ready-made replans for one base timetable.

    python tools/build_library.py                         # example library, HiGHS, a few minutes per core
    python tools/build_library.py --backend gurobi --jobs 8
    python tools/build_library.py --base optimized_8_LRV --out library.json

Cases:
  * every trip annulled on its own (decided one hour before it runs)
  * fewer vehicles from each hour, for two hours or for the rest of the day

Both use the app's repair MILP (app/replan.py). Fleet reductions longer than five hours (and all of
them with --splice) instead splice in the stored timetable for the smaller fleet, repair the joins by
local search, and polish with a small MILP: one MILP over such a long period is too slow on the free
solver. Every answer is validated
with the real model before it goes in the library; a case with no legal answer is recorded as such.
"""
import argparse, json, multiprocessing as mp, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from app import engine, exporter, fastplan, replan, workspace
from riverline.line import Line, hhmm, to_min


def cases(src, fleets, hours, small):
    cfg = src["config"]; lo = to_min(cfg["service"]["window_start"]); out = []
    trips = sorted((t, d) for d in "NS" for t in src["departures"][d])
    if small: trips = trips[10:14]; hours = hours[:2]; fleets = fleets[:1]
    for t, d in trips:
        eff = max(lo, (t - 60) // 30 * 30)
        if t <= eff: continue
        out.append({"id": f"annul_{d}{hhmm(t).replace(':', '')}", "kind": "annul", "label": f"{d}B {hhmm(t)} annulled",
                    "selected": [f"{src['name']}|{d}|{t}"],
                    "options": {"reason": f"{d}B {hhmm(t)} annulled", "effective_time": hhmm(eff), "remaining_vehicles": 0, "restore_time": "", "maximum_gap": 0, "blackout_minutes": 1, "effort": "quick"}})
    full = cfg["constraints"]["fleet"]["vehicles"]; hi = to_min(cfg["service"]["window_end"])
    for rem in fleets:
        if rem >= full: continue
        for h in hours:
            for dur in (120, None):
                end = h * 60 + dur if dur else None
                if end and end >= hi - 30: continue
                until = hhmm(end) if end else ""
                out.append({"id": f"fleet{rem}_{h:02d}00_{'2h' if dur else 'eod'}", "kind": "fleet", "label": f"{rem} vehicles from {h:02d}:00 " + (f"to {until}" if until else "to end of day"),
                            "selected": [], "fleet": {"remaining": rem, "from": f"{h:02d}:00", "to": until},
                            "options": {"reason": f"{rem} vehicles available from {h:02d}:00" + (f" to {until}" if until else ""), "effective_time": f"{h:02d}:00", "remaining_vehicles": rem, "restore_time": until, "maximum_gap": 0, "blackout_minutes": 1, "effort": "quick"}})
    return out


G = {}
def init(home, base, backend, splice=False):
    engine.ROOT = Path(home); G["splice"] = splice
    repo = engine.Repository(Path(home)); G["line"] = Line(Path(home) / "data/line.json"); G["src"] = repo.get(base); G["backend"] = backend
    G["tiers"] = {}
    for n in repo.names():
        s = repo.get(n)
        if not s["issues"] and not s["parent"]: G["tiers"][n] = (s["metrics"]["cars_needed"], s["metrics"]["avg_wait_per_rider_min"], s["departures"])
    repo.close()


def solve(case):
    src, line = G["src"], G["line"]; t0 = time.monotonic(); log = []; opts = dict(case["options"])
    try:
        method = "repair MILP"; dep = None
        if case["kind"] == "fleet":
            rem = opts["remaining_vehicles"]; first = to_min(exporter.fleet_change_time(src, line, opts))
            cfg0, seed, cutoff, _ = engine.prepare_annulment(src, [], {**opts, "fleet_from": hhmm(first)})
            hi = to_min(cfg0["service"]["window_end"]); end = to_min(opts["restore_time"]) if opts["restore_time"] else hi
            tiers = [d for c, w, d in sorted(G["tiers"].values(), key=lambda r: r[1]) if c <= rem]
            made = {}
            def cfg_for(start):
                made[start] = engine.prepare_annulment(src, [], {**opts, "fleet_from": hhmm(start)})[0]; return made[start]
            if tiers and (G.get("splice") or end - first > 300):      # long reductions are too big for one MILP on the free solver
                d2, viol, cost, start = fastplan.fast_fleet(line, cfg_for, seed, cutoff, tiers, first, end, log=log.append)
                if viol == 0:
                    cfg = made[start]
                    if G["backend"] == "gurobi": cfg = {**cfg, "solver": {**cfg.get("solver", {}), "backend": "gurobi"}}
                    dep, method, opts = replan.polish(line, cfg, d2, cutoff, 30), "splice + local search + polish MILP", {**opts, "fleet_from": hhmm(start)}
        if dep is None:
            if case["kind"] == "fleet": opts["fleet_from"] = hhmm(first)
            if G["backend"] == "gurobi": src = {**src, "config": {**src["config"], "solver": {**src["config"].get("solver", {}), "backend": "gurobi"}}}
            cfg, seed, cutoff, annulled, dep, status = replan.solve_replan(src, case["selected"], opts, line, log.append)
        cutoff = to_min(opts["effective_time"])
        dep, met, blocks = engine.accept(line, cfg, dep, method, t0)
        snap = {"name": case["id"], "config": cfg, "departures": dep, "metrics": met, "issues": [], "parent": G["src"]["name"], "reason": opts["reason"],
                "annulled": case["selected"], "frozen_before": cutoff, "provenance": f"Library case: {case['label']}", "created": engine.utc(), "request": opts}
        return {"case": case, "ok": True, "snapshot": snap, "seconds": round(time.monotonic() - t0, 1), "method": method}
    except Exception as e:
        return {"case": case, "ok": False, "error": f"{type(e).__name__}: {e}"[:200], "seconds": round(time.monotonic() - t0, 1), "log": log[-6:]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="optimized_8_LRV"); ap.add_argument("--out", default=str(ROOT / "library.json"))
    ap.add_argument("--backend", default="highs", choices=["highs", "gurobi"]); ap.add_argument("--jobs", type=int, default=max(1, mp.cpu_count() - 1))
    ap.add_argument("--fleets", default="7,6"); ap.add_argument("--hours", default="6,8,10,12,14,16,18"); ap.add_argument("--small", action="store_true")
    ap.add_argument("--kinds", default="annul,fleet")
    ap.add_argument("--splice", action="store_true", help="fleet cases: try splice + local search before the MILP (faster, usually worse)")
    a = ap.parse_args()
    home = workspace.prepare(Path(tempfile.mkdtemp()) / "lib")
    repo = engine.Repository(home); src = repo.get(a.base); repo.close()
    todo = [c for c in cases(src, [int(x) for x in a.fleets.split(",")], [int(x) for x in a.hours.split(",")], a.small) if c["kind"] in a.kinds.split(",")]
    print(f"{len(todo)} cases from {a.base}, {a.jobs} at a time, {a.backend}", flush=True)
    t0 = time.time(); done = []
    with mp.Pool(a.jobs, initializer=init, initargs=(str(home), a.base, a.backend, a.splice)) as pool:
        for r in pool.imap_unordered(solve, todo):
            done.append(r)
            m = r["snapshot"]["metrics"] if r["ok"] else {}
            print(f"[{len(done):3d}/{len(todo)}] {r['case']['id']:22s} {'ok ' if r['ok'] else 'NO '} {r['seconds']:6.1f}s  " + (f"{r['method']:36s} trips {sum(m['trips'].values())} wait {m['avg_wait_per_rider_min']}" if r["ok"] else r["error"]), flush=True)
    done.sort(key=lambda r: (r["case"]["kind"], r["case"]["id"]))
    Path(a.out).write_text(json.dumps({"base": a.base, "base_departures": src["departures"], "built": engine.utc(), "backend": a.backend, "seconds": round(time.time() - t0), "results": done}, separators=(",", ":")))
    ok = sum(r["ok"] for r in done)
    print(f"\n{ok}/{len(done)} cases solved in {round(time.time() - t0)} s -> {a.out}")
