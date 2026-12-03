# River LINE Scheduler

A standalone planning tool for the NJ TRANSIT River LINE, built on the senior design team's
timetable model. It runs on Windows and Mac, needs no Excel and no Python on the client's
computer, and works offline.

With it you can:

- **View and compare** schedules: headline measures, a time–distance chart, a vehicle plan,
  station timetable, stop board, gaps and validation results.
- **Annul trips and replan** the rest of the day from a chosen time, optionally with fewer vehicles.
- **Generate a new schedule** from fleet size, headway policy, service hours, demand and optional rules.
- **Load** a schedule from a file and **export** any schedule to Excel or CSV.

## For the person using it

1. Unzip the download.
   - **Windows:** open the `RiverLINE` folder and double-click `RiverLINE.exe`.
   - **Mac:** double-click `RiverLINE.app`.
2. The dashboard opens in your web browser and a small "River LINE Scheduler" window appears.
   Keep that window open while you work. Closing it (or pressing Quit) stops the program.
3. Your schedules are saved automatically in a folder called `RiverLINE_Data` in your home folder.
   To back up or hand over your work, quit the program and copy that folder.

The first time you open it, the computer will warn that the program is from an unidentified
developer, because it is not signed with a paid developer certificate:

- **Windows:** "Windows protected your PC" → **More info** → **Run anyway**.
- **Mac:** right-click the app → **Open** → **Open**. On recent macOS: System Settings →
  Privacy & Security → scroll to the message about RiverLINE → **Open Anyway**.

The dashboard only talks to a program on your own computer (address `127.0.0.1`). Nothing is
sent over the internet.

### The five tabs

| Tab | What it is for |
|---|---|
| Overview | Pick a schedule to view and one to compare with. Six headline measures, headway by period, the inputs behind the schedule, and a table of every saved schedule. |
| Map | The line with trains moving through the day (play, pause, drag the time). Circles show riders waiting at each station, numbers in trains show riders on board, and a chart shows total riders waiting through the day. Tick "Side by side" to watch two schedules together. |
| Schedule | Time–distance chart (where trains meet), vehicle plan, station timetable, stop board, departures and gaps, changes from the parent schedule, validation. |
| Compare | The viewed schedule against the "Compare with" one: counts of unchanged, retimed, annulled, removed and added trains, every measure side by side, gaps through the day, a time–distance chart of the trains that differ, and the list of changes. Opens automatically after a replan. |
| Planner | Retime trains by hand on a time–distance chart: drag a train, or select it and nudge, freeze it, or give it an earliest and latest time. The draft is scored as you go: mean wait, every broken rule in words (click one to find it), red dots at single-track conflicts, and gap strips that darken with rider waiting and turn red when a headway rule breaks. **Quick repair** tries small moves for three seconds. **Reoptimise** finds the best timetable inside your freezes and bounds and shows it as a proposal with the list of differences; adopt it, compare it, or discard it. Save the draft as a schedule when you like it. |
| Annul & replan | Tick the trips to cancel (or none, if only the fleet changes), give a reason and an effective time, optionally reduce the fleet, and replan. The original schedule is kept. When you view a replan, its annulled trips are shown crossed out: untick one to restore it (or tick more) and replan again. |
| New schedule | Enter fleet, headways, hours, demand and rules, then generate. |
| Data & history | Export to Excel or CSV, load a schedule from a file, delete schedules, see every request and its log. |

Times are 24-hour times in the service day (for example `14:30`), not the clock on the computer.

Searches take from one minute (Quick) to ten minutes or more (Standard). You can keep using the
dashboard while one runs, and cancel it. A failed or cancelled search changes nothing.

## While a search runs

The banner (and the Planner) plot two lines: the best timetable found so far and the best that
could still exist. A sentence underneath says what is going on:

- *Looking for a first legal timetable*: nothing found yet.
- *Still finding better timetables*: worth waiting.
- *Mostly proving this one cannot be beaten*: the answer has stopped changing and the proof is
  close. Stopping costs almost nothing.
- *No better timetable for N s, and the proof is not close*: unclear whether waiting will help.

**Stop and keep the best so far** ends the search and uses the timetable it has (after the usual
check). Cancel throws the search away.

## Knowing early that something cannot work

