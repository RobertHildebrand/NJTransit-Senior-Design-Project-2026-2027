"""Benchmark replanning methods on a fixed set of disruptions.

    python tools/bench_replan.py                      # HiGHS
    python tools/bench_replan.py --backend gurobi     # needs gurobipy and a licence
    python tools/bench_replan.py --quick              # fewer instances

Writes bench_results_<backend>.json and .md next to this script's parent folder.
Every answer is checked with the real model (engine.validate_departures); "ok" means it passed.
"""
import argparse, copy, json, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from app import engine, fastplan, replan, workspace
from riverline.line import Line, hhmm, to_min
from riverline.model import TimetableModel

ap = argparse.ArgumentParser()
ap.add_argument("--backend", default="highs", choices=["highs", "gurobi"])
ap.add_argument("--quick", action="store_true")
ap.add_argument("--limit", type=int, default=60, help="time limit per MILP solve, seconds")
ap.add_argument("--only", default="", help="comma-separated method names")
ap.add_argument("--workers", type=int, default=8, help="CP-SAT worker threads")
ap.add_argument("--kinds", default="annul,fleet")
args = ap.parse_args()

home = workspace.prepare(Path(tempfile.mkdtemp()) / "bench")
repo = engine.Repository(home); line = Line(home / "data/line.json")
BASE = "optimized_8_LRV"; src = repo.get(BASE)
OPT = {"reason": "bench", "effective_time": "08:00", "remaining_vehicles": 0, "restore_time": "", "maximum_gap": 0, "blackout_minutes": 1, "effort": "quick"}


def key(d, t): return f"{BASE}|{d}|{t}"
def after(d, m, k=0): return [t for t in src["departures"][d] if t >= m][k]


INST = []   # (label, kind, selected keys, options)
for eff, picks in [("08:00", [("N", 540)]), ("08:00", [("S", 600)]), ("06:00", [("N", 420)]), ("12:00", [("S", 780)]), ("15:00", [("N", 960)]), ("17:00", [("S", 1080)]),
                   ("08:00", [("N", 540), ("S", 560)]), ("12:00", [("N", 760), ("N", 800)]), ("15:00", [("N", 930), ("S", 950), ("N", 1010)]), ("06:30", [("S", 430), ("N", 470), ("S", 520), ("N", 560)])]:
    sel = [key(d, after(d, m)) for d, m in picks]
    INST.append((f"annul {len(sel)} from {eff}: " + ", ".join(f"{d}B {hhmm(after(d, m))}" for d, m in picks), "annul", sel, {**OPT, "effective_time": eff}))
for eff, rem, restore in [("08:00", 7, "12:00"), ("12:00", 7, "16:00"), ("15:00", 7, ""), ("08:00", 6, "11:00"), ("06:30", 7, "")]:
    sel = [key("N", after("N", to_min(eff) + 60))]
    INST.append((f"fleet {rem} from {eff} to {restore or 'end of day'}", "fleet", sel, {**OPT, "effective_time": eff, "remaining_vehicles": rem, "restore_time": restore}))
if args.quick:
    INST = INST[:3] + INST[6:7] + INST[10:12]
INST = [i for i in INST if i[1] in args.kinds.split(",")]


def solver_cfg(cfg, limit, extra=None):
    c = copy.deepcopy(cfg); c.setdefault("solver", {}).update({"backend": args.backend, "time_limit_sec": limit, "mip_gap": 1e-3}); c["solver"].update(extra or {}); return c


def milp(cfg, cand, limit, start=None, params=None, cliques=False, priority=False):
    cand = {d: set(cand[d]) | {to_min(t) for t in (cfg["constraints"].get("required_departures") or {}).get(d, [])} for d in "NS"}
    m = TimetableModel(line, solver_cfg(cfg, limit), candidates=cand).build()
    if cliques: replan_cliques(m)
    if start: m.warm_start(start)
    if params: m.lp.gurobi_params = params
    if priority: m.lp.branch_priority = {v: 10 for d in "NS" for v in m.x[d].values()}
    m.solve(); return m


def replan_cliques(m):
    """Stronger meet rows: every NB departure in an interval A and every SB departure in an interval B
    are pairwise incompatible when all offsets b-a fall inside one forbidden run, and departures within
    less than the minimum headway exclude each other too. So sum(A) + sum(B) <= 1."""
    bad = sorted(m.extra.get("forbidden_offsets", [])); hmin = int(m.cfg["headways"]["min"]); runs = []; cur = []
    for d in bad:
        if cur and d != cur[-1] + 1: runs.append((cur[0], cur[-1])); cur = []
        cur.append(d)
    if cur: runs.append((cur[0], cur[-1]))
    xn, xs = m.x["N"], m.x["S"]; n = 0
    for lo, hi in runs:
        width = hi - lo
        for w in range(1, min(width, hmin - 1) + 1):          # A = [a, a+w], B = [a+w+lo, a+hi]
            for a in sorted(xn):
                A = [xn[t] for t in range(a, a + w + 1) if t in xn]
                B = [xs[t] for t in range(a + w + lo, a + hi + 1) if t in xs and (a + hi) - (a + w + lo) < hmin]
                if len(A) >= 2 and len(B) >= 1:
                    m.lp.add({v: 1 for v in A + B}, ub=1, name=f"clique_{a}_{w}_{lo}"); n += 1
    return n


