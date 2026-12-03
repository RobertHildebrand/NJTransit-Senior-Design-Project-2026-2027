"""Hands-on planning: move trains yourself, see what breaks, ask for help.

A *plan* is a draft timetable based on a saved schedule:

    {"base": "<scenario name>",
     "trips": [{"dir": "N"|"S", "dep": minute, "orig": minute|None,
                "frozen": bool, "lo": minute|None, "hi": minute|None}, ...],
     "slack": 10,            # how far an unfrozen train without its own bounds may move
     "may_drop": false}      # may the optimiser remove trains?

    evaluate   price the draft and list every broken rule, with where and why     (instant)
    precheck   can these freezes and bounds work at all? says which cannot        (instant)
    repair     heuristic: small moves until the rules hold                        (a few seconds)
    optimise   MILP within the freezes and bounds, with live progress             (a child process)

Nothing here saves a schedule; save_draft does, after the full model has checked it.
"""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path

from app import engine
from app.fastplan import Oracle, local_search
from riverline.line import Line, hhmm, to_min
from riverline.model import TimetableModel
from riverline.report import evaluate as score_timetable

DIRNAME = {"N": "NB", "S": "SB"}


def plan_config(snapshot: dict) -> dict:
    """Rules for planning on top of a saved schedule: its fleet, track, headway and service rules,
    without the leftovers of an earlier replan (fixed history, trip budget) that the planner
    replaces with the user's own freezes and bounds."""
    cfg = copy.deepcopy(snapshot["config"])
    con = cfg["constraints"]
    for key in ("frozen_prefix", "required_departures", "directional_trip_cap"):
        con.pop(key, None)
    cfg.setdefault("solver", {})["backend"] = "highs"
    return cfg


def focus(line: Line, cfg: dict, plan: dict, reach: int = 60) -> dict:
    """Decide which trains are in play. With scope "near" (the default) only trains within `reach`
    minutes of something that changed or is broken may move; the rest are held at their times.
    That keeps the answer close to the current plan and the model small enough to solve in seconds.
    Trains the user gave bounds to are always in play. Returns a copy with "held" set."""
    out = {**plan, "trips": [dict(t, held=False) for t in plan["trips"]]}
    if plan.get("scope", "near") != "near":
        return out
    hot = [t["dep"] for t in plan["trips"] if t.get("orig") is None or t["dep"] != t["orig"]]
    hot += [int(x) for x in plan.get("removed", [])]
    for i in explain(line, cfg, plan)["issues"]:
        hot += i["at"]
    if not hot:
        return out                                   # nothing changed and nothing broken: the whole day is in play
    for t in out["trips"]:
        own = t.get("lo") is not None or t.get("hi") is not None
        t["held"] = not t.get("frozen") and not own and not any(abs(t["dep"] - h) <= reach for h in hot)
    return out


def departures(plan: dict) -> dict:
    return {d: sorted({int(t["dep"]) for t in plan["trips"] if t["dir"] == d}) for d in "NS"}


def window(trip: dict, slack: int):
    """Minutes this train may use."""
    if trip.get("frozen") or trip.get("held"):
        return int(trip["dep"]), int(trip["dep"])
    lo = trip.get("lo")
    hi = trip.get("hi")
    return (int(lo) if lo is not None else int(trip["dep"]) - slack,
            int(hi) if hi is not None else int(trip["dep"]) + slack)


# ------------------------------------------------------------------ explain
def _meet_place(line: Line, a: int, b: int, buffer: float):
    """Where a NB train leaving at a and a SB train leaving at b would share single track."""
    occN, occS = line.occupancy("N"), line.occupancy("S")
    for blk, (inN, outN), (inS, outS) in zip(line.blocks, occN, occS):
        if b + inS < a + outN + buffer and b + outS > a + inN - buffer:
            ends = blk.name.split(" -> ")
            place = f"between {ends[0]} and {ends[1]}" if len(ends) == 2 else blk.name
            return {"block": place, "minute": int(round(max(a + inN, b + inS))), "mp": (blk.from_mp + blk.to_mp) / 2}
    return {"block": "single track", "minute": int((a + b) / 2), "mp": None}


