"""Repair search for annulments (added for the standalone app).

The original search rebuilds the whole day from a 5-minute grid. After a
disruption that usually finds nothing, because trips before the effective time
are fixed at their exact minutes and the grid cannot line up with them.

A dispatcher would not rebuild the day; they would keep the published
timetable and re-time the trains around the problem. This module does that:

  1. Keep every departure before the effective time exactly as it is.
  2. Open up every minute in a "hot zone": an hour either side of each annulled
     trip, and the period with fewer vehicles.
  3. First try with every other departure held at its time, so as little as
     possible changes. If that has no answer, let later departures move up to
     3 minutes as well.
  4. Solve that one model. Optionally improve it with the original
     rolling-window passes (Standard effort; this can retime more trains).

If the fleet is reduced, the reduction can only start when a vehicle is standing
at a terminal and the headway policy can still be met, so later start times are
tried in turn. If no repair is found, the original search is used as a fallback.

The timetable model itself (riverline/) is unchanged.
"""
from __future__ import annotations

from app import engine
from riverline.line import hhmm, to_min
from riverline.solve import _better, _solve, optimize


def _zones(cancel_times, cutoff, hi, fleet_span):
    spans = [(max(cutoff, t - 60), min(hi, t + 60)) for t in cancel_times]
    if fleet_span:
        spans.append((max(cutoff, fleet_span[0] - 30), min(hi, fleet_span[1] + 30)))
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _candidates(seed, cutoff, zones, nudge, phase):
    """Departure minutes the solver may use, per direction."""
    cand = {}
    budget = 240                       # minutes of fully free (1-minute) search; the rest uses a 5-minute grid
    for d in "NS":
        c = set()
        for t in seed[d]:
            if t < cutoff:
                c.add(t)
            else:
                c |= {t + k for k in range(-nudge, nudge + 1) if t + k >= cutoff}
        left = budget
        for a, b in zones:
            fine_end = min(b, a + left)
            c |= set(range(a, fine_end))
            left -= fine_end - a
            c |= {t for t in range(fine_end, b) if t % 5 == phase}
        cand[d] = c
    return cand


def solve_replan(src, selected, options, line, log=print):
    """Returns (cfg, seed, cutoff, annulled, departures, model_status)."""
    effort = str(options.get("effort", "quick")).lower()
    limit = 45 if effort == "quick" else 90
    cfg, seed, cutoff, annulled = engine.prepare_annulment(src, selected, options)
    hi = to_min(cfg["service"]["window_end"])
    cancel_times = [int(str(k).rsplit("|", 1)[1]) for k in annulled]
    remaining = int(float(options.get("remaining_vehicles") or 0))

    attempts = [dict(options)]
    if remaining:
        first = to_min(options.get("fleet_from") or hhmm(cutoff))
        end = to_min(options["restore_time"]) if options.get("restore_time") else hi
        attempts = [{**options, "fleet_from": hhmm(t)} for t in range(first, min(first + 121, end), 10)]

    best = None
    used = options
    for opts in attempts:
        cfg, seed, cutoff, annulled = engine.prepare_annulment(src, selected, opts)
        span = None
        if remaining:
            start = to_min(opts["fleet_from"])
            span = (start, to_min(opts["restore_time"]) if opts.get("restore_time") else hi)
        zones = _zones(cancel_times, cutoff, hi, span)
        gone = {(k.rsplit("|", 2)[1], int(k.rsplit("|", 1)[1])) for k in annulled}
        kept = {d: [t for t in seed[d] if (d, t) not in gone] for d in "NS"}     # solver start: the timetable without the annulled trips
        label = f"fleet {remaining} from {opts['fleet_from']}" if remaining else "repair around annulled trips"
        # Least disruption first: only trains near the problem may move. If that cannot work,
        # let every later train move up to 3 minutes as well.
        for nudge, how in ((0, "other trains keep their times"), (3, "other trains may move up to 3 min")):
            for phase in ((0,) if sum(b - a for a, b in zones) <= 240 else (0, 2)):
                m = _solve(line, cfg, _candidates(seed, cutoff, zones, nudge, phase), limit, start=kept)
                wait = "-" if m.solution.objective is None else round(m.solution.objective)
                log(f"  {label}, {how}: {m.solution.status}, wait = {wait}")
                best = _better(best, m)
            if best is not None and best.solution.values is not None:
                break
        if best is not None and best.solution.values is not None:
            used = opts
            break
        best = None
        if remaining:
            log(f"  no schedule keeps the headway policy with the fleet reduced from {opts['fleet_from']}; trying 10 minutes later")

    if best is None:
        log("  repair search found nothing; trying the original full-day search")
        cfg, seed, cutoff, annulled = engine.prepare_annulment(src, selected, attempts[0])
        best = optimize(line, cfg, seed=seed, log=log)
        if best.solution.values is None:
            raise RuntimeError("No feasible schedule found. Allow a longer gap, restore the fleet sooner, or annul fewer trips.")
        used = attempts[0]
    else:
        cfg, seed, cutoff, annulled = engine.prepare_annulment(src, selected, used)
        if effort == "standard":            # original rolling-window improvement, from the effective time on
            s = cfg["solver"]
            span_w, slide = int(60 * s.get("window_hours", 3)), int(60 * s.get("window_slide_hours", 2))
            for p in range(int(s.get("window_passes", 2))):
                improved = False
                for a in range(cutoff, hi, slide):
                    dep = best.departures()
                    cand = {d: {t for t in dep[d] if not (a <= t < a + span_w)} | set(range(a, a + span_w)) for d in "NS"}
                    m = _solve(line, cfg, cand, s.get("window_time_limit_sec", 30), start=dep)
                    nb = _better(best, m)
                    if nb is not best:
                        improved = True
                        log(f"  window pass {p + 1}, {hhmm(a)}+{span_w // 60}h: wait = {round(nb.solution.objective)}")
                    best = nb
                if not improved:
                    break
    if remaining and used.get("fleet_from"):
        log(f"Fleet reduced to {remaining} from {used['fleet_from']}.")
    return cfg, seed, cutoff, annulled, best.departures(), best.solution.status


