"""Prepared answers. Before solving a replan, see whether the same disruption was worked out in
advance (tools/build_library.py). A prepared answer is used only if it is for the same base
timetable, the same annulled trips and fleet change, and it still passes the full model's check
under the rules of the request being made now. Otherwise the solver runs as usual."""
from __future__ import annotations

import json
import time
from pathlib import Path

from app import engine, workspace
from riverline.line import to_min


def _files(home: Path):
    for folder in (Path(home) / "library", workspace.bundle_dir() / "resources" / "library"):
        if folder.is_dir():
            yield from sorted(folder.glob("*.json"))


_cache: dict = {}


def _load(path: Path):
    key = (str(path), path.stat().st_mtime)
    if key not in _cache:
        _cache[key] = json.loads(path.read_text(encoding="utf-8"))
    return _cache[key]


def find(home: Path, line, base: dict, selected: list, options: dict):
    """Returns (config, departures, case label) or None."""
    remaining = int(float(options.get("remaining_vehicles") or 0))
    if int(float(options.get("maximum_gap") or 0)):
        return None
    cutoff = to_min(engine.time_text(options.get("effective_time"), "Effective time"))
    want = set(selected)
    for path in _files(home):
        try:
            lib = _load(path)
        except Exception:
            continue
        if lib.get("base") != base["name"] or lib.get("base_departures") != base["departures"]:
            continue
        for r in lib["results"]:
            if not r.get("ok"):
                continue
            c = r["case"]
            if set(c["selected"]) != want or int(c["options"].get("remaining_vehicles") or 0) != remaining:
                continue
            if remaining and (to_min(c["options"]["effective_time"]) != cutoff or (c["options"].get("restore_time") or "") != (options.get("restore_time") or "")):
                continue
            dep = r["snapshot"]["departures"]
            # nothing that has already left may differ from the base timetable
            if any([t for t in dep[d] if t < cutoff] != [t for t in base["departures"][d] if t < cutoff] for d in "NS"):
                continue
            opts = dict(options)
            if remaining:
                opts["fleet_from"] = r["snapshot"].get("request", {}).get("fleet_from") or c["options"]["effective_time"]
            try:
                cfg = engine.prepare_annulment(base, selected, opts)[0]
                if engine.validate_departures(line, cfg, dep):
                    continue
            except Exception:
                continue
            return cfg, dep, c["label"], opts
    return None


def save_from_library(repo, line, name: str, base: dict, selected: list, options: dict, hit) -> dict:
    cfg, dep, label, opts = hit
    started = time.monotonic()
    dep, met, _ = engine.accept(line, cfg, dep, "Prepared answer (library)", started)
    cutoff = to_min(engine.time_text(options.get("effective_time"), "Effective time"))
    snap = {"name": engine.scenario_name(name), "config": cfg, "departures": dep, "metrics": met, "issues": [], "parent": base["name"],
            "reason": str(options.get("reason") or label).strip(), "annulled": list(selected), "frozen_before": cutoff,
            "provenance": "Prepared in advance (library): " + label, "created": engine.utc(), "request": opts}
    if snap["name"] in repo.names():
        raise ValueError("That scenario name already exists. Enter a new name.")
    repo.save(snap)
    try:
        engine.export_snapshot(repo, snap)
    except Exception:
        pass
    return snap
