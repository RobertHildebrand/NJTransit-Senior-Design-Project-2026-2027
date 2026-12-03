"""Fast replanning without a MILP solver (experimental).

Three pieces:

  Oracle        Checks a timetable against the same rules as the optimisation
                model and prices it with the same objective, in well under a
                millisecond. No solver involved.
  local_search  Repairs and improves a timetable with small moves (shift a
                departure, delete one, insert one, shift a NB/SB pair together),
                accepting a move only if it reduces rule violations or, with no
                violations, rider waiting time.
  splice        For a fleet change: run the stored timetable for the smaller
                fleet during the reduced period and the original one outside it,
                then let local_search fix the two joins.

Every result is still checked by engine.validate_departures (which builds the
real model) before it is saved, so the oracle can speed things up but cannot
let a bad timetable through.
"""
from __future__ import annotations

import bisect
import random
import time

from riverline.line import to_min
from riverline.model import step_value


class Oracle:
    def __init__(self, line, cfg):
        sv, hw, con = cfg["service"], cfg["headways"], cfg["constraints"]
        self.lo, self.hi = to_min(sv["window_start"]), to_min(sv["window_end"])
        self.run = {d: int(line.run_time[d]) for d in "NS"}
        self.first_by, self.last_after = to_min(sv["first_departure_by"]), to_min(sv["last_departure_after"])
        self.hmin = int(hw["min"])
        self.hmax = [int(step_value(hw["max"], m, {"minutes": 60})["minutes"]) for m in range(0, 1441)]
        st = con.get("single_track")
        self.bad = set(line.forbidden_offsets(float((st or {}).get("buffer_min", 0)), 1)) if st is not None and st is not False else set()
        self.off_lo, self.off_hi = (min(self.bad), max(self.bad)) if self.bad else (0, -1)
        fl = con.get("fleet")
        self.vehicles = int(fl["vehicles"]) if fl else None
        self.turn = fl["turn_min"] if fl else {"WEC": 0, "Trenton": 0}
        self.avail = None
        if fl and fl.get("availability"):
            self.avail = [min(self.vehicles, int((step_value(fl["availability"], m) or {"vehicles": self.vehicles})["vehicles"])) for m in range(0, 1441)]
            self.avail_steps = sorted(to_min(r["from"]) for r in fl["availability"])
        self.blocked = {d: set() for d in "NS"}
        for w in (con.get("no_departures") or {}).get("windows", []):
            for d in ([w["dir"]] if w.get("dir") in ("N", "S") else "NS"):
                self.blocked[d].update(range(to_min(w["from"]), to_min(w["to"])))
        self.required = {d: {to_min(t) for t in (con.get("required_departures") or {}).get(d, [])} for d in "NS"}
        fz = con.get("frozen_prefix") or {}
        self.frozen_before = int(fz.get("before", 0))
        self.frozen = {d: set(fz.get(d, [])) for d in "NS"}
        cap = con.get("directional_trip_cap") or {}
        mt = (con.get("max_trips") or {}).get("per_direction")
        self.cap = {d: min([c for c in (cap.get(d), mt) if c is not None], default=10 ** 6) for d in "NS"}
        self.min_periods = [(to_min(p["from"]), to_min(p["to"]), int(p["trips"])) for p in (con.get("min_trips_in_period") or {}).get("periods", [])]
        # riders per minute at each half-minute (the objective prices a gap at its midpoint)
        self.rate = {}
        for d in "NS":
            prof = sorted((to_min(f), r) for f, r in cfg["demand"][d])
            arr = []
            for h in range(0, 2 * 1441):
                cur = 0.0
                for f, r in prof:
                    if f <= h / 2:
                        cur = r
                arr.append(cur / 60.0)
            self.rate[d] = arr

    # ------------------------------------------------------------ objective
    def cost(self, dep) -> float:
        total = 0.0
        for d in "NS":
            t, rate = dep[d], self.rate[d]
            for i in range(len(t) - 1):
                g = t[i + 1] - t[i]
                total += rate[t[i] + t[i + 1]] * g * g / 2
        return total

    # ----------------------------------------------------------- violations
    def violation(self, dep) -> float:
        """0 when every rule holds; otherwise a number that shrinks as the timetable gets closer to legal."""
        v = 0.0
        for d in "NS":
            t = dep[d]
            if len(t) < 2:
                return 1e6
            if t[0] < self.lo or t[-1] > self.hi - self.run[d]:
                v += 500
            v += max(0, t[0] - self.first_by) + max(0, self.last_after - t[-1])
            for i in range(len(t) - 1):
                g = t[i + 1] - t[i]
                if g < self.hmin:
                    v += 5 * (self.hmin - g)
                elif g > self.hmax[t[i]]:
                    v += g - self.hmax[t[i]]
            ts = set(t)
            v += 50 * len(ts & self.blocked[d]) + 50 * len(self.required[d] - ts)
            v += 50 * max(0, len(t) - self.cap[d])
            for a, b, n in self.min_periods:
                v += 20 * max(0, n - (bisect.bisect_left(t, b) - bisect.bisect_left(t, a)))
        v += 10 * self.meets(dep)
        if self.vehicles is not None:
            v += self.fleet(dep)
        return v

    def meets(self, dep) -> int:
        """Opposing pairs that would share a single-track block."""
        if not self.bad:
            return 0
        s, n, bad = dep["S"], 0, self.bad
        for a in dep["N"]:
            i = bisect.bisect_left(s, a + self.off_lo)
            while i < len(s) and s[i] - a <= self.off_hi:
                if s[i] - a in bad:
                    n += 1
                i += 1
        return n

    def fleet(self, dep) -> float:
        """Vehicles short, by the same balance as the model: a car is busy from departure until it
        has arrived and turned; each terminal's idle count may never go negative."""
        ev = {"WEC": [], "Trenton": []}
        both = []
        for t in dep["N"]:
            ev["WEC"].append((t, 1)); both.append((t, 1))
            back = t + self.run["N"] + self.turn["Trenton"]
            if back <= self.hi:
                ev["Trenton"].append((back, -1)); both.append((back, -1))
        for t in dep["S"]:
            ev["Trenton"].append((t, 1)); both.append((t, 1))
            back = t + self.run["S"] + self.turn["WEC"]
            if back <= self.hi:
                ev["WEC"].append((back, -1)); both.append((back, -1))
        need = 0
        for term in ev.values():
            term.sort()
            out = worst = 0
            i = 0
            while i < len(term):
                j = i
                while j < len(term) and term[j][0] == term[i][0]:
                    out += term[j][1]; j += 1
                worst = max(worst, out)
                i = j
            need += worst
        short = 20.0 * max(0, need - self.vehicles)
        if self.avail is not None:
            both.sort()
            busy = 0
            i = 0
            marks = list(self.avail_steps)
            while i < len(both):
                tm = both[i][0]
                while marks and marks[0] < tm:           # availability changed between events
                    short += 3.0 * max(0, busy - self.avail[marks.pop(0)])
                j = i
                while j < len(both) and both[j][0] == tm:
                    busy += both[j][1]; j += 1
                nxt = both[j][0] if j < len(both) else tm + 1
                over = busy - self.avail[min(tm, 1440)]
                if over > 0:
                    short += 3.0 * over * min(nxt - tm, 30)
                i = j
            for mk in marks:
                short += 3.0 * max(0, busy - self.avail[mk])
        return short

    def score(self, dep):
        return (self.violation(dep), self.cost(dep))