def explain(line: Line, cfg: dict, plan: dict) -> dict:
    """Score a draft and list every broken rule in plain words."""
    o = Oracle(line, cfg)
    dep = departures(plan)
    issues = []

    def add(kind, text, d=None, at=(), **more):
        issues.append({"kind": kind, "text": text, "dir": DIRNAME.get(d), "at": [int(x) for x in at], **more})

    gaps = []
    for d in "NS":
        t = dep[d]
        name = DIRNAME[d]
        if len(t) < 2:
            add("service", f"{name}: fewer than two departures.", d)
            continue
        if t[0] > o.first_by:
            add("service", f"{name}: first departure {hhmm(t[0])} is after {hhmm(o.first_by)}.", d, [t[0]])
        if t[-1] < o.last_after:
            add("service", f"{name}: last departure {hhmm(t[-1])} is before {hhmm(o.last_after)}.", d, [t[-1]])
        for x in t:
            if x < o.lo or x > o.hi - o.run[d]:
                add("service", f"{name} {hhmm(x)} does not fit inside service hours.", d, [x])
            if x in o.blocked[d]:
                add("blackout", f"{name} {hhmm(x)} departs in a blocked period.", d, [x])
        for i in range(len(t) - 1):
            g = t[i + 1] - t[i]
            cost = o.rate[d][t[i] + t[i + 1]] * g * g / 2
            state = "ok"
            if g < o.hmin:
                state = "short"
                add("gap_short", f"{name} {hhmm(t[i])} and {hhmm(t[i + 1])} are {g} min apart; the minimum is {o.hmin}.", d, [t[i], t[i + 1]], amount=o.hmin - g)
            elif g > o.hmax[t[i]]:
                state = "long"
                add("gap_long", f"{name}: {g} min with no train after {hhmm(t[i])}; the limit is {o.hmax[t[i]]}.", d, [t[i], t[i + 1]], amount=g - o.hmax[t[i]])
            gaps.append({"dir": name, "from": t[i], "to": t[i + 1], "gap": g, "cost": round(cost, 1), "state": state})
        if len(t) > o.cap[d]:
            add("rule", f"{name}: {len(t)} trips, but the trip limit is {o.cap[d]}.", d)
        for a, b, n in o.min_periods:
            have = sum(1 for x in t if a <= x < b)
            if have < n:
                add("rule", f"{name}: {have} trips between {hhmm(a)} and {hhmm(b)}; at least {n} are required.", d)
    buffer = float((cfg["constraints"].get("single_track") or {}).get("buffer_min", 0)) if o.bad else 0
    if o.bad:
        s = dep["S"]
        for a in dep["N"]:
            for b in s:
                if o.off_lo <= b - a <= o.off_hi and (b - a) in o.bad:
                    where = _meet_place(line, a, b, buffer)
                    add("meet", f"NB {hhmm(a)} and SB {hhmm(b)} would be on the same single track {where['block']} around {hhmm(where['minute'])}.",
                        None, [a, b], nb=a, sb=b, **where)
    if o.vehicles is not None:
        issues += _fleet_issues(o, dep)
    slack = int(plan.get("slack", 10))
    for t in plan["trips"]:
        lo, hi = t.get("lo"), t.get("hi")
        if not t.get("frozen") and ((lo is not None and t["dep"] < lo) or (hi is not None and t["dep"] > hi)):
            add("bound", f"{DIRNAME[t['dir']]} {hhmm(t['dep'])} is outside the bounds you set ({hhmm(lo) if lo is not None else '...'} to {hhmm(hi) if hi is not None else '...'}).", t["dir"], [t["dep"]])
    cost = o.cost(dep)
    met = {}
    try:
        demand = TimetableModel(line, cfg, candidates={"N": [], "S": []}).demand
        met, _ = score_timetable(line, cfg, dep, demand)
    except Exception:
        pass
    return {"cost": round(cost), "violation": round(o.violation(dep), 1), "legal": not [i for i in issues if i["kind"] != "bound"] and o.violation(dep) == 0,
            "issues": issues, "gaps": gaps, "metrics": met, "trips": {d: len(dep[d]) for d in "NS"}}


