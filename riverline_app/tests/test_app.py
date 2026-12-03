"""Tests for the standalone app layer: data folder, import/export, web API, repair replanning."""
import io, json, sys, tempfile, time, unittest, urllib.error, urllib.request, zipfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from app import engine, exporter, workspace
from app.server import App
from riverline.line import Line


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.home = workspace.prepare(Path(cls.temp.name) / "data folder")     # a space in the path on purpose
        cls.app = App(cls.home); cls.app.serve()

    @classmethod
    def tearDownClass(cls):
        cls.app.stop(); cls.temp.cleanup()

    def call(self, path, body=None, headers=None):
        h = {"X-RiverLINE": "1", **(headers or {})} if body is not None else (headers or {})
        req = urllib.request.Request(self.app.url.rstrip("/") + path, data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_01_first_run_seeds_eight_scenarios(self):
        repo = engine.Repository(self.home)
        try:
            self.assertEqual(len(repo.names()), 8)
            rows = {r["name"]: r for r in exporter.summary_rows(repo)}
        finally:
            repo.close()
        self.assertEqual(rows["optimized_8_LRV"]["trips"], 98); self.assertEqual(rows["optimized_8_LRV"]["wait"], 9.94)
        for f in ("config.yaml", "data/line.json", "state/workspace.sqlite"):
            self.assertTrue((self.home / f).exists())

    def test_02_state_and_scenario_view(self):
        code, body = self.call("/api/state"); self.assertEqual(code, 200)
        st = json.loads(body); self.assertEqual(len(st["scenarios"]), 8); self.assertIsNone(st["running"])
        self.assertEqual(st["defaults"]["inputs"]["fleet"], 8)
        code, body = self.call("/api/scenario?name=NJT%20Gaps"); v = json.loads(body)
        self.assertEqual(len(v["trips"]), 77); self.assertEqual(len(v["stations"]), 21); self.assertEqual(len(v["issues"]), 4)
        self.assertEqual(self.call("/api/scenario?name=nope")[0], 400)
        self.assertEqual(len(v["geo"]["stations"]), 21); self.assertGreater(len(v["geo"]["shape"]), 100)      # map data
        self.assertEqual(sum(s["weekday_boardings"] or 0 for s in v["geo"]["stations"]), 5573)
        self.assertEqual(v["annulled_trips"], []); self.assertEqual(v["request"], {})

    def test_03_local_only(self):
        self.assertEqual(self.call("/api/ping", headers={"Host": "example.com"})[0], 403)
        req = urllib.request.Request(self.app.url + "api/cancel", data=b"{}")            # no X-RiverLINE header
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 403)
        self.assertEqual(self.call("/../config.yaml")[0], 404)

    def test_04_exports(self):
        from openpyxl import load_workbook
        code, body = self.call("/api/export.xlsx?name=optimized_8_LRV"); self.assertEqual(code, 200)
        wb = load_workbook(io.BytesIO(body))
        self.assertEqual(wb.sheetnames, ["Summary", "Timetable", "Vehicle plan", "Departures", "Validation"])
        self.assertEqual(wb["Timetable"].max_row, 99); self.assertEqual(wb["Vehicle plan"].max_row, 99)
        code, body = self.call("/api/export.zip?name=optimized_8_LRV")
        names = zipfile.ZipFile(io.BytesIO(body)).namelist()
        self.assertIn("optimized_8_LRV/timetable.csv", names); self.assertIn("optimized_8_LRV/config.yaml", names)

    def test_05_import_round_trip_and_formats(self):
        z = zipfile.ZipFile(io.BytesIO(self.call("/api/export.zip?name=optimized_7_LRV")[1]))
        dep, cfg, tt = (z.read("optimized_7_LRV/" + n).decode() for n in ("departures.json", "config.yaml", "timetable.csv"))
        code, body = self.call("/api/import", {"name": "copy_json", "departures": dep, "config": cfg}); self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["issues"], 0)
        code, body = self.call("/api/import", {"name": "copy_csv", "departures": tt, "filename": "timetable.csv"}); self.assertEqual(code, 200, body)
        repo = engine.Repository(self.home)
        try:
            a, b, c = (repo.get(n) for n in ("optimized_7_LRV", "copy_json", "copy_csv"))
        finally:
            repo.close()
        self.assertEqual(a["departures"], b["departures"]); self.assertEqual(a["departures"], c["departures"])
        self.assertEqual(b["metrics"]["avg_wait_per_rider_min"], a["metrics"]["avg_wait_per_rider_min"])
        simple = "direction,depart\n" + "\n".join(f"NB,{6+i//2:02d}:{30*(i%2):02d}" for i in range(30)) + "\n" + "\n".join(f"SB,{6+i//2:02d}:{30*(i%2):02d}" for i in range(30))
        self.assertEqual(len(exporter.parse_departures(simple)["N"]), 30)
        self.assertEqual(self.call("/api/import", {"name": "copy_json", "departures": dep})[0], 400)       # duplicate name
        self.assertEqual(self.call("/api/import", {"name": "bad name", "departures": dep})[0], 400)
        self.assertEqual(self.call("/api/import", {"name": "empty", "departures": ""})[0], 400)
        self.assertEqual(self.call("/api/delete", {"name": "copy_csv"})[0], 200)

    def test_06_demand_csv_and_input_errors(self):
        code, body = self.call("/api/demand-csv", {"text": "direction,start,riders\nNB,05:30,100\nSB,05:30,90\n"})
        self.assertEqual(json.loads(body)["demand"], [["NB", "05:30", 100.0], ["SB", "05:30", 90.0]])
        self.assertEqual(self.call("/api/demand-csv", {"text": "X,05:30,1"})[0], 400)
        d = json.loads(self.call("/api/state")[1])["defaults"]
        code, body = self.call("/api/generate", {"name": "x1", "inputs": {**d["inputs"], "max_gap": 5}, "demand": d["demand"], "rules": []})
        self.assertEqual(code, 400); self.assertIn("headway", json.loads(body)["error"].lower())
        code, body = self.call("/api/annul", {"name": "x2", "base": "optimized_8_LRV", "selected": [], "options": {"effective_time": "08:00", "reason": "r"}})
        self.assertEqual(code, 400)
        self.assertIsNone(json.loads(self.call("/api/state")[1])["running"])          # nothing was queued

    def test_07_fleet_change_time(self):
        repo = engine.Repository(self.home)
        try:
            src = repo.get("optimized_8_LRV")
        finally:
            repo.close()
        line = Line(self.home / "data/line.json")
        self.assertIsNone(exporter.fleet_change_time(src, line, {"effective_time": "08:00", "remaining_vehicles": 0}))
        self.assertEqual(exporter.fleet_change_time(src, line, {"effective_time": "05:30", "remaining_vehicles": 7}), "05:30")
        self.assertGreaterEqual(exporter.fleet_change_time(src, line, {"effective_time": "08:00", "remaining_vehicles": 6}), "08:01")

    def test_08_midday_annulment_is_repaired_not_rebuilt(self):
        """The original search fails here; the repair search must keep the timetable."""
        repo = engine.Repository(self.home)
        try:
            src = repo.get("optimized_8_LRV")
            victim = next(t for t in src["departures"]["N"] if t >= 9 * 60)
            jid = repo.queue("Annul selected trips", {"name": "midday_repair", "base": "optimized_8_LRV", "selected": [f"optimized_8_LRV|N|{victim}"],
                             "options": {"reason": "test", "effective_time": "08:00", "remaining_vehicles": 0, "restore_time": "", "maximum_gap": 0, "blackout_minutes": 1, "effort": "quick"}})
        finally:
            repo.close()
        r = engine.execute_job(self.home, jid, log=lambda s: None)
        self.assertNotIn(victim, r["departures"]["N"])
        for d in "NS":
            self.assertEqual([t for t in r["departures"][d] if t < 480], [t for t in src["departures"][d] if t < 480])
        self.assertGreaterEqual(sum(r["metrics"]["trips"].values()), 94)        # 97 possible; a 30-minute rebuild gives 62
        self.assertEqual(r["metrics"]["single_track_conflicts"], 0); self.assertLessEqual(r["metrics"]["max_gap_min"], 30)
        self.assertFalse(engine.validate_departures(Line(self.home / "data/line.json"), r["config"], r["departures"]))
        # least disruption: with one trip annulled, most other trains keep their exact times
        same = sum(len(set(r["departures"][d]) & set(src["departures"][d])) for d in "NS")
        self.assertGreaterEqual(same, 80)
        # the request is stored, and the annulled trip is reported, so the replan can be revised (un-annulled) later
        v = json.loads(self.call("/api/scenario?name=midday_repair")[1])
        self.assertEqual(v["request"]["effective_time"], "08:00"); self.assertEqual(v["annulled_trips"], [{"key": f"optimized_8_LRV|N|{victim}", "dir": "NB", "dep": victim}])

    def test_09_fast_checker_agrees_with_model(self):
        """The solver-free checker (app/fastplan.py) must price and judge timetables like the real model."""
        from app.fastplan import Oracle
        repo = engine.Repository(self.home)
        try:
            good, bad = repo.get("optimized_8_LRV"), repo.get("NJT Gaps")
        finally:
            repo.close()
        line = Line(self.home / "data/line.json")
        o = Oracle(line, good["config"])
        self.assertEqual(o.violation(good["departures"]), 0)
        self.assertAlmostEqual(o.cost(good["departures"]) / 84015, 1, places=3)
        self.assertGreater(Oracle(line, bad["config"]).violation(bad["departures"]), 0)
        moved = {"N": sorted(set(good["departures"]["N"]) - {good["departures"]["N"][20]} | {good["departures"]["N"][20] + 4}), "S": good["departures"]["S"]}
        self.assertEqual(o.violation(moved) == 0, not engine.validate_departures(line, good["config"], moved))

    def test_10_fleet_cut_without_annulling_a_trip(self):
        repo = engine.Repository(self.home)
        try:
            src = repo.get("optimized_8_LRV")
        finally:
            repo.close()
        cfg, dep, cutoff, sel = engine.prepare_annulment(src, [], {"reason": "one car short", "effective_time": "14:00", "remaining_vehicles": 7, "restore_time": "16:00", "fleet_from": "14:20"})
        self.assertEqual(sel, []); self.assertEqual(cfg["constraints"]["fleet"]["availability"], [{"from": "14:20", "vehicles": 7}, {"from": "16:00", "vehicles": 8}])
        with self.assertRaises(ValueError):
            engine.prepare_annulment(src, [], {"reason": "x", "effective_time": "14:00"})

    def test_11_library_page_is_self_contained(self):
        import subprocess
        tmp = Path(self.temp.name)
        r = subprocess.run([sys.executable, str(ROOT / "tools/build_library.py"), "--small", "--kinds", "annul", "--jobs", "1", "--out", str(tmp / "lib.json")], capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertIn("4/4 cases solved", r.stdout)
        r = subprocess.run([sys.executable, str(ROOT / "tools/build_static.py"), "--library", str(tmp / "lib.json"), "--out", str(tmp / "lib.html")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        html = (tmp / "lib.html").read_text(encoding="utf-8")
        self.assertIn("window.RL_LIBRARY=", html); self.assertNotIn('<script src=', html); self.assertNotIn('<link rel="stylesheet"', html)
        self.assertEqual(html.count('"kind":"annul"'), 4)

    def _plan(self, name="optimized_8_LRV"):
        v = json.loads(self.call("/api/scenario?name=" + name)[1])
        return {"base": name, "slack": 25, "may_drop": False, "scope": "near", "removed": [],
                "trips": [{"id": i, "dir": "N" if t["dir"] == "NB" else "S", "dep": t["dep"], "orig": t["dep"], "frozen": False, "lo": None, "hi": None} for i, t in enumerate(v["trips"])]}

    def test_12_planner_evaluate_and_fast_infeasibility(self):
        plan = self._plan()
        e = json.loads(self.call("/api/plan/evaluate", {"plan": plan})[1])
        self.assertTrue(e["legal"]); self.assertEqual(e["cost"], 84015); self.assertEqual(e["issues"], []); self.assertEqual(e["blockers"], [])
        t = next(x for x in plan["trips"] if x["dir"] == "S" and x["dep"] >= 13 * 60); t["dep"] -= 7; t["frozen"] = True
        e = json.loads(self.call("/api/plan/evaluate", {"plan": plan})[1])
        self.assertFalse(e["legal"]); kinds = {i["kind"] for i in e["issues"]}
        self.assertIn("meet", kinds); self.assertIn("gap_short", kinds)
        meet = next(i for i in e["issues"] if i["kind"] == "meet")
        self.assertIn("single track between", meet["text"]); self.assertIsNotNone(meet["mp"])
        self.assertGreater(len(e["held"]), 40)                      # trains far from the change are held
        other = next(x for x in plan["trips"] if x["dir"] == "N" and x["dep"] == meet["nb"]); other["frozen"] = True
        e = json.loads(self.call("/api/plan/evaluate", {"plan": plan})[1])
        self.assertTrue(any("conflict on single track" in b["text"] for b in e["blockers"]))        # two frozen trains that cannot both run

    def test_13_planner_reoptimise_respects_freeze_and_reports_progress(self):
        from app import planner
        plan = self._plan()
        t = next(x for x in plan["trips"] if x["dir"] == "S" and x["dep"] >= 13 * 60); t["dep"] -= 3; t["frozen"] = True; pinned = t["dep"]
        rid = json.loads(self.call("/api/plan/optimise", {"plan": plan, "limit": 120})[1])["id"]
        for _ in range(200):
            s = json.loads(self.call("/api/plan/status?id=" + rid)[1])
            if not s["running"]:
                break
            time.sleep(1)
        res = s["result"]; self.assertTrue(res["ok"], res)
        self.assertTrue(res["evaluation"]["legal"]); self.assertIn(pinned, [x["dep"] for x in res["plan"]["trips"] if x["dir"] == "S" and x["frozen"]])
        for x in res["plan"]["trips"]:                                   # nobody moved further than allowed
            if x["orig"] is not None and not x["frozen"]:
                self.assertLessEqual(abs(x["dep"] - next(o["dep"] for o in plan["trips"] if o["id"] == x["id"])), 25)
        self.assertTrue(s["points"]); self.assertEqual(s["advice"]["state"], "done"); self.assertEqual(res["reach"], 120)   # one hour was proven impossible, so it widened
        code, body = self.call("/api/plan/save", {"plan": res["plan"], "name": "from_planner", "reason": "test"}); self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["issues"], 0)
        # the advice text distinguishes "still improving" from "only proving"
        self.assertEqual(planner.advise([[1, None, None]], True)["state"], "searching")
        self.assertEqual(planner.advise([[1, 100.0, 90.0], [2, 95.0, 90.0]], True)["state"], "improving")
        self.assertEqual(planner.advise([[1, 100.0, 99.5]] + [[t, 100.0, 99.6] for t in range(2, 40)], True)["state"], "proving")
        self.assertEqual(planner.advise([[1, 100.0, 80.0]] + [[t, 100.0, 80.5] for t in range(2, 40)], True)["state"], "stalled")

    def test_14_prepared_answer_is_used_and_checked(self):
        v = json.loads(self.call("/api/scenario?name=optimized_8_LRV")[1])
        key = next(t["key"] for t in v["trips"] if t["dir"] == "NB" and t["dep"] >= 9 * 60)
        opts = {"reason": "library test", "effective_time": "08:30", "remaining_vehicles": 0, "restore_time": "", "maximum_gap": 0, "blackout_minutes": 1, "effort": "quick"}
        code, body = self.call("/api/annul", {"name": "lib_hit", "base": "optimized_8_LRV", "selected": [key], "options": opts}); r = json.loads(body)
        self.assertEqual(code, 200, body); self.assertTrue(r.get("library"), r)
        snap = json.loads(self.call("/api/scenario?name=lib_hit")[1])
        self.assertEqual(snap["issues"], []); self.assertEqual(snap["parent"], "optimized_8_LRV"); self.assertIn("Prepared in advance", snap["provenance"])
        # an effective time after the prepared plan already changed something must not use it
        late = {**opts, "effective_time": hhmm_(int(key.rsplit("|", 1)[1]) - 2)}
        code, body = self.call("/api/annul", {"name": "lib_late", "base": "optimized_8_LRV", "selected": [key], "options": late}); r = json.loads(body)
        self.assertEqual(code, 200, body); self.assertFalse(r.get("library"), r); self.assertIn("job", r)
        self.call("/api/cancel", {})


def hhmm_(m):
    return f"{m // 60:02d}:{m % 60:02d}"


if __name__ == "__main__":
    unittest.main(verbosity=2)