Before any search, the Planner checks what you pinned down: two frozen trains that conflict on
single track or sit too close together, a frozen train in a blocked period, more frozen trains on
the road than vehicles, a train with no legal minute inside its bounds, and headways that cannot
be kept between your bounds. These are listed under "Cannot work as set up" with what to change.
When the cause is a combination the quick check cannot see, the solver usually proves it within a
second or two; Reoptimise then lets trains further from the change move (1 h, 2 h, 4 h, whole day)
before it gives up.

## Prepared answers (hybrid)

Annul & replan first looks in the prepared library (`resources/library/`, or a `library` folder in
the data folder). If the same disruption of the same timetable is there, and it still passes the
full check for the effective time you gave, it is used at once. Otherwise the solver runs. Untick
"Use a prepared answer" to force a fresh search.

## Library edition: one web page, nothing to install

`library/RiverLINE_Library.html` is the dashboard with ready-made answers inside it. Open it by
double-clicking; it also works from an email attachment or any web server. Nothing is solved on
the computer that opens it.

The example holds 112 replans of the 8-vehicle timetable: each of its 98 trips annulled on its
own, and "7 vehicles from hour H" for two hours or to the end of the day (H = 6, 8, ... 18). The
**Disruptions** tab lists them; picking one opens the comparison with the original plan, and the
Map, Schedule and Overview tabs then show that replan. It cannot answer a disruption that is not
in the library.

To rebuild or enlarge it:

```
python tools/build_library.py --jobs 8                    # add --backend gurobi if licensed
python tools/build_static.py --library library.json --out library/RiverLINE_Library.html
```

The example took 7.5 minutes on two cores with the free solver. Every case is checked against the
full model before it is stored. The end-of-day fleet cases are the weakest: on the free solver they
come from splicing in the stored 7-vehicle timetable (see Benchmarks), and "7 vehicles from 06:00"
runs 76 trips where the 7-vehicle timetable itself runs 84. Rebuild those with Gurobi.

## Benchmarks and experiments

`tools/bench_replan.py` runs a fixed set of disruptions through several methods and checks every
answer. Results on the free solver are in `benchmarks/bench_highs_2core.md`; run
`run_gurobi_benchmark.command` (Mac) for Gurobi. In short: the repair MILP solves one or two
annulments to optimality in seconds; a solver-free local search (`app/fastplan.py`) mostly fails on
annulments; splicing stored timetables works for fleet cuts but is usually worse than the MILP;
stronger meet cliques did not help; a CP-SAT model (`app/cpsat.py`) works but is not yet faster.
None of the experimental code is used by the app's Annul & replan button.

## What changed from the Excel version

The timetable model in `riverline/` is the team's code, unchanged. The Excel workbook and the
Windows-only code that drove Excel are gone; a browser dashboard replaces them. Three changes
were made to the application layer (`app/`), all marked with comments in the code:

1. **Replanning now repairs the timetable instead of rebuilding it** (`app/replan.py`).
   The original search rebuilt the whole day from a 5-minute grid. In testing at Quick effort,
   annulling one trip of the 8-vehicle schedule with an 08:00 effective time found no schedule,
   and with a 05:30 effective time it fell back to a plain 30-minute pattern (62 trips, down
   from 98). The repair search kept 96 trips in the 08:00 case. It keeps
   departures before the effective time, opens every minute within an hour of the annulled
   trips and in the reduced-fleet period, and holds other trains at their times if it can. The original search is still
   the fallback, and Standard effort still runs the original rolling-window improvement.
2. **A fleet reduction starts when it can.** The model can withdraw a vehicle only while it is
   standing at a terminal, and the headway policy must still hold. If the reduction is not
   possible at the effective time, the app tries 10 minutes later, up to two hours, and records
   the time it used (see the request log and "Inputs behind this schedule").
3. **Validation now checks blackouts.** `validate_departures` fixed every departure to "runs",
   which overwrote a blackout that had fixed the same minute to "does not run", so a schedule
   that broke a blackout passed. It now reports those departures.

New schedules also start from the best saved schedule that fits the new inputs (adapted around
any new rules), in addition to the original starting points. Without that, a Quick search usually
ended on the 30-minute fallback pattern.

## Limits to know about