def _fleet_issues(o: Oracle, dep: dict) -> list:
    out = []
    ev = []
    per = {"WEC": [], "Trenton": []}
    for d, origin, dest in (("N", "WEC", "Trenton"), ("S", "Trenton", "WEC")):
        for t in dep[d]:
            ev.append((t, 1)); per[origin].append((t, 1))
            back = t + o.run[d] + o.turn[dest]
            if back <= o.hi:
                ev.append((back, -1)); per[dest].append((back, -1))
    need, worst_at = 0, {}
    for term, lst in per.items():
        lst.sort()
        out_now = worst = 0
        when = None
        i = 0
        while i < len(lst):
            j = i
            while j < len(lst) and lst[j][0] == lst[i][0]:
                out_now += lst[j][1]; j += 1
            if out_now > worst:
                worst, when = out_now, lst[i][0]
            i = j
        need += worst
        worst_at[term] = when
    if need > o.vehicles:
        out.append({"kind": "fleet", "dir": None, "at": [], "amount": need - o.vehicles,     # no single place to point at
                    "text": f"This timetable needs {need} vehicles; {o.vehicles} are available. The tightest moments are WEC around {hhmm(worst_at['WEC'] or 0)} and Trenton around {hhmm(worst_at['Trenton'] or 0)}."})
    if o.avail is not None:
        ev.sort()
        busy, i, start, peak = 0, 0, None, 0
        spans = []
        while i < len(ev):
            tm = ev[i][0]
            j = i
            while j < len(ev) and ev[j][0] == tm:
                busy += ev[j][1]; j += 1
            over = busy - o.avail[min(tm, 1440)]
            if over > 0 and start is None:
                start, peak = tm, over
            elif over > 0:
                peak = max(peak, over)
            elif start is not None:
                spans.append((start, tm, peak)); start = None
            i = j
        if start is not None:
            spans.append((start, o.hi, peak))
        for a, b, k in spans:
            out.append({"kind": "fleet", "dir": None, "at": [a, b], "amount": k, "span": [a, b],
                        "text": f"{k} more vehicle{'s' if k > 1 else ''} in use than available from {hhmm(a)} to {hhmm(b)}."})
    return out