def prep(sel, opts):
    cfg, seed, cutoff, annulled = engine.prepare_annulment(src, sel, opts)
    hi = to_min(cfg["service"]["window_end"]); cancel = [int(k.rsplit("|", 1)[1]) for k in annulled]
    gone = {(k.rsplit("|", 2)[1], int(k.rsplit("|", 1)[1])) for k in annulled}
    seed = {d: [t for t in seed[d] if (d, t) not in gone] for d in "NS"}      # prepare_annulment returns the timetable with the annulled trips still in it
    return cfg, seed, cutoff, cancel, hi


def zone_cand(cfg, seed, cutoff, cancel, hi, opts, nudge=0):
    span = None
    if int(opts.get("remaining_vehicles") or 0):
        span = (to_min(opts["fleet_from"]), to_min(opts["restore_time"]) if opts.get("restore_time") else hi)
    zones = replan._zones(cancel, cutoff, hi, span)
    return replan._candidates(seed, cutoff, zones, nudge, 0), zones


# ---------------------------------------------------------------- methods
def m_current(kind, sel, opts, **kw):
    """What the app does today (app/replan.py)."""
    logs = []
    cfg, seed, cutoff, annulled, dep, status = replan.solve_replan(src, sel, {**opts, "fleet_from": first_start(sel, opts)} if kind == "fleet" else opts, line, log=logs.append)
    return cfg, dep, status


def first_start(sel, opts):
    from app import exporter
    return exporter.fleet_change_time(src, line, opts)


def m_ls(kind, sel, opts, **kw):
    """Solver-free: local search (annulments) or splice a stored timetable + local search (fleet)."""
    if kind == "annul":
        cfg, seed, cutoff, cancel, hi = prep(sel, opts)
        dep, viol, cost, tried = fastplan.fast_annul(line, cfg, seed, cutoff, cancel)
        return cfg, dep, f"local search, violation {viol:.0f}"
    rem = int(opts["remaining_vehicles"]); first = to_min(first_start(sel, opts))
    cfg0, seed, cutoff, cancel, hi = prep(sel, {**opts, "fleet_from": hhmm(first)})
    end = to_min(opts["restore_time"]) if opts.get("restore_time") else hi
    tiers = sorted((s["metrics"]["avg_wait_per_rider_min"], n, s["departures"]) for n in repo.names() for s in [repo.get(n)] if not s["issues"] and not s["parent"] and s["metrics"]["cars_needed"] <= rem)
    made = {}
    def cfg_for(start):
        made[start] = engine.prepare_annulment(src, sel, {**opts, "fleet_from": hhmm(start)})[0]; return made[start]
    dep, viol, cost, start = fastplan.fast_fleet(line, cfg_for, seed, cutoff, [t[2] for t in tiers], first, end)
    return made[start], dep, f"splice + local search, fleet from {hhmm(start)}, violation {viol:.0f}"


def m_ls_milp(kind, sel, opts, params=None, cliques=False, priority=False, **kw):
    """Local search first, then a MILP in a tight neighbourhood of its answer (±3 min in the zone; the answer is the MIP start)."""
    cfg, dep0, note = m_ls(kind, sel, opts)
    o = fastplan.Oracle(line, cfg); cutoff = o.frozen_before
    if o.violation(dep0) > 0: return cfg, dep0, note + " (no MILP: start not legal)"
    cancel = [t for d in "NS" for t in o.blocked[d] if t >= cutoff]
    moved = [t for d in "NS" for t in dep0[d] if t >= cutoff and t not in src["departures"][d]] + [t for d in "NS" for t in src["departures"][d] if t >= cutoff and t not in dep0[d]]
    lo_z, hi_z = (min(moved) - 30, max(moved) + 30) if moved else (cutoff, cutoff)
    cand = {d: {t for t in dep0[d] if t < cutoff or not (lo_z <= t <= hi_z)} | {t + k for t in dep0[d] if t >= cutoff and lo_z <= t <= hi_z for k in range(-3, 4) if t + k >= cutoff} for d in "NS"}
    m = milp(cfg, cand, args.limit, start=dep0, params=params, cliques=cliques, priority=priority)
    if m.solution.values is None: return cfg, dep0, note + "; MILP found nothing better"
    return cfg, m.departures(), note + f"; MILP {m.solution.status}"


