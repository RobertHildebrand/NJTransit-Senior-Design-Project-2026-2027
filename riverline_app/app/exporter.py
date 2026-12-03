"""Scenario views for the dashboard, Excel/CSV export, and schedule import."""
from __future__ import annotations

import copy
import csv
import io
import json
import zipfile
from datetime import time as dtime

import yaml

from app import engine, workspace
from riverline.line import Line, hhmm, to_min
from riverline.model import TimetableModel
from riverline.report import evaluate

DIR = {"N": "NB", "S": "SB"}


def _minute(frac):
    return None if frac is None else int(round(frac * 1440))


def scenario_view(repo, name: str) -> dict:
    """Everything the dashboard needs to draw one scenario, as plain JSON."""
    v = engine.make_views(repo, name)
    s = v["snapshot"]
    line = Line(repo.root / "data/line.json")
    num_of = {r[-1]: r[0] for r in v["timetable"]}
    trips = []
    for car, order, dr, _, _, _, dep, arr, key in v["vehicles"]:
        d = "N" if dr == "NB" else "S"
        trips.append({"key": key, "dir": dr, "dep": dep, "arr": arr, "car": car, "order": order,
                      "train": num_of.get(key, ""),
                      "stops": [[line.stations.index(st), m] for st, m in line.stop_times(d, dep)]})
    trips.sort(key=lambda t: (t["dep"], t["dir"]))
    cfg = s["config"]
    con = cfg["constraints"]
    return {
        "name": s["name"], "metrics": s["metrics"], "issues": s["issues"], "parent": s["parent"],
        "reason": s["reason"], "annulled": s["annulled"], "frozen_before": s["frozen_before"],
        "created": s["created"], "provenance": s["provenance"],
        "inputs": {
            "fleet": con["fleet"]["vehicles"], "turn_min": con["fleet"]["turn_min"],
            "availability": con["fleet"].get("availability") or [],
            "headway_min": cfg["headways"]["min"], "headway_max": cfg["headways"]["max"],
            "service": cfg["service"], "buffer": (con.get("single_track") or {}).get("buffer_min", 0),
            "demand": cfg["demand"],
            "rules": {k: con[k] for k in ("max_trips", "required_departures", "no_departures",
                                           "min_trips_in_period", "directional_trip_cap") if k in con},
        },
        "stations": [{"name": n, "mp": line.mp[n]} for n in line.stations],
        "geo": _geo(repo.root),
        "annulled_trips": [{"key": k, "dir": DIR[k.rsplit("|", 2)[1]], "dep": int(k.rsplit("|", 1)[1])} for k in s["annulled"]],
        "request": s.get("request") or {},
        "passing": line.passing,
        "run_time": line.run_time,
        "trips": trips,
        "gaps": [{"dir": g[0], "from": _minute(g[1]), "to": _minute(g[2]), "gap": g[3]} for g in v["gaps"]],
        "changes": [{"dir": c[0], "old": _minute(c[1]), "new": _minute(c[2]), "shift": c[3], "status": c[4]}
                    for c in v["changes"]],
    }


def _geo(root):
    """Station positions, line shape and weekday boardings for the map (None if the file is missing)."""
    path = root / "data" / "stations_geo.json"
    if not path.exists():
        path = workspace.bundle_dir() / "resources" / "data" / "stations_geo.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def summary_rows(repo) -> list[dict]:
    keys = ["name", "trips_nb", "trips_sb", "trips", "fleet", "wait", "max_gap", "conflicts",
            "am", "midday", "pm", "issues", "method", "parent", "reason", "created"]
    return [dict(zip(keys, r)) for r in engine.summaries(repo)]