# ----------------------------------------------------------------- precheck
def precheck(line: Line, cfg: dict, plan: dict) -> list:
    """Fast test for plans that cannot work whatever the solver does. Looks only at what the user
    has pinned down (frozen trains and bounds), so every message names something they can change."""
    o = Oracle(line, cfg)
    slack = int(plan.get("slack", 10))
    out = []
    trips = sorted(plan["trips"], key=lambda t: (t["dir"], t["dep"]))
    win = [window(t, slack) for t in trips]
    fixed = [(t["dir"], w[0]) for t, w in zip(trips, win) if w[0] == w[1]]
    fx = {d: sorted(x for dd, x in fixed if dd == d) for d in "NS"}
    # 1. frozen trains against each other
    for a in fx["N"]:
        for b in fx["S"]:
            if (b - a) in o.bad:
                out.append({"kind": "meet", "at": [a, b], "text": f"Frozen NB {hhmm(a)} and frozen SB {hhmm(b)} conflict on single track. Unfreeze or move one of them."})
    for d in "NS":
        for x, y in zip(fx[d], fx[d][1:]):
            if y - x < o.hmin:
                out.append({"kind": "gap_short", "at": [x, y], "text": f"Frozen {DIRNAME[d]} {hhmm(x)} and {hhmm(y)} are closer than the {o.hmin}-minute minimum."})
        for x in fx[d]:
            if x in o.blocked[d]:
                out.append({"kind": "blackout", "at": [x], "text": f"Frozen {DIRNAME[d]} {hhmm(x)} is in a blocked period."})
    if o.vehicles is not None and (fx["N"] or fx["S"]):
        # Only "vehicles on the road at once" is a safe test on a subset of trains. (How many must start
        # the day at each end is not: taking a train away can leave a terminal short of a car.)
        ev = []
        for d, dest in (("N", "Trenton"), ("S", "WEC")):
            for t in fx[d]:
                ev += [(t, 1), (t + o.run[d] + o.turn[dest], -1)]
        ev.sort()
        busy = 0
        i = 0
        while i < len(ev):
            tm = ev[i][0]
            j = i
            while j < len(ev) and ev[j][0] == tm:
                busy += ev[j][1]; j += 1
            limit = o.avail[min(tm, 1440)] if o.avail is not None else o.vehicles
            if busy > limit and tm <= o.hi:
                out.append({"kind": "fleet", "at": [tm], "text": f"The frozen trains alone need {busy} vehicles at {hhmm(tm)}; {limit} are available then. Unfreeze or remove one."})
                break
            i = j
    # 2. each movable train needs at least one legal minute given the frozen ones
    for t, (lo, hi) in zip(trips, win):
        if lo == hi:
            continue
        if lo > hi:
            out.append({"kind": "bound", "at": [t["dep"]], "text": f"{DIRNAME[t['dir']]} {hhmm(t['dep'])}: the earliest time is after the latest time."})
            continue
        d = t["dir"]
        last_ok = o.hi - o.run[d]
        reasons = {"blocked period": 0, "service hours": 0}
        ok = 0
        for x in range(lo, hi + 1):
            if x < o.lo or x > last_ok:
                reasons["service hours"] += 1; continue
            if x in o.blocked[d]:
                reasons["blocked period"] += 1; continue
            clash = None
            for other in fx["S" if d == "N" else "N"]:
                off = (other - x) if d == "N" else (x - other)
                if off in o.bad:
                    clash = f"frozen {DIRNAME['S' if d == 'N' else 'N']} {hhmm(other)} (single track)"; break
            if clash is None:
                for other in fx[d]:
                    if other != x and abs(other - x) < o.hmin:
                        clash = f"frozen {DIRNAME[d]} {hhmm(other)} (minimum headway)"; break
            if clash:
                reasons[clash] = reasons.get(clash, 0) + 1
            else:
                ok += 1
        if ok == 0:
            why = max(reasons, key=reasons.get)
            out.append({"kind": "bound", "at": [t["dep"]], "text": f"{DIRNAME[d]} {hhmm(t['dep'])} has no legal minute between {hhmm(lo)} and {hhmm(hi)}; mostly because of {why}. Widen its bounds or unfreeze that train."})
    # 3. headways along each direction, using only the windows (ignores meets, so it never cries wolf)
    if not plan.get("may_drop"):
        for d in "NS":
            seq = [(t, w) for t, w in zip(trips, win) if t["dir"] == d and w[0] <= w[1]]
            early = late = None
            prev = None
            for t, (lo, hi) in seq:
                e = lo if early is None else max(lo, early + o.hmin)
                l = hi if late is None else min(hi, late + o.hmax[max(0, min(1440, late))])
                if e > l:
                    out.append({"kind": "gap_long" if (late is not None and lo > late + o.hmax[max(0, min(1440, late))]) else "gap_short", "at": [prev["dep"], t["dep"]],
                                "text": f"{DIRNAME[d]}: no way to keep headways between {o.hmin} and {o.hmax[max(0, min(1440, late or lo))]} minutes from {hhmm(prev['dep'])} to {hhmm(t['dep'])} within the freezes and bounds. Loosen one of them, or allow trains to be dropped."})
                    early, late = lo, hi
                else:
                    early, late = e, l
                prev = t
    return out


# ------------------------------------------------------------------- repair
def repair(line: Line, cfg: dict, plan: dict, seconds: float = 3.0) -> dict:
    """Heuristic: small moves, honouring freezes and bounds, until the rules hold (or time runs out)."""
    slack = int(plan.get("slack", 10))
    o = Oracle(line, cfg)
    dep = departures(plan)
    wins = {d: [] for d in "NS"}
    for t in plan["trips"]:
        lo, hi = window(t, slack)
        if lo < hi:
            wins[t["dir"]].append((lo, hi + 1))
    fixed = {d: {int(t["dep"]) for t in plan["trips"] if t["dir"] == d and window(t, slack)[0] == window(t, slack)[1]} for d in "NS"}
    o.frozen_before = 0
    zones = sorted(wins["N"] + wins["S"])
    # a frozen train never moves: give it a huge penalty if it does
    base_violation = o.violation

    def violation(dp):
        v = base_violation(dp)
        for d in "NS":
            v += 1000 * len(fixed[d] - set(dp[d]))
            if not plan.get("may_drop"):
                v += 300 * max(0, count[d] - len(dp[d]))          # dropping a train is not allowed unless the user said so
        return v
    o.violation = violation
    count = {d: len(dep[d]) for d in "NS"}
    o.cap = dict(count)
    new, viol, cost, tried = local_search(o, dep, 0, zones or [(0, 0)], seconds=seconds)
    return {"departures": new, "violation": viol, "cost": round(cost), "moves_tried": tried}


