"""Local web server behind the dashboard. Listens on this computer only."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

from app import engine, exporter, library, planner, workspace

MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".ico": "image/x-icon"}


class Jobs:
    """Runs one optimizer request at a time in a separate process, so it can be cancelled."""

    def __init__(self, home: Path):
        self.home = home
        self.lock = threading.Lock()
        self.process = None
        self.current = None
        self.plan_run = None

    def command(self, jid, flag="--run-job"):
        if getattr(sys, "frozen", False):
            return [sys.executable, flag, jid, "--home", str(self.home)]
        main = Path(__file__).resolve().parents[1] / "main.py"
        return [sys.executable, str(main), flag, jid, "--home", str(self.home)]

    def start_plan(self, request: dict) -> str:
        """Planner optimisation: same single optimiser slot, but the answer is a proposal, not a saved schedule."""
        import uuid
        with self.lock:
            self._reap()
            if self.process is not None:
                raise ValueError("A search is already running. Wait for it or stop it first.")
            rid = uuid.uuid4().hex
            (self.home / "state" / f"plan_{rid}.json").write_text(json.dumps(request), encoding="utf-8")
            kwargs = {"cwd": str(self.home), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            self.process = subprocess.Popen(self.command(rid, "--plan-job"), **kwargs)
            self.current, self.plan_run = None, rid
            return rid

    def plan_status(self, rid: str) -> dict:
        with self.lock:
            running = self.plan_run == rid and self.process is not None and self.process.poll() is None
            if self.plan_run == rid and not running and self.process is not None:
                self.process = None
        state = self.home / "state"
        rows = planner.read_progress(state, rid)
        pts = [p[1:] for p in rows if p[0] == rows[-1][0]] if rows else []      # the current attempt only
        out = {"running": running, "points": pts[-400:], "advice": planner.advise(pts, running)}
        res = state / f"plan_{rid}.result.json"
        if not running:
            out["result"] = json.loads(res.read_text(encoding="utf-8")) if res.exists() else {"ok": False, "error": "The optimiser stopped unexpectedly.", "blockers": []}
        return out

    def request_stop(self, rid: str):
        (self.home / "state" / f"stop_{rid}").write_text("stop")

    def start(self, action, payload):
        with self.lock:
            self._reap()
            if self.process is not None:
                raise ValueError("A search is already running. Wait for it or cancel it first.")
            repo = engine.Repository(self.home)
            try:
                jid = repo.queue(action, payload)
            finally:
                repo.close()
            kwargs = {"cwd": str(self.home), "stdin": subprocess.DEVNULL,
                      "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            try:
                self.process = subprocess.Popen(self.command(jid), **kwargs)
            except Exception as e:
                self._mark(jid, "Failed", "Could not start the optimizer: " + str(e))
                raise
            self.current = jid
            return jid

    def _mark(self, jid, status, message):
        repo = engine.Repository(self.home)
        try:
            with repo.db:
                repo.db.execute("UPDATE jobs SET status=?,finished=?,message=? WHERE id=? AND status IN ('Queued','Running')",
                                (status, engine.utc(), message, jid))
        finally:
            repo.close()

    def _reap(self):
        if self.process is not None and self.process.poll() is not None:
            if self.current:
                self._mark(self.current, "Failed", "The optimizer stopped unexpectedly. See the log for this request.")
            self.process = None
            self.current = None

    def poll(self):
        with self.lock:
            self._reap()
            return self.current

    def cancel(self):
        with self.lock:
            self._reap()
            if self.process is None:
                return False
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
            if self.current:
                self._mark(self.current, "Cancelled", "Cancelled by user. Existing scenarios are unchanged.")
            self.process = None
            self.current = None
            return True

    def log_tail(self, jid, lines=40):
        path = self.home / "state" / f"job_{jid}.log"
        if not path.exists():
            return ""
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])


def defaults(home: Path) -> dict:
    c = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    f = c["constraints"]["fleet"]
    sv = c["service"]
    hm = engine.hhmm
    tm = engine.to_min
    return {
        "inputs": {"fleet": f["vehicles"], "min_gap": c["headways"]["min"], "max_gap": c["headways"]["max"][0]["minutes"],
                   "buffer": (c["constraints"].get("single_track") or {}).get("buffer_min", 0),
                   "turn_wec": f["turn_min"]["WEC"], "turn_trenton": f["turn_min"]["Trenton"], "trip_cap": 0,
                   "effort": "quick", "start": hm(tm(sv["window_start"])), "end": hm(tm(sv["window_end"])),
                   "first_by": hm(tm(sv["first_departure_by"])), "last_after": hm(tm(sv["last_departure_after"]))},
        "demand": [[engine_dir, hm(tm(t)), r] for d, engine_dir in (("N", "NB"), ("S", "SB")) for t, r in c["demand"][d]],
    }


def make_handler(home: Path, jobs: Jobs, web: Path, on_quit, touch):
    class Handler(BaseHTTPRequestHandler):
        server_version = "RiverLINE"
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        # ---- plumbing
        def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, allow_nan=False).encode("utf-8")
            elif isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def local_only(self):
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def repo(self):
            return engine.Repository(home)

        # ---- GET
        def do_GET(self):
            touch()
            if not self.local_only():
                return self.send(403, {"error": "Local access only."})
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path == "/api/ping":
                    return self.send(200, {"app": "riverline", "version": workspace.VERSION})
                if url.path == "/api/state":
                    current = jobs.poll()
                    r = self.repo()
                    try:
                        data = {"scenarios": exporter.summary_rows(r), "jobs": r.jobs()[:50], "running": current,
                                "log": jobs.log_tail(current) if current else "", "home": str(home),
                                "version": workspace.VERSION, "defaults": defaults(home)}
                    finally:
                        r.close()
                    return self.send(200, data)
                if url.path == "/api/scenario":
                    r = self.repo()
                    try:
                        return self.send(200, exporter.scenario_view(r, q.get("name", "")))
                    finally:
                        r.close()
                if url.path == "/api/progress":            # live solver progress for a running request
                    jid = "".join(ch for ch in q.get("id", "") if ch.isalnum())
                    rows = planner.read_progress(home / "state", jid)
                    last = [p[1:] for p in rows if p[0] == rows[-1][0]] if rows else []
                    return self.send(200, {"solve": rows[-1][0] + 1 if rows else 0, "points": last[-400:], "advice": planner.advise(last, jobs.poll() == jid)})
                if url.path == "/api/plan/status":
                    rid = "".join(ch for ch in q.get("id", "") if ch.isalnum())
                    return self.send(200, jobs.plan_status(rid))
                if url.path == "/api/joblog":
                    jid = "".join(ch for ch in q.get("id", "") if ch.isalnum())
                    return self.send(200, {"log": jobs.log_tail(jid, 400)})
                if url.path in ("/api/export.xlsx", "/api/export.zip"):
                    r = self.repo()
                    try:
                        name = q.get("name", "")
                        r.get(name)
                        if url.path.endswith("xlsx"):
                            body, ctype, ext = exporter.workbook_bytes(r, name), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
                        else:
                            body, ctype, ext = exporter.csv_zip_bytes(r, name), "application/zip", "zip"
                    finally:
                        r.close()
                    safe = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in name)
                    return self.send(200, body, ctype, {"Content-Disposition": f'attachment; filename="RiverLINE_{safe}.{ext}"'})
                # static files
                rel = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
                target = (web / rel).resolve()
                if web.resolve() not in target.parents or not target.is_file():
                    return self.send(404, {"error": "Not found"})
                return self.send(200, target.read_bytes(), MIME.get(target.suffix, "application/octet-stream"))
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            except Exception as e:
                return self.send(500, {"error": f"{type(e).__name__}: {e}"})

        # ---- POST
        def do_POST(self):
            touch()
            # The custom header cannot be sent by another website without permission,
            # so pages elsewhere on the internet cannot drive this app.
            if not self.local_only() or self.headers.get("X-RiverLINE") != "1":
                return self.send(403, {"error": "Local access only."})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 20_000_000:
                    return self.send(413, {"error": "File too large."})
                p = json.loads(self.rfile.read(n) or b"{}")
                path = urlparse(self.path).path
                if path == "/api/generate":
                    engine.scenario_name(p["name"])
                    engine.build_generation(p["inputs"], p["demand"], p["rules"])      # validate before queueing
                    jid = jobs.start("Generate schedule", {"name": p["name"], "inputs": p["inputs"],
                                                           "demand": p["demand"], "rules": p["rules"]})
                    return self.send(200, {"job": jid})
                if path == "/api/annul":
                    engine.scenario_name(p["name"])
                    r = self.repo()
                    try:
                        base = r.get(p["base"])
                        from riverline.line import Line
                        when = exporter.fleet_change_time(base, Line(home / "data/line.json"), p["options"])
                        if when:
                            p["options"]["fleet_from"] = when
                        engine.prepare_annulment(base, p["selected"], p["options"])
                        if p.get("use_library", True):          # the same disruption may have been worked out in advance
                            hit = library.find(home, Line(home / "data/line.json"), base, p["selected"], p["options"])
                            if hit:
                                snap = library.save_from_library(r, Line(home / "data/line.json"), p["name"], base, p["selected"], p["options"], hit)
                                return self.send(200, {"library": True, "name": snap["name"], "case": hit[2]})
                    finally:
                        r.close()
                    jid = jobs.start("Annul selected trips", {"name": p["name"], "base": p["base"],
                                                              "selected": p["selected"], "options": p["options"]})
                    return self.send(200, {"job": jid, "fleet_from": when})
                if path == "/api/stop":                     # stop the running search but keep its best answer
                    jid = "".join(ch for ch in str(p.get("id", "")) if ch.isalnum())
                    if not jid:
                        raise ValueError("Nothing to stop.")
                    jobs.request_stop(jid)
                    return self.send(200, {"stopping": jid})
                if path.startswith("/api/plan/"):
                    from riverline.line import Line
                    r = self.repo()
                    try:
                        line = Line(home / "data/line.json")
                        plan = p["plan"]
                        cfg = planner.plan_config(r.get(plan["base"]))
                        if path == "/api/plan/evaluate":
                            focused = planner.focus(line, cfg, plan)
                            return self.send(200, {**planner.explain(line, cfg, plan), "blockers": planner.precheck(line, cfg, focused),
                                                   "held": [[t["dir"], t["dep"]] for t in focused["trips"] if t.get("held")]})
                        if path == "/api/plan/repair":
                            focused = planner.focus(line, cfg, plan)
                            blockers = planner.precheck(line, cfg, focused)
                            if blockers:
                                return self.send(200, {"ok": False, "error": "This cannot work as set up.", "blockers": blockers})
                            res = planner.repair(line, cfg, focused, float(p.get("seconds", 3)))
                            new_plan = planner.apply(plan, res["departures"])
                            return self.send(200, {"ok": True, "plan": new_plan, "evaluation": planner.explain(line, cfg, new_plan), "moves_tried": res["moves_tried"]})
                        if path == "/api/plan/optimise":
                            return self.send(200, {"id": jobs.start_plan({"plan": plan, "limit": min(600, max(5, float(p.get("limit", 60))))})})
                        if path == "/api/plan/save":
                            snap = planner.save_draft(r, line, p.get("name", ""), plan, p.get("reason", ""))
                            return self.send(200, {"name": snap["name"], "issues": len(snap["issues"])})
                    finally:
                        r.close()
                    return self.send(404, {"error": "Not found"})
                if path == "/api/cancel":
                    return self.send(200, {"cancelled": jobs.cancel()})
                if path == "/api/import":
                    r = self.repo()
                    try:
                        snap = exporter.import_scenario(r, p.get("name", ""), p.get("departures", ""),
                                                        p.get("filename", ""), p.get("config", ""))
                    finally:
                        r.close()
                    return self.send(200, {"name": snap["name"], "issues": len(snap["issues"])})
                if path == "/api/demand-csv":
                    return self.send(200, {"demand": exporter.parse_demand_csv(p.get("text", ""))})
                if path == "/api/delete":
                    if jobs.poll():
                        raise ValueError("Wait for the running search to finish before deleting.")
                    r = self.repo()
                    try:
                        name = p.get("name", "")
                        r.get(name)
                        kids = [n for n in r.names() if r.get(n)["parent"] == name]
                        if kids:
                            raise ValueError("Other scenarios were replanned from this one: " + ", ".join(kids) + ". Delete those first.")
                        if len(r.names()) <= 1:
                            raise ValueError("Keep at least one scenario.")
                        with r.db:
                            r.db.execute("DELETE FROM scenarios WHERE name=?", (name,))
                    finally:
                        r.close()
                    return self.send(200, {"deleted": name})
                if path == "/api/open-folder":
                    sub = {"exports": home / "exports", "home": home}.get(p.get("which", "home"), home)
                    if sys.platform == "darwin":
                        subprocess.Popen(["open", str(sub)])
                    elif os.name == "nt":
                        os.startfile(str(sub))          # noqa: only exists on Windows
                    else:
                        subprocess.Popen(["xdg-open", str(sub)])
                    return self.send(200, {"opened": str(sub)})
                if path == "/api/quit":
                    self.send(200, {"bye": True})
                    threading.Thread(target=on_quit, daemon=True).start()
                    return
                return self.send(404, {"error": "Not found"})
            except (ValueError, KeyError) as e:
                msg = str(e) if isinstance(e, ValueError) else f"Missing input: {e}"
                return self.send(400, {"error": msg})
            except Exception as e:
                return self.send(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


class App:
    def __init__(self, home: Path, port: int = 0):
        self.home = home
        self.jobs = Jobs(home)
        self.last_seen = time.time()
        self.stopping = threading.Event()
        web = workspace.bundle_dir() / "web"
        handler = make_handler(home, self.jobs, web, self.stop, self.touch)
        self.httpd = None
        for candidate in ([port] if port else [8765, 8766, 8767, 0]):
            try:
                self.httpd = ThreadingHTTPServer(("127.0.0.1", candidate), handler)
                break
            except OSError:
                continue
        if self.httpd is None:
            raise RuntimeError("Could not open a local port for the dashboard.")
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"

    def touch(self):
        self.last_seen = time.time()

    def serve(self):
        repo = engine.Repository(self.home)
        try:
            repo.fail_interrupted()
        finally:
            repo.close()
        (self.home / "state" / "server.json").write_text(json.dumps({"port": self.port, "pid": os.getpid()}))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        if self.stopping.is_set():
            return
        self.stopping.set()
        try:
            self.jobs.cancel()
        except Exception:
            pass
        try:
            (self.home / "state" / "server.json").unlink()
        except OSError:
            pass
        self.httpd.shutdown()
