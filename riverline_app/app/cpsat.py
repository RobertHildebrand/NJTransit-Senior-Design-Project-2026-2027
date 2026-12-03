"""Replanning as a constraint program (OR-Tools CP-SAT). Experimental.

The MILP has one yes/no variable per candidate departure minute. Here each existing train is one
object with a departure time that may move, and may be dropped:

    t[k]        departure minute of train k (fixed outside the repair zones)
    here[k]     train k still runs
    next[k][j]  train j is the next departure after train k in the same direction

Rules, written the way a scheduler states them:
    headway     if j follows k, hmin <= t[j] - t[k] <= hmax
    meets       for a NB and a SB train, t[S] - t[N] must avoid the offsets that put them on the
                same single-track block
    fleet       by its r-th departure a terminal has had at least r cars (its starting cars plus
                trains that arrived and turned), and vehicles in use never exceed those available
    cost        rider waiting = rate * gap^2 / 2 for each consecutive pair (convex, so it is
                written as its tangent lines at whole minutes, which is exact)

Trains are never added, only moved or dropped, which matches the replanning rules (trip cap).
"""
from __future__ import annotations

import time

from riverline.line import to_min

from app.fastplan import Oracle


def solve(line, cfg, seed, cutoff, zones, limit=30.0, reach=25, workers=8, log=None):
    """seed = timetable with annulled trips removed. zones = [(from, to)] where trains may move.
    Returns (departures or None, status, seconds)."""
    from ortools.sat.python import cp_model

    o = Oracle(line, cfg)
    m = cp_model.CpModel()
    in_zone = lambda t: t >= cutoff and any(a <= t < b for a, b in zones)
    T, P, S0 = {}, {}, {}
    for d in "NS":
        last_ok = o.hi - o.run[d]
        for k, s in enumerate(sorted(seed[d])):
            S0[d, k] = s
            if in_zone(s):
                lo, hi = max(cutoff, s - reach), min(last_ok, s + reach)
                allowed = [t for t in range(lo, hi + 1) if t not in o.blocked[d]]
                T[d, k] = m.NewIntVarFromDomain(cp_model.Domain.FromValues(allowed), f"t{d}{k}")
                P[d, k] = m.NewBoolVar(f"p{d}{k}")
                m.AddHint(T[d, k], s)
                m.AddHint(P[d, k], 1)
            else:
                T[d, k] = m.NewConstant(s)
                P[d, k] = m.NewConstant(1)
    n = {d: len(seed[d]) for d in "NS"}
    free = lambda d, k: in_zone(S0[d, k])
    for d in "NS":
        if o.cap[d] < n[d]:
            m.Add(sum(P[d, k] for k in range(n[d])) <= o.cap[d])

    # ---- one ordered sequence per direction, with the waiting-time cost on each consecutive pair
    cost_terms = []
    for d in "NS":
        arcs = []
        depot = n[d]
        for k in range(n[d]):
            if free(d, k):
                arcs.append((k, k, P[d, k].Not()))                       # dropped
            first = m.NewBoolVar(f"first{d}{k}")
            last = m.NewBoolVar(f"last{d}{k}")
            arcs += [(depot, k, first), (k, depot, last)]
            if not (free(d, k) or S0[d, k] <= o.first_by):
                m.Add(first == 0)
            else:
                m.Add(T[d, k] <= o.first_by).OnlyEnforceIf(first)
            if not (free(d, k) or S0[d, k] >= o.last_after):
                m.Add(last == 0)
            else:
                m.Add(T[d, k] >= o.last_after).OnlyEnforceIf(last)
            for j in range(k + 1, min(n[d], k + 5)):
                # j can follow k only if every train between them can be dropped
                if any(not free(d, x) for x in range(k + 1, j)):
                    break
                gap_lo = (S0[d, j] - (reach if free(d, j) else 0)) - (S0[d, k] + (reach if free(d, k) else 0))
                gap_hi = (S0[d, j] + (reach if free(d, j) else 0)) - (S0[d, k] - (reach if free(d, k) else 0))
                hmax = o.hmax[S0[d, k]]
                if gap_hi < o.hmin or gap_lo > hmax:
                    continue
                a = m.NewBoolVar(f"a{d}{k}_{j}")
                arcs.append((k, j, a))
                gap = T[d, j] - T[d, k]
                m.Add(gap >= o.hmin).OnlyEnforceIf(a)
                m.Add(gap <= hmax).OnlyEnforceIf(a)
                rate = round(o.rate[d][S0[d, k] + S0[d, j]] * 60)          # riders per hour at the midpoint
                if rate:
                    if not (free(d, k) or free(d, j)):
                        g = S0[d, j] - S0[d, k]
                        cost_terms.append(a * (rate * g * g))
                    else:
                        c = m.NewIntVar(0, rate * hmax * hmax, f"c{d}{k}_{j}")
                        for q in range(max(o.hmin, gap_lo), min(hmax, gap_hi)):   # tangent through (q, q^2) and (q+1, (q+1)^2)
                            m.Add(c >= rate * ((2 * q + 1) * gap - q * (q + 1))).OnlyEnforceIf(a)
                        if min(hmax, gap_hi) <= max(o.hmin, gap_lo):
                            g = max(o.hmin, gap_lo)
                            m.Add(c >= rate * g * g).OnlyEnforceIf(a)
                        cost_terms.append(c)
        m.AddCircuit(arcs)

    # ---- single-track meets
    if o.bad:
        ok_offsets = cp_model.Domain.FromValues([x for x in range(-1500, 1501) if x not in o.bad])
        for i in range(n["N"]):
            for j in range(n["S"]):
                fi, fj = free("N", i), free("S", j)
                if not (fi or fj):
                    continue
                d0 = S0["S", j] - S0["N", i]
                spread = (reach if fi else 0) + (reach if fj else 0)
                if d0 + spread < o.off_lo or d0 - spread > o.off_hi:
                    continue
                m.AddLinearExpressionInDomain(T["S", j] - T["N", i], ok_offsets).OnlyEnforceIf([P["N", i], P["S", j]])

    # ---- fleet
    # At each terminal, by the time of its r-th departure at least r cars must have been there:
    # the cars that started the day there plus the trains that have arrived and turned.
    # (Trains in one direction keep their order, so "the r-th departure" is a running count.)
    if o.vehicles is not None:
        V = o.vehicles
        start = {"WEC": m.NewIntVar(0, V, "startW"), "Trenton": m.NewIntVar(0, V, "startT")}
        m.Add(start["WEC"] + start["Trenton"] == V)
        lo_t = lambda d, k: S0[d, k] - (reach if free(d, k) else 0)
        hi_t = lambda d, k: S0[d, k] + (reach if free(d, k) else 0)
        for out_d, in_d, term in (("N", "S", "WEC"), ("S", "N", "Trenton")):
            dur = o.run[in_d] + o.turn[term]                      # an in_d train frees its car at `term` this long after leaving
            for k in range(n[out_d]):
                arrived = []
                for i in range(n[in_d]):
                    if hi_t(in_d, i) + dur <= lo_t(out_d, k):
                        arrived.append(P[in_d, i])                # certainly back in time, if it runs
                    elif lo_t(in_d, i) + dur <= hi_t(out_d, k):   # depends on the times chosen
                        b = m.NewBoolVar(f"in{term}{i}_{k}")
                        m.AddImplication(b, P[in_d, i])
                        m.Add(T[in_d, i] + dur <= T[out_d, k]).OnlyEnforceIf(b)
                        arrived.append(b)
                rank = sum(P[out_d, x] for x in range(k + 1))
                if free(out_d, k):
                    m.Add(start[term] + sum(arrived) >= rank).OnlyEnforceIf(P[out_d, k])
                else:
                    m.Add(start[term] + sum(arrived) >= rank)
        if o.avail is not None:
            intervals, demands = [], []
            for d, dest in (("N", "Trenton"), ("S", "WEC")):
                dur = o.run[d] + o.turn[dest]
                for k in range(n[d]):
                    if free(d, k):
                        intervals.append(m.NewOptionalIntervalVar(T[d, k], dur, T[d, k] + dur, P[d, k], f"busy{d}{k}"))
                    else:
                        intervals.append(m.NewIntervalVar(S0[d, k], dur, S0[d, k] + dur, f"busy{d}{k}"))
                    demands.append(1)
            marks = sorted(set([o.lo] + o.avail_steps + [o.hi + 200]))
            for a, b in zip(marks, marks[1:]):
                short = V - o.avail[min(a, 1440)]
                if short > 0 and b > a:
                    intervals.append(m.NewIntervalVar(a, b - a, b, f"out{a}")); demands.append(short)
            m.AddCumulative(intervals, demands, V)

    m.Minimize(sum(cost_terms))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(limit)
    solver.parameters.num_workers = workers
    solver.parameters.relative_gap_limit = 1e-3
    import os
    if os.environ.get("CP_LOG"): solver.parameters.log_search_progress = True
    t0 = time.time()
    st = solver.Solve(m)
    sec = time.time() - t0
    name = solver.StatusName(st)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, name, sec
    dep = {d: sorted(solver.Value(T[d, k]) for k in range(n[d]) if solver.Value(P[d, k])) for d in "NS"}
    if log:
        log(f"  CP-SAT {name}: wait {o.cost(dep):.0f}, bound gap {abs(solver.ObjectiveValue() - solver.BestObjectiveBound()) / max(1, solver.ObjectiveValue()):.3%}, {sec:.1f}s")
    return dep, name, sec