def apply(plan: dict, new_dep: dict) -> dict:
    """Carry freezes, bounds and original times over to a new set of departures.
    With the same number of trains, they are paired in time order. If trains were dropped or added,
    trains whose minute is unchanged keep their identity and the rest are paired in time order,
    skipping where that costs least."""
    out = {**plan, "trips": []}
    for d in "NS":
        old = sorted((t for t in plan["trips"] if t["dir"] == d), key=lambda t: t["dep"])
        new = sorted(new_dep[d])
        if len(old) == len(new):
            # same number of trains: the k-th train stays the k-th train (this is also what the
            # optimiser's "each train inside its own window" rule assumes)
            out["trips"] += [{**t, "dep": x} for t, x in zip(old, new)]
            continue
        newset = set(new)
        kept = [t for t in old if t["dep"] in newset]
        out["trips"] += [dict(t) for t in kept]
        a = [t for t in old if t["dep"] not in newset]
        keptset = {t["dep"] for t in kept}
        b = [x for x in new if x not in keptset]
        n, m = len(a), len(b)
        SKIP = 45
        cost = [[0.0] * (m + 1) for _ in range(n + 1)]
        for i in range(1, n + 1):
            cost[i][0] = i * SKIP
        for j in range(1, m + 1):
            cost[0][j] = j * SKIP
        for i in range(1, n + 1):
            for j in range(1, m + 1):
                cost[i][j] = min(cost[i - 1][j - 1] + abs(a[i - 1]["dep"] - b[j - 1]), cost[i - 1][j] + SKIP, cost[i][j - 1] + SKIP)
        i, j = n, m
        while i > 0 or j > 0:
            if i > 0 and j > 0 and cost[i][j] == cost[i - 1][j - 1] + abs(a[i - 1]["dep"] - b[j - 1]):
                out["trips"].append({**a[i - 1], "dep": b[j - 1]}); i -= 1; j -= 1
            elif i > 0 and cost[i][j] == cost[i - 1][j] + SKIP:
                i -= 1                                                       # this train was dropped
            else:
                out["trips"].append({"dir": d, "dep": b[j - 1], "orig": None, "frozen": False, "lo": None, "hi": None}); j -= 1
    out["trips"].sort(key=lambda t: (t["dep"], t["dir"]))
    return out