- **Riders on the map are illustrative.** The model only has riders per hour by direction. The map
  splits that between stations by 2024 average weekday boardings (Wikipedia, citing NJ TRANSIT;
  no figure for Pennsauken TC) and assumes destinations in proportion to boardings at the stations
  ahead. It is a picture of the schedule's effect, not a ridership forecast.
- **A replan changes as little as it can, but is not guaranteed minimal.** It first holds every
  train outside an hour of the disruption at its time; only if that fails may later trains move
  up to 3 minutes. Standard effort then improves waiting time and can retime more trains.

- **Demand is a placeholder.** The supplied rider rates are an invented peak shape, not NJ TRANSIT
  ridership. Mean wait is a model estimate until real rates are entered.
- **Results are heuristic.** "Optimal" in the Method column refers to the last sub-problem solved,
  not the whole day.
- **Vehicle labels are an assignment, not physical cars.** LRV numbers come from a first-in,
  first-out rule at each terminal. During a fleet reduction the plan never uses more vehicles at
  once than are available, but it does not single out which car is out of service.
- **A vehicle that fails mid-trip is not modelled.** Annul the trips it would have run and reduce
  the fleet; the reduction takes effect when a vehicle is next at a terminal.
- Single cars, full-line trips and fixed running times only. No crews, yard moves, short turns or
  live delays. Pennsauken TC has no time in the supplied running-time profile, so its column is blank.
- **Planner limits.** Trains keep their order within a direction, and each stays inside its own
  window; Quick repair is a heuristic and often cannot untangle single-track conflicts (use
  Reoptimise). Live progress and stop-and-keep need the `highspy` package (bundled in the built
  programs); without it searches still run, without the progress display.
- The free HiGHS solver is used. Tight fleets with extra rules may need Standard effort, and some
  combinations will not solve in the time allowed.

## For whoever maintains it

```
main.py                 start here: server, browser, control window, optimizer child process
app/engine.py           the team's application core (three marked changes)
app/replan.py           repair search for annulments; starting point for new schedules
app/planner.py          hands-on planning: scoring, fast infeasibility check, repair, reoptimise, progress advice
app/library.py          prepared answers: look-up and re-check before use
app/fastplan.py         solver-free checker (used by the Planner); experimental local search and splicing
app/cpsat.py            experimental: replanning as a constraint program (needs `pip install ortools`)
tools/                  bench_replan.py, build_library.py, build_static.py
library/                example library and the one-page library edition
app/exporter.py         dashboard views, Excel/CSV export, schedule and demand import
app/server.py           local web server and request runner
app/workspace.py        data folder and first-run setup
riverline/              the team's timetable model (unchanged)
resources/              base config, line data, station positions and boardings, the eight supplied schedules
web/                    the dashboard (plain HTML, CSS and JavaScript, no libraries): views.js map and comparison, planner.js, library_mode.js
tests/                  test_engine.py (the team's tests, minus the Excel ones), test_app.py
packaging/              build recipe, build scripts, packaged-program smoke test
```

**Run from source** (Python 3.10 or later): double-click `run_mac.command` or `run_windows.bat`,
or run `pip install -r requirements.txt` and then `python main.py`.

**Run the tests:** `python tests/test_engine.py` and `python tests/test_app.py` (about a minute).

**Build the programs.** A Windows program must be built on Windows and a Mac program on a Mac.

- On Windows: double-click `packaging\build_windows.bat` → `dist\RiverLINE-Windows.zip`.
- On a Mac: run `packaging/build_mac.sh` → `dist/RiverLINE.app` and a zip of it.
- On GitHub, without owning either computer: push a change under `riverline_app/` on the
  `riverline-app` branch, or open the **Actions** tab and run **Build River LINE Scheduler**.
  It tests, builds and smoke-tests Windows, Apple Silicon Mac and Intel Mac versions and
  attaches the three zips to the run (workflow: `.github/workflows/build-riverline-app.yml`).

**Change the base inputs or the line.** `RiverLINE_Data/config.yaml` holds the default inputs
for new schedules, and `RiverLINE_Data/data/line.json` holds stations, passing track and running
times. Saved schedules keep the configuration they were made with.

**Use a different data folder:** start with `--home <folder>` or set `RIVERLINE_HOME`.
