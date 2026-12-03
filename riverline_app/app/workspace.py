"""Where the app keeps its files, and first-run setup.

The program files (code, bundled defaults) are read-only once packaged.
Everything the user creates lives in one ordinary folder, the "data folder":

    <home>/RiverLINE_Data/
        config.yaml          base inputs for new schedules (editable)
        data/line.json       stations, passing track, running times (editable)
        data/stations_geo.json   station positions, line shape, weekday boardings (map)
        state/workspace.sqlite   every saved scenario and the request history
        state/job_<id>.log   optimizer log for each request
        exports/<scenario>/  CSV exports

Override the location with the RIVERLINE_HOME environment variable or --home.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

APP_NAME = "River LINE Scheduler"
VERSION = "1.3.0"


def bundle_dir() -> Path:
    """Folder holding the read-only files shipped with the program."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[1]


def default_home() -> Path:
    env = os.environ.get("RIVERLINE_HOME")
    return Path(env).expanduser() if env else Path.home() / "RiverLINE_Data"


def prepare(home: Path) -> Path:
    """Create the data folder on first run and point the engine at it."""
    home = Path(home).expanduser().resolve()
    res = bundle_dir() / "resources"
    for sub in ("state", "exports", "data"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    for rel in ("config.yaml", "data/line.json", "data/timetable_2013.json", "data/stations_geo.json"):
        if not (home / rel).exists():
            shutil.copyfile(res / rel, home / rel)

    from app import engine
    engine.ROOT = home          # engine reads config.yaml and data/ from ROOT at call time

    repo = engine.Repository(home)
    try:
        if not repo.names():
            for snap in json.loads((res / "seed_scenarios.json").read_text(encoding="utf-8")):
                repo.save(snap)
    finally:
        repo.close()
    return home