# ---------------------------------------------------------------- export
def _t(minute):
    return None if minute is None else dtime(int(minute) // 60 % 24, int(minute) % 60)


def workbook_bytes(repo, name: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    v = scenario_view(repo, name)
    wb = Workbook()
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1F3A5F")

    def sheet(title, headers, rows, time_cols=(), widths=None):
        ws = wb.create_sheet(title)
        ws.append(headers)
        for c in ws[1]:
            c.font, c.fill, c.alignment = head_font, head_fill, Alignment(horizontal="center", wrap_text=True)
        for r in rows:
            ws.append([engine_safe(x) for x in r])
        for col in time_cols:
            for cell in ws[get_column_letter(col)][1:]:
                cell.number_format = "hh:mm"
        for i, h in enumerate(headers, 1):
            ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(i, max(10, min(26, len(str(h)) + 3)))
        ws.freeze_panes = "A2"
        if rows:
            ws.auto_filter.ref = ws.dimensions
        return ws

    m = v["metrics"]
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = "River LINE schedule"
    ws["A1"].font = Font(bold=True, size=14)
    info = [
        ("Scenario", v["name"]), ("Created (UTC)", v["created"]), ("Based on", v["parent"] or "-"),
        ("Reason", v["reason"]), ("Source", v["provenance"]), ("", ""),
        ("Trips northbound", m["trips"]["N"]), ("Trips southbound", m["trips"]["S"]),
        ("Vehicles required", m["cars_needed"]), ("Estimated mean rider wait (min)", m["avg_wait_per_rider_min"]),
        ("Longest gap (min)", m["max_gap_min"]), ("Mean headway AM peak 6-9 (min)", m["avg_headway_AM_peak_6_9"]),
        ("Mean headway midday 9-15 (min)", m["avg_headway_midday_9_15"]),
        ("Mean headway PM peak 15-18:30 (min)", m["avg_headway_PM_peak_15_1830"]),
        ("Single-track conflicts", m["single_track_conflicts"]), ("Validation exceptions", len(v["issues"])),
        ("Search result", m.get("solver_status", "")), ("", ""),
        ("Fleet available", v["inputs"]["fleet"]),
        ("Service window", f"{v['inputs']['service']['window_start']} - {v['inputs']['service']['window_end']}"),
        ("Headway policy (min)", f"{v['inputs']['headway_min']} to {v['inputs']['headway_max'][0]['minutes']}"),
    ]
    for i, (k, val) in enumerate(info, 3):
        ws.cell(i, 1, k).font = Font(bold=bool(k))
        ws.cell(i, 2, engine_safe(val))
    ws.cell(len(info) + 4, 1, "Rider wait is a model estimate from the demand profile entered, not measured waiting time.").font = Font(italic=True)
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 44

    stations = [s["name"] for s in v["stations"]]
    rows = []
    for t in sorted(v["trips"], key=lambda t: (t["dir"], t["dep"])):
        at = dict(t["stops"])
        rows.append([t["train"], t["dir"], t["car"]] + [_t(at.get(i)) for i in range(len(stations))])
    sheet("Timetable", ["Train", "Direction", "LRV"] + stations, rows, time_cols=range(4, 4 + len(stations)))
    sheet("Vehicle plan", ["LRV", "Trip order", "Direction", "Depart", "Arrive", "Running min"],
          [[t["car"], t["order"], t["dir"], _t(t["dep"]), _t(t["arr"]), t["arr"] - t["dep"]]
           for t in sorted(v["trips"], key=lambda t: (t["car"], t["order"]))], time_cols=(4, 5))
    sheet("Departures", ["Direction", "Departure", "Next departure", "Gap min"],
          [[g["dir"], _t(g["from"]), _t(g["to"]), g["gap"]] for g in v["gaps"]], time_cols=(2, 3))
    if v["changes"]:
        sheet("Changes", ["Direction", "Previous departure", "New departure", "Shift min", "Change"],
              [[c["dir"], _t(c["old"]), _t(c["new"]), c["shift"], c["status"]] for c in v["changes"]], time_cols=(2, 3))
    sheet("Validation", ["Check", "Direction", "Detail"], v["issues"], widths={3: 70})
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def engine_safe(value):
    """Free text must never be read by Excel as a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) and value != "-":
        return "'" + value
    return value


def csv_zip_bytes(repo, name: str) -> bytes:
    folder = engine.export_snapshot(repo, repo.get(name))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(folder.iterdir()):
            if f.is_file():
                z.write(f, f"{name}/{f.name}")
    return out.getvalue()


# ---------------------------------------------------------------- import
def parse_departures(text: str, filename: str = "") -> dict:
    """Read departures from JSON ({"N": [...], "S": [...]}) or CSV.

    CSV may be the timetable.csv this app exports (train, direction, car, then
    one column per station) or a plain two-column file: direction, depart.
    """
    text = text.lstrip("﻿").strip()
    if not text:
        raise ValueError("The departures file is empty.")
    dep = {"N": [], "S": []}

    def minute(v):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if not 0 <= v < 1440:
                raise ValueError(f"Departure minute out of range: {v}")
            return int(v)
        return to_min(engine.time_text(str(v).strip(), "Departure time"))

    if text[0] in "{[":
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise ValueError('JSON departures must look like {"N": ["05:44", ...], "S": [...]}.')
        for key, d in (("N", "N"), ("NB", "N"), ("S", "S"), ("SB", "S")):
            dep[d] += [minute(t) for t in raw.get(key, [])]
    else:
        rows = [r for r in csv.reader(io.StringIO(text)) if r and any(c.strip() for c in r)]
        head = [h.strip().lower() for h in rows[0]]
        if "direction" not in head and "dir" not in head:
            raise ValueError("CSV needs a 'direction' column (NB or SB).")
        di = head.index("direction") if "direction" in head else head.index("dir")
        if "wec" in head and "trenton" in head:
            col = {"N": head.index("wec"), "S": head.index("trenton")}
        else:
            ti = next((head.index(h) for h in ("depart", "departure", "time") if h in head), None)
            if ti is None:
                raise ValueError("CSV needs a 'depart' column (HH:MM), or the WEC and Trenton station columns.")
            col = {"N": ti, "S": ti}
        for r in rows[1:]:
            d = {"NB": "N", "N": "N", "SB": "S", "S": "S"}.get(r[di].strip().upper())
            if d is None:
                raise ValueError(f"Unknown direction '{r[di]}'. Use NB or SB.")
            dep[d].append(minute(r[col[d]]))
    for d in "NS":
        dep[d] = sorted(set(dep[d]))
        if len(dep[d]) < 2:
            raise ValueError("Need at least two departures in each direction.")
    return dep


def import_scenario(repo, name: str, departures_text: str, filename: str = "", config_text: str = "") -> dict:
    name = engine.scenario_name(name)
    if name in repo.names():
        raise ValueError("That scenario name already exists. Enter a new name.")
    dep = parse_departures(departures_text, filename)
    line = Line(repo.root / "data/line.json")
    if config_text.strip():
        cfg = yaml.safe_load(config_text)
        if not isinstance(cfg, dict) or "constraints" not in cfg or "service" not in cfg:
            raise ValueError("The config file is not a River LINE config.yaml.")
        provenance = "Imported departures with their saved configuration"
        infer_fleet = False
    else:
        cfg = yaml.safe_load((repo.root / "config.yaml").read_text(encoding="utf-8"))
        provenance = "Imported departures; base configuration with fleet set to vehicles required"
        infer_fleet = True
    cfg = copy.deepcopy(cfg)
    cfg.setdefault("solver", {})["backend"] = "highs"
    demand = TimetableModel(line, cfg, candidates={"N": [], "S": []}).demand
    met, _ = evaluate(line, cfg, dep, demand)
    if infer_fleet:
        cfg["constraints"]["fleet"]["vehicles"] = met["cars_needed"]
    issues = engine.validate_departures(line, cfg, dep)
    snap = {"name": name, "config": cfg, "departures": dep,
            "metrics": {**met, "solver_status": "Imported; not reoptimized", "solve_seconds": 0},
            "issues": [list(i) for i in issues], "parent": "", "reason": "Imported schedule",
            "annulled": [], "frozen_before": int((cfg["constraints"].get("frozen_prefix") or {}).get("before", 0)),
            "provenance": provenance, "created": engine.utc()}
    repo.save(snap)
    return snap


def parse_demand_csv(text: str) -> list[list]:
    rows = [r for r in csv.reader(io.StringIO(text.lstrip("﻿"))) if r and any(c.strip() for c in r)]
    out = []
    for r in rows:
        if len(r) < 3:
            raise ValueError("Demand CSV needs three columns: direction, start time, riders per hour.")
        d = r[0].strip().upper()
        if d in ("DIRECTION", "DIR"):
            continue
        d = {"N": "NB", "S": "SB"}.get(d, d)
        if d not in ("NB", "SB"):
            raise ValueError(f"Demand direction must be NB or SB, not '{r[0]}'.")
        out.append([d, engine.time_text(r[1].strip(), "Demand start"), float(r[2])])
    if not out:
        raise ValueError("No demand rows found.")
    return out


def fleet_change_time(snapshot: dict, line: Line, options: dict):
    """When can the fleet actually drop to `remaining_vehicles`?

    The model withdraws a vehicle only while it is standing at a terminal. Trips
    that left before the effective time are fixed, so the reduction can start
    once enough of those vehicles have arrived and turned. Returns HH:MM, or
    None when no fleet reduction was asked for.
    """
    remaining = int(float(options.get("remaining_vehicles") or 0))
    if not remaining:
        return None
    cfg = snapshot["config"]
    cutoff = to_min(engine.time_text(options.get("effective_time"), "Effective time"))
    turn = cfg["constraints"]["fleet"]["turn_min"]
    dest = {"N": "Trenton", "S": "WEC"}
    busy_until = [t + line.run_time[d] + turn[dest[d]] for d in "NS" for t in snapshot["departures"][d] if t < cutoff]
    hi = to_min(cfg["service"]["window_end"])
    for minute in range(cutoff, hi + 1):
        if sum(1 for b in busy_until if b > minute) <= remaining:
            return hhmm(minute)
    return hhmm(hi)
