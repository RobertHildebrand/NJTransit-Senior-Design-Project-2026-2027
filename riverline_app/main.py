"""River LINE Scheduler - start here.

Double-click the packaged program (or run `python main.py`). It starts a small
server on this computer only, opens the dashboard in your web browser, and shows
a small control window. Close that window (or press Quit) to stop the program.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def run_job(home: Path, jid: str) -> int:
    """Child process: run one optimizer request and write its log."""
    from app import engine
    engine.ROOT = home
    log_path = home / "state" / f"job_{jid}.log"
    with log_path.open("w", encoding="utf-8") as f:
        def log(s):
            f.write(str(s).rstrip("\n") + "\n")
            f.flush()
        try:                      # live progress for every solve in this request, and "stop but keep the best"
            from app import planner
            from riverline.milp import MILP
            planner.install_progress(MILP, home / "state", jid)
        except Exception:
            pass
        try:
            snap = engine.execute_job(home, jid, log=log)
            log(f"Saved scenario: {snap['name']}")
            return 0
        except Exception as e:
            log("FAILED: " + str(e))
            return 1


def already_running(home: Path):
    try:
        info = json.loads((home / "state" / "server.json").read_text())
        url = f"http://127.0.0.1:{int(info['port'])}/"
        with urllib.request.urlopen(url + "api/ping", timeout=1.5) as r:
            if json.loads(r.read()).get("app") == "riverline":
                return url
    except Exception:
        pass
    return None


def control_window(app, home: Path) -> bool:
    """Small window so the user can see the program is running and quit it.
    Returns False if no display toolkit is available."""
    try:
        import tkinter as tk
    except Exception:
        return False
    try:
        root = tk.Tk()
    except Exception:
        return False
    from app import workspace
    root.title(workspace.APP_NAME)
    root.resizable(False, False)
    frame = tk.Frame(root, padx=22, pady=18)
    frame.pack()
    tk.Label(frame, text=workspace.APP_NAME, font=("Helvetica", 15, "bold")).pack(anchor="w")
    tk.Label(frame, justify="left", wraplength=360, pady=8,
             text="The dashboard is open in your web browser.\n"
                  "Keep this window open while you work. Closing it stops the program.").pack(anchor="w")
    tk.Label(frame, text=f"Schedules are saved in:\n{home}", justify="left", fg="#555555",
             wraplength=360).pack(anchor="w", pady=(0, 12))
    row = tk.Frame(frame)
    row.pack(anchor="w")
    tk.Button(row, text="Open dashboard", width=16, command=lambda: webbrowser.open(app.url)).pack(side="left")
    tk.Button(row, text="Quit", width=10, command=lambda: finish()).pack(side="left", padx=8)

    def finish():
        app.stop()
        root.destroy()

    def watch():
        if app.stopping.is_set():
            root.destroy()
        else:
            root.after(500, watch)

    root.protocol("WM_DELETE_WINDOW", finish)
    root.after(500, watch)
    root.mainloop()
    return True


def main() -> int:
    multiprocessing.freeze_support()
    ap = argparse.ArgumentParser(description="River LINE Scheduler")
    ap.add_argument("--home", help="data folder (default: RiverLINE_Data in your home folder)")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-browser", action="store_true", help="do not open the dashboard automatically")
    ap.add_argument("--no-window", action="store_true", help="run without the control window")
    ap.add_argument("--run-job", help=argparse.SUPPRESS)
    ap.add_argument("--plan-job", help=argparse.SUPPRESS)
    args = ap.parse_args()

    from app import workspace
    home = Path(args.home).expanduser().resolve() if args.home else workspace.default_home()

    if args.run_job:
        return run_job(home, args.run_job)
    if args.plan_job:
        from app import planner
        return planner.run_optimise(home, args.plan_job)

    try:
        home.mkdir(parents=True, exist_ok=True)
        url = already_running(home)
        if url:                                   # second double-click: reuse the running program
            if not args.no_browser:
                webbrowser.open(url)
            return 0
        home = workspace.prepare(home)
        from app.server import App
        app = App(home, args.port)
        app.serve()
    except Exception as e:
        detail = traceback.format_exc()
        try:
            (home / "state").mkdir(parents=True, exist_ok=True)
            (home / "state" / "startup_error.log").write_text(detail, encoding="utf-8")
        except Exception:
            pass
        try:
            import tkinter as tk
            from tkinter import messagebox
            w = tk.Tk()
            w.withdraw()
            messagebox.showerror(workspace.APP_NAME, f"Could not start.\n\n{e}\n\nDetails: {home / 'state' / 'startup_error.log'}")
            w.destroy()
        except Exception:
            if sys.stderr:
                sys.stderr.write(detail)
        return 1

    if sys.stdout:
        print(f"{workspace.APP_NAME} running at {app.url}\nData folder: {home}", flush=True)
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(app.url)).start()

    if args.no_window or not control_window(app, home):
        # No window available: stop on Ctrl+C, the Quit button in the dashboard,
        # or after the dashboard has been closed for 15 minutes with nothing running.
        try:
            while not app.stopping.is_set():
                time.sleep(0.5)
                if not args.no_window and time.time() - app.last_seen > 900 and not app.jobs.poll():
                    app.stop()
        except KeyboardInterrupt:
            app.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
