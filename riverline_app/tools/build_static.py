"""Turn a library (tools/build_library.py) into ONE self-contained web page.

    python tools/build_static.py --library library.json --out dist/RiverLINE_Library.html

The page holds the dashboard and every ready-made timetable. It needs no program, no solver and
no internet: open it from a folder or an email, or put it on any web server.
"""
import argparse, json, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from app import engine, exporter, workspace
from app.server import defaults
from riverline.line import Line, hhmm, to_min

ap = argparse.ArgumentParser()
ap.add_argument("--library", default=str(ROOT / "library.json")); ap.add_argument("--out", default=str(ROOT / "dist" / "RiverLINE_Library.html"))
a = ap.parse_args()
lib = json.loads(Path(a.library).read_text())
home = workspace.prepare(Path(tempfile.mkdtemp()) / "static"); repo = engine.Repository(home); line = Line(home / "data/line.json")
for r in lib["results"]:
    if r["ok"]: repo.save(r["snapshot"])

STATUS = ["Unchanged", "Retimed match", "Annulled", "Removed by optimizer", "Added"]; DI = {"NB": 0, "SB": 1}
scenarios, shared = {}, None
for name in repo.names():
    v = exporter.scenario_view(repo, name)
    if shared is None:
        shared = {"stations": v["stations"], "geo": v["geo"], "passing": v["passing"], "run_time": v["run_time"], "demand": None, "statuses": STATUS,
                  "profile": {d: [[line.stations.index(st), m] for st, m in line.stop_times(d, 0)] for d in "NS"}}
    if name == lib["base"]: shared["demand"] = v["inputs"]["demand"]
    inputs = {k: x for k, x in v["inputs"].items() if k != "demand"}
    scenarios[name] = {"metrics": v["metrics"], "issues": v["issues"], "parent": v["parent"], "reason": v["reason"], "frozen_before": v["frozen_before"], "created": v["created"],
                       "provenance": v["provenance"], "inputs": inputs, "request": v["request"], "annulled_trips": v["annulled_trips"],
                       "trips": [[DI[t["dir"]], t["dep"], t["car"], t["order"], t["train"]] for t in v["trips"]],
                       "changes": [[DI[c["dir"]], c["old"], c["new"], c["shift"], STATUS.index(c["status"])] for c in v["changes"]]}
if shared["demand"] is None: shared["demand"] = exporter.scenario_view(repo, lib["base"])["inputs"]["demand"]

cases = []
for r in lib["results"]:
    c = r["case"]; row = {"id": c["id"], "kind": c["kind"], "label": c["label"], "ok": r["ok"], "effective": c["options"]["effective_time"]}
    if c["kind"] == "annul":
        d, t = c["selected"][0].rsplit("|", 2)[1:]; row.update(dir="NB" if d == "N" else "SB", dep=int(t))
    else:
        row.update(remaining=c["fleet"]["remaining"], **{"from": c["fleet"]["from"], "to": c["fleet"]["to"]})
    if r["ok"]:
        s = r["snapshot"]; m = s["metrics"]; e = scenarios[c["id"]]
        row.update(trips=sum(m["trips"].values()), wait=m["avg_wait_per_rider_min"], max_gap=m["max_gap_min"], retimed=sum(1 for x in e["changes"] if x[4] == 1), seconds=r["seconds"])
        if c["kind"] == "fleet":
            rows = s["config"]["constraints"]["fleet"].get("availability") or []
            row["actual"] = next((x["from"] for x in rows if x["vehicles"] == c["fleet"]["remaining"]), c["fleet"]["from"])
    cases.append(row)
cases.sort(key=lambda c: (c["kind"], c.get("dep", 0), c.get("remaining", 0), c.get("from", ""), c.get("to") or "zz"))
data = {"base": lib["base"], "built": lib["built"], "backend": lib["backend"], "version": workspace.VERSION, "shared": shared, "scenarios": scenarios,
        "summaries": exporter.summary_rows(repo), "cases": cases, "defaults": defaults(home)}

web = ROOT / "web"; html = (web / "index.html").read_text(encoding="utf-8")
html = html.replace('<link rel="stylesheet" href="app.css">', "<style>\n" + (web / "app.css").read_text(encoding="utf-8") + "\n</style>")
blob = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("</", "<\\/")
for js in ("views.js", "library_mode.js", "planner.js", "app.js"):
    code = (web / js).read_text(encoding="utf-8").replace("</script", "<\\/script")
    html = html.replace(f'<script src="{js}"></script>', (f"<script>window.RL_LIBRARY={blob};</script>\n" if js == "views.js" else "") + f"<script>\n{code}\n</script>")
assert "src=" not in html.split("<main>")[1], "an external script was left in the page"
html = html.replace("<title>River LINE Scheduler</title>", "<title>River LINE Scheduler - library edition</title>")
out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True); out.write_text(html, encoding="utf-8")
print(f"{out}  {out.stat().st_size / 1e6:.2f} MB, {len(scenarios)} timetables, {sum(c['ok'] for c in cases)}/{len(cases)} cases")