def local_search(oracle: Oracle, dep, movable_from: int, zones=None, seconds: float = 3.0, seed: int = 1, log=None, quick=False):
    """Improve `dep` by small moves. Departures before `movable_from` never move.
    `zones` = [(from, to)] limits which departures may move (None = any later one).
    Returns (departures, violation, cost, moves_tried)."""
    rng = random.Random(seed)
    cur = {d: sorted(dep[d]) for d in "NS"}
    best = oracle.score(cur)
    deadline = time.monotonic() + seconds
    tried = 0

    def free(t):
        return t >= movable_from and t >= oracle.frozen_before and (zones is None or any(a <= t < b for a, b in zones))

    def attempt(new):
        nonlocal cur, best, tried
        tried += 1
        s = oracle.score(new)
        if s < best:
            cur, best = new, s
            return True
        return False

    def with_change(d, remove=None, add=None):
        lst = list(cur[d])
        if remove is not None:
            lst.remove(remove)
        if add is not None:
            if add in lst:
                return None
            bisect.insort(lst, add)
        return {**cur, d: lst}

    shifts = [1, -1, 2, -2, 3, -3, 5, -5, 8, -8]
    improved = True
    while improved and time.monotonic() < deadline:
        improved = False
        movable = [(d, t) for d in "NS" for t in cur[d] if free(t)]
        rng.shuffle(movable)
        # 1. shift one departure
        for d, t in movable:
            if t not in cur[d]:
                continue
            for s in shifts:
                if free(t + s):
                    new = with_change(d, remove=t, add=t + s)
                    if new and attempt(new):
                        improved = True
                        break
            if time.monotonic() > deadline:
                break
        # 2. insert a departure in the middle of a long gap, or delete one (only useful while illegal or under the cap)
        for d in "NS":
            lst = cur[d]
            for i in range(len(lst) - 1):
                a, b = lst[i], lst[i + 1]
                if b - a >= 2 * oracle.hmin and len(cur[d]) < oracle.cap[d]:
                    mid = (a + b) // 2
                    for m in (mid, mid - 2, mid + 2, mid - 4, mid + 4):
                        if a < m < b and free(m):
                            new = with_change(d, add=m)
                            if new and attempt(new):
                                improved = True
                                break
            if best[0] > 0:
                for t in [t for t in cur[d] if free(t)]:
                    new = with_change(d, remove=t)
                    if new and attempt(new):
                        improved = True
        # 3. slide a whole block of trains (both directions) together: their meets with each other are
        #    untouched, so this closes a gap that single shifts cannot
        if not improved or best[0] > 0:
            anchors = sorted({t for d in "NS" for t in cur[d] if free(t)})
            rng.shuffle(anchors)
            for t0 in anchors[: 40 if quick else len(anchors)]:
                done = False
                for span in (45, 90, 150, 10 ** 5):
                    for s in (-1, 1, -2, 2, -3, 3, -5, 5, -7, 7):
                        new = {}
                        for d in "NS":
                            grp = {t for t in cur[d] if t0 <= t < t0 + span and free(t)}
                            if any(not free(t + s) for t in grp):
                                new = None
                                break
                            lst = sorted({t for t in cur[d] if t not in grp} | {t + s for t in grp})
                            if len(lst) != len(cur[d]):
                                new = None
                                break
                            new[d] = lst
                        if new and attempt(new):
                            improved = done = True
                            break
                    if done:
                        break
                if time.monotonic() > deadline:
                    break
        # 4. while illegal and stuck: move a NB and a SB departure together (meets couple them)
        if not improved and best[0] > 0 and not quick:
            ns = [t for t in cur["N"] if free(t)]
            ss = [t for t in cur["S"] if free(t)]
            rng.shuffle(ns)
            for a in ns:
                near = [b for b in ss if abs(b - a) <= 75]
                for b in near:
                    for da in (0, 1, -1, 2, -2, 4, -4):
                        for db in (1, -1, 2, -2, 4, -4):
                            if not (free(a + da) and free(b + db)):
                                continue
                            n2 = list(cur["N"]); s2 = list(cur["S"])
                            if a not in n2 or b not in s2:
                                continue
                            n2.remove(a); s2.remove(b)
                            if a + da in n2 or b + db in s2:
                                continue
                            bisect.insort(n2, a + da); bisect.insort(s2, b + db)
                            if attempt({"N": n2, "S": s2}):
                                improved = True
                    if time.monotonic() > deadline:
                        break
                if improved or time.monotonic() > deadline:
                    break
    if log:
        log(f"  local search: violation {best[0]:.0f}, wait {best[1]:.0f}, {tried} moves tried")
    return cur, best[0], best[1], tried


