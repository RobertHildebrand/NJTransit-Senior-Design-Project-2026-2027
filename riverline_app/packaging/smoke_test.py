"""Start the packaged program, check the dashboard answers, run one real replan through it, and quit."""
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

dist = Path(__file__).resolve().parents[1] / "dist"
exe = {"win32": dist / "RiverLINE" / "RiverLINE.exe",
       "darwin": dist / "RiverLINE.app" / "Contents" / "MacOS" / "RiverLINE"}.get(sys.platform, dist / "RiverLINE" / "RiverLINE")
home = Path(tempfile.mkdtemp()) / "RiverLINE Data"
port = 8791
proc = subprocess.Popen([str(exe), "--home", str(home), "--port", str(port), "--no-browser", "--no-window"])
base = f"http://127.0.0.1:{port}"


def call(path, body=None):
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"X-RiverLINE": "1"} if body is not None else {})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


try:
    for _ in range(90):
        try:
            call("/api/ping"); break
        except Exception:
            time.sleep(1)
    else:
        sys.exit("The packaged program did not start.")
    st = call("/api/state")
    assert len(st["scenarios"]) == 8, st["scenarios"]
    assert b"River LINE" in urllib.request.urlopen(base + "/").read()
    assert urllib.request.urlopen(base + "/api/export.xlsx?name=optimized_8_LRV").read()[:2] == b"PK"
    trips = call("/api/scenario?name=optimized_8_LRV")["trips"]
    victim = next(t["key"] for t in trips if t["dep"] >= 19 * 60)
    opts = {"reason": "smoke test", "effective_time": "18:30", "remaining_vehicles": 0, "restore_time": "", "maximum_gap": 0, "blackout_minutes": 1, "effort": "quick"}
    # 1. prepared answer: instant, no search
    r = call("/api/annul", {"name": "smoke_library", "base": "optimized_8_LRV", "selected": [victim], "options": opts})
    assert r.get("library"), r
    # 2. live search in the packaged solver, with progress reporting
    r = call("/api/annul", {"name": "smoke_replan", "base": "optimized_8_LRV", "selected": [victim], "options": opts, "use_library": False})
    seen = 0
    for _ in range(240):
        st = call("/api/state")
        if not st["running"]:
            break
        seen = max(seen, len(call("/api/progress?id=" + r["job"])["points"]))
        time.sleep(0.5)
    job = st["jobs"][0]
    seen = max(seen, len(call("/api/progress?id=" + r["job"])["points"]))
    assert job["status"] == "Succeeded", (job, call("/api/joblog?id=" + job["id"]))
    assert {"smoke_replan", "smoke_library"} <= {s["name"] for s in st["scenarios"]}
    print("progress points seen during the search:", seen, "(0 means the highspy interface is missing from the package)")
    assert seen > 0
    # 3. planner scoring
    plan = {"base": "optimized_8_LRV", "slack": 10, "trips": [{"dir": "N" if t["dir"] == "NB" else "S", "dep": t["dep"], "orig": t["dep"], "frozen": False, "lo": None, "hi": None} for t in trips]}
    ev = call("/api/plan/evaluate", {"plan": plan})
    assert ev["legal"] and ev["cost"] == 84015, ev
    print("Packaged program OK:", exe)
finally:
    try:
        call("/api/quit", {})
    except Exception:
        pass
    try:
        proc.wait(timeout=20)
    except Exception:
        proc.kill()