def m_milp(kind, sel, opts, params=None, cliques=False, priority=False, warm=True, **kw):
    """One restricted MILP over the hot zone (the app's method, single pass), with options to test.
    For a fleet change the start of the reduction is moved 10 minutes later until a timetable exists."""
    starts = [None]
    if kind == "fleet":
        first = to_min(first_start(sel, opts)); starts = range(first, first + 121, 10)
    status = "no start time worked"
    for st in starts:
        o2 = opts if st is None else {**opts, "fleet_from": hhmm(st)}
        try: cfg, seed, cutoff, cancel, hi = prep(sel, o2)
        except ValueError: break
        cand, zones = zone_cand(cfg, seed, cutoff, cancel, hi, o2)
        m = milp(cfg, cand, args.limit, start=seed if warm else None, params=params, cliques=cliques, priority=priority)
        status = m.solution.status + ("" if st is None else f", fleet from {hhmm(st)}")
        if m.solution.values is not None: return cfg, m.departures(), status
    return cfg, None, status


def m_cpsat(kind, sel, opts, **kw):
    """Constraint programming (OR-Tools CP-SAT): one time variable per train instead of one binary per minute."""
    from app import cpsat
    starts = [None]
    if kind == "fleet":
        first = to_min(first_start(sel, opts)); starts = range(first, first + 121, 10)
    status = "no start time worked"
    for st in starts:
        o2 = opts if st is None else {**opts, "fleet_from": hhmm(st)}
        try: cfg, seed, cutoff, cancel, hi = prep(sel, o2)
        except ValueError: break
        cand, zones = zone_cand(cfg, seed, cutoff, cancel, hi, o2)
        dep, status, sec = cpsat.solve(line, cfg, seed, cutoff, zones, limit=args.limit, workers=args.workers)
        if dep is not None: return cfg, dep, "CP-SAT " + status + ("" if st is None else f", fleet from {hhmm(st)}")
    return cfg, None, "CP-SAT " + status


METHODS = [("app today (HiGHS)", m_current, {}), ("local search / splice", m_ls, {}), ("LS then tight MILP", m_ls_milp, {}),
           ("zone MILP", m_milp, {}), ("zone MILP + cliques", m_milp, {"cliques": True})]
if args.backend == "gurobi":
    METHODS = METHODS[1:] + [("zone MILP no warm start", m_milp, {"warm": False}),
                ("zone MILP MIPFocus=1", m_milp, {"params": {"MIPFocus": 1}}),
                ("zone MILP NoRel 5s", m_milp, {"params": {"NoRelHeurTime": 5}}),
                ("zone MILP heur+priority", m_milp, {"params": {"Heuristics": 0.5}, "priority": True})]
try:
    import ortools  # noqa: F401
    METHODS.append(("CP-SAT", m_cpsat, {}))
except ImportError:
    print("(ortools not installed: skipping the CP-SAT method)")
if args.only:
    METHODS = [m for m in METHODS if m[0] in args.only.split(",")]

rows = []
for label, kind, sel, opts in INST:
    for name, fn, kw in METHODS:
        t = time.time()
        try:
            cfg, dep, note = fn(kind, sel, opts, **kw)
            sec = time.time() - t
            if dep is None:
                r = {"ok": False, "note": note}
            else:
                try: issues = engine.validate_departures(line, cfg, dep)
                except ValueError as e: issues = [str(e)]
                o = fastplan.Oracle(line, cfg)
                same = sum(len(set(dep[d]) & set(src["departures"][d])) for d in "NS")
                r = {"ok": not issues, "wait": round(o.cost(dep)), "trips": sum(len(dep[d]) for d in "NS"), "unchanged": same, "note": note}
        except Exception as e:
            sec = time.time() - t; r = {"ok": False, "note": f"{type(e).__name__}: {e}"[:120]}
        r.update(instance=label, kind=kind, method=name, seconds=round(sec, 1)); rows.append(r)
        print(f"{label[:44]:44s} | {name:30s} | {'ok ' if r['ok'] else 'NO '} | {r['seconds']:6.1f}s | wait {r.get('wait', '-')} | trips {r.get('trips', '-')} | same {r.get('unchanged', '-')} | {r['note'][:60]}", flush=True)

out = ROOT / f"bench_results_{args.backend}"
out.with_suffix(".json").write_text(json.dumps(rows, indent=1))
names = [m[0] for m in METHODS]; lines = [f"# Replanning benchmark ({args.backend}, {args.limit}s limit per MILP)", "", "Seconds / rider-wait objective (lower is better). `x` = no legal timetable.", "", "| Instance | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
for label, *_ in INST:
    cells = []
    for n in names:
        r = next(x for x in rows if x["instance"] == label and x["method"] == n)
        cells.append(f"{r['seconds']}s / {r['wait']:,}" if r["ok"] else f"{r['seconds']}s / x")
    lines.append(f"| {label} | " + " | ".join(cells) + " |")
out.with_suffix(".md").write_text("\n".join(lines) + "\n")
print("\nwrote", out.with_suffix(".md"))