def splice(base_dep, tier_dep, t1: int, t2: int, shift: int = 0):
    """Timetable that follows `base_dep` outside [t1, t2) and `tier_dep` (moved by `shift` minutes) inside."""
    out = {}
    for d in "NS":
        mid = [t + shift for t in tier_dep[d] if t1 <= t + shift < t2]
        out[d] = sorted(set([t for t in base_dep[d] if t < t1] + mid + [t for t in base_dep[d] if t >= t2]))
    return out


# ---------------------------------------------------------------- recipes
def fast_annul(line, cfg, seed, cutoff, cancel_times, seconds=3.0, log=None):
    """Annulled trips, no fleet change: remove them and repair locally, widening the area only if needed.
    `seed` is the timetable with the annulled trips already removed."""
    o = Oracle(line, cfg)
    hi = o.hi
    best = None
    for reach in (60, 120, None):
        zones = None if reach is None else [(max(cutoff, t - reach), min(hi, t + reach)) for t in cancel_times]
        dep, viol, cost, tried = local_search(o, seed, cutoff, zones, seconds=seconds, log=log)
        if best is None or (viol, cost) < best[1:3]:
            best = (dep, viol, cost, tried)
        if viol == 0:
            break
    return best


def fast_fleet(line, cfg_for, seed, cutoff, tiers, first, end, seconds=3.0, log=None):
    """Fleet reduction: splice in a stored smaller-fleet timetable and repair the joins.

    cfg_for(start) -> config with the fleet reduced from minute `start` (the reduction may have to
    start later than asked: a vehicle can only be withdrawn at a terminal with the headway policy intact).
    tiers = stored timetables that need no more vehicles than remain, best first.
    Every way of joining the two timetables (which stored one, how early to switch, how far to slide it)
    gets a short screening search; only the most promising few get the full search.
    Returns (departures, violation, cost, start_used) for the earliest start that works."""
    last = None
    for start in range(first, min(first + 121, end), 10):
        cfg = cfg_for(start)
        o = Oracle(line, cfg)
        screened = []
        for k, tier in enumerate(tiers[:2]):
            for lead in (45, 20, 0, 70):
                for shift in (0, 4, -4, 8, -8):
                    cand = splice(seed, tier, max(cutoff, start - lead), end, shift)
                    dep, viol, cost, _ = local_search(o, cand, cutoff, [(cutoff, o.hi)], seconds=0.25, quick=True)
                    screened.append((viol, cost, k, lead, shift, dep))
        screened.sort(key=lambda r: r[:2])
        best = None
        for viol, cost, k, lead, shift, dep in screened[:3]:
            if viol > 0:
                dep, viol, cost, _ = local_search(o, dep, cutoff, [(cutoff, o.hi)], seconds=seconds)
            else:
                dep, viol, cost, _ = local_search(o, dep, cutoff, [(cutoff, o.hi)], seconds=seconds / 2)
            if best is None or (viol, cost) < best[1:3]:
                best = (dep, viol, cost, start)
        if log:
            log(f"  splice, fleet change from {start // 60:02d}:{start % 60:02d}: violation {best[1]:.0f}, wait {best[2]:.0f}")
        last = best
        if best[1] == 0:
            return best
    return last