# ----------------------------------------------------------------- optimise
def build_model(line: Line, cfg: dict, plan: dict, limit: float):
    slack = int(plan.get("slack", 10))
    cand = {"N": set(), "S": set()}
    rows = []
    for t in plan["trips"]:
        lo, hi = window(t, slack)
        cand[t["dir"]].update(range(lo, hi + 1))
        rows.append((t["dir"], lo, hi))
    c = copy.deepcopy(cfg)
    c.setdefault("solver", {}).update({"time_limit_sec": limit, "mip_gap": 1e-3})
    m = TimetableModel(line, c, candidates=cand).build()
    n = {d: sum(1 for t in plan["trips"] if t["dir"] == d) for d in "NS"}
    for d, lo, hi in rows:
        if lo == hi:                                    # frozen or held: a train leaves at exactly this minute
            if lo not in m.x[d]:
                raise ValueError(f"{DIRNAME[d]} {hhmm(lo)} is outside service hours.")
            m.lp.fix(m.x[d][lo], 1)
    for d in "NS":
        if plan.get("may_drop"):
            m.lp.add({v: 1 for v in m.x[d].values()}, ub=n[d], name=f"plan_cap_{d}")
            continue
        # Each train stays inside its own window, and trains in one direction keep their order.
        # Fixed trains split the day into stretches. Within a stretch holding q movable trains:
        # exactly q departures, at least k of them by the k-th train's latest time, and at most
        # k-1 before its earliest time. (Rows stay short because they never span a fixed train.)
        seq = [window(t, slack) for t in sorted((t for t in plan["trips"] if t["dir"] == d), key=lambda t: t["dep"])]
        stretch, start = [], -1
        for lo, hi in seq + [(10 ** 6, 10 ** 6)]:
            if lo != hi:
                stretch.append((lo, hi))
                continue
            end = lo                                     # a fixed train (or the end of the day) closes the stretch
            inside = {t: v for t, v in m.x[d].items() if start < t < end}
            if stretch or inside:
                m.lp.eq({v: 1 for v in inside.values()}, len(stretch), f"plan_count_{d}_{start}")
            for k, (a, b) in enumerate(stretch, 1):
                by = {v: 1 for t, v in inside.items() if t <= b}
                if k < len(stretch) or len(by) < len(inside):
                    m.lp.add(by, lb=k, name=f"plan_by_{d}_{start}_{k}")
                before = {v: 1 for t, v in inside.items() if t < a}
                if before:
                    m.lp.add(before, ub=k - 1, name=f"plan_notbefore_{d}_{start}_{k}")
            stretch, start = [], end
    m.warm_start(departures(plan))
    return m


def advise(points: list, running: bool) -> dict:
    """Read the solver's progress the way a planner would want it summarised.
    points = [[seconds, best or None, bound or None], ...] for the current solve."""
    if not points:
        return {"state": "starting", "text": "Setting up the model."}
    t, best, bound = points[-1]
    if best is None:
        return {"state": "searching", "text": f"Looking for a first legal timetable ({t:.0f} s). No answer yet; if this goes on, the freezes and bounds may be too tight."}
    first = next(p[0] for p in points if p[1] is not None)
    last_change = first
    for a, b in zip(points, points[1:]):
        if b[1] is not None and (a[1] is None or b[1] < a[1] - 1e-6):
            last_change = b[0]
    stall = t - last_change
    gap = None if bound is None or best <= 0 else max(0.0, (best - bound) / best)
    gap_txt = "" if gap is None else f" At most {gap * 100:.1f}% better is still possible."
    if not running:
        return {"state": "done", "gap": gap, "text": "Finished." + (" Proven best within these freezes and bounds." if gap is not None and gap <= 0.0011 else gap_txt)}
    if stall < max(5.0, 0.25 * t):
        return {"state": "improving", "gap": gap, "text": f"Still finding better timetables (last improvement {stall:.0f} s ago)." + gap_txt}
    if gap is not None and gap <= 0.01:
        return {"state": "proving", "gap": gap, "text": f"No better timetable for {stall:.0f} s. The solver is now mostly proving this one cannot be beaten." + gap_txt + " Stopping now keeps it and costs you almost nothing."}
    return {"state": "stalled", "gap": gap, "text": f"No better timetable for {stall:.0f} s, and the proof is not close." + gap_txt + " It is unclear whether a better one will be found; stop if this one is good enough."}