def starting_point(repo, cfg, line, log=print):
    """For a new schedule: reuse the best saved schedule that already satisfies the
    new inputs as the search's starting point (the original search accepts one
    such "previous answer"). Without it, a short search often ends on the plain
    30-minute fallback pattern."""
    fleet = cfg["constraints"]["fleet"]["vehicles"]
    pool = []
    for name in repo.names():
        s = repo.get(name)
        if not s["issues"] and s["metrics"]["cars_needed"] <= fleet and s["metrics"].get("avg_wait_per_rider_min") is not None:
            pool.append((s["metrics"]["avg_wait_per_rider_min"], name, s["departures"]))
    pool.sort()
    for _, name, dep in pool[:4]:
        try:
            if not engine.validate_departures(line, cfg, dep):
                log(f"  starting from saved schedule: {name}")
                return dep
        except Exception:
            continue
    # Nothing fits as it stands (for example a new blackout or fleet rule):
    # adapt the closest saved schedule by re-timing it around the rules.
    con = cfg["constraints"]
    lo, hi = to_min(cfg["service"]["window_start"]), to_min(cfg["service"]["window_end"])
    spans = [(to_min(w["from"]) - 45, to_min(w["to"]) + 45) for w in (con.get("no_departures") or {}).get("windows", [])]
    spans += [(to_min(t) - 30, to_min(t) + 30) for d in "NS" for t in (con.get("required_departures") or {}).get(d, [])]
    rows = con["fleet"].get("availability") or []
    spans += [(to_min(r["from"]) - 30, to_min(r["from"]) + 150) for r in rows]
    zones = _zones([], lo, hi, None)
    for a, b in sorted((max(lo, a), min(hi, b)) for a, b in spans):
        if zones and a <= zones[-1][1]:
            zones[-1] = (zones[-1][0], max(zones[-1][1], b))
        else:
            zones.append((a, b))
    limit = 45 if cfg.get("excel_search_effort") == "quick" else 90
    for _, name, dep in pool[:2]:
        try:
            m = _solve(line, cfg, _candidates(dep, lo, zones, 2, 0), limit)
        except Exception:
            continue
        log(f"  adapting saved schedule {name}: {m.solution.status}")
        if m.solution.values is not None:
            return m.departures()
    return None


def polish(line, cfg, dep, cutoff, limit=30):
    """Improve a legal timetable with one MILP in which every departure after `cutoff` may move up to
    3 minutes (and may be dropped). Returns the better of the two timetables."""
    cand = {d: {t for t in dep[d] if t < cutoff} | {t + k for t in dep[d] if t >= cutoff for k in range(-3, 4) if t + k >= cutoff} for d in "NS"}
    m = _solve(line, cfg, cand, limit, start=dep)
    if m.solution.values is None:
        return dep
    from app.fastplan import Oracle
    o = Oracle(line, cfg)
    new = m.departures()
    return new if o.cost(new) < o.cost(dep) - 1e-6 else dep