def run_optimise(home: Path, run_id: str) -> int:
    """Child process: solve one planner request, writing progress and the result to files in state/."""
    state = Path(home) / "state"
    req = json.loads((state / f"plan_{run_id}.json").read_text(encoding="utf-8"))
    engine.ROOT = Path(home)
    repo = engine.Repository(Path(home))
    result_path = state / f"plan_{run_id}.result.json"
    try:
        snap = repo.get(req["plan"]["base"])
        line = Line(Path(home) / "data/line.json")
        cfg = plan_config(snap)
        user_plan = req["plan"]
        budget = float(req.get("limit", 60))
        t0 = time.monotonic()
        sol = m = None
        # Start with the trains near the change. If the solver proves that cannot work (usually within a
        # second), let trains further away move too: a retimed train often needs room to ripple outwards.
        for reach in ((60, 120, 240, None) if user_plan.get("scope", "near") == "near" else (None,)):
            plan = focus(line, cfg, {**user_plan, "scope": "near" if reach else "all"}, reach or 60)
            blockers = precheck(line, cfg, plan)
            if blockers:
                result_path.write_text(json.dumps({"ok": False, "error": "This cannot work as set up.", "blockers": blockers}))
                return 0
            left = budget - (time.monotonic() - t0)
            if left < 3:
                break
            m = build_model(line, cfg, plan, left)
            install_progress(m.lp, state, run_id)
            sol = m.solve()
            req["plan"], req["reach"] = plan, reach
            if sol.values is not None or sol.status != "infeasible":
                break
        if sol is None or sol.values is None:
            msg = ("No timetable satisfies the rules within these freezes and bounds, even with every train free to move (the solver proved it)." if sol is not None and sol.status == "infeasible"
                   else "No legal timetable was found in the time allowed. Loosen a freeze or bound, allow trains to be dropped, or give it longer.")
            result_path.write_text(json.dumps({"ok": False, "error": msg, "status": sol.status if sol else "time limit", "blockers": []}))
            return 0
        dep = m.departures()
        new_plan = apply(req["plan"], dep)
        for t in new_plan["trips"]:
            t.pop("held", None)
        result_path.write_text(json.dumps({"ok": True, "status": sol.status, "seconds": round(time.monotonic() - t0, 1), "plan": new_plan,
                                           "in_play": sum(1 for t in req["plan"]["trips"] if not t.get("held") and not t.get("frozen")), "reach": req.get("reach"),
                                           "evaluation": explain(line, cfg, new_plan)}))
        return 0
    except Exception as e:
        result_path.write_text(json.dumps({"ok": False, "error": f"{e}", "blockers": []}))
        return 1
    finally:
        repo.close()


def install_progress(lp_or_class, state: Path, run_id: str):
    """Make every solve report (seconds, best, bound) to state/progress_<id>.jsonl and stop when
    state/stop_<id> appears. Works on one model or, given the MILP class, on every model in the process."""
    path = state / f"progress_{run_id}.jsonl"
    stop = state / f"stop_{run_id}"
    box = {"solve": 0, "last": 1e9}

    def on_progress(t, best, bound):
        if t < box["last"] - 1e-6 and box["last"] != 1e9:
            box["solve"] += 1
        box["last"] = t
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps([box["solve"], round(t, 2), None if best is None else round(best, 1), None if bound is None else round(bound, 1)]) + "\n")

    def should_stop():
        return stop.exists()

    if isinstance(lp_or_class, type):
        lp_or_class.on_progress = staticmethod(on_progress)
        lp_or_class.should_stop = staticmethod(should_stop)
    else:
        lp_or_class.on_progress = on_progress
        lp_or_class.should_stop = should_stop


def read_progress(state: Path, run_id: str) -> list:
    path = state / f"progress_{run_id}.jsonl"
    if not path.exists():
        return []
    rows = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(ln))
        except ValueError:
            pass
    return rows


# -------------------------------------------------------------------- save
def save_draft(repo, line: Line, name: str, plan: dict, reason: str) -> dict:
    """Save a draft as a schedule. It is checked by the full model; anything it finds is recorded
    with the schedule (as for an imported timetable), not hidden."""
    name = engine.scenario_name(name)
    if name in repo.names():
        raise ValueError("That scenario name already exists. Enter a new name.")
    snap = repo.get(plan["base"])
    cfg = plan_config(snap)
    dep = departures(plan)
    if min(len(dep["N"]), len(dep["S"])) < 2:
        raise ValueError("Need at least two departures in each direction.")
    demand = TimetableModel(line, cfg, candidates={"N": [], "S": []}).demand
    met, _ = score_timetable(line, cfg, dep, demand)
    try:
        issues = [list(i) for i in engine.validate_departures(line, cfg, dep)]
    except ValueError as e:
        issues = [["Model constraints", "Both", str(e)]]
    new = {"name": name, "config": cfg, "departures": dep, "metrics": {**met, "solver_status": "Edited by hand in the planner", "solve_seconds": 0},
           "issues": issues, "parent": snap["name"], "reason": (reason or "Edited in the planner").strip(), "annulled": [], "frozen_before": 0,
           "provenance": "Planner draft based on " + snap["name"], "created": engine.utc(), "request": {}}
    repo.save(new)
    return new
