# Replanning benchmark, free solver (HiGHS via SciPy)

Run on a 2-core cloud machine, 3 Dec 2026, base timetable `optimized_8_LRV` (98 trips, wait objective 84,015).
Each cell: seconds · rider-wait objective (lower is better) · trips run · departures kept at their original minute.
MILP time limit 30 s per solve (the app's own method uses 45 s and may try several models). Every answer was checked with the full model.

| Disruption | app (repair MILP) | local search / splice | LS then tight MILP | zone MILP | zone MILP + cliques |
|---|---|---|---|---|---|
| annul 1 from 08:00: NB 09:14 | 3.1s · 85,541 · 96 trips · 86 kept | 5.3s · no legal timetable | 5.6s · no legal timetable | 3.0s · 85,541 · 96 trips · 86 kept | 3.5s · 85,578 · 96 trips · 88 kept |
| annul 1 from 08:00: SB 10:21 | 6.1s · 85,420 · 96 trips · 86 kept | 4.3s · no legal timetable | 4.3s · no legal timetable | 16.9s · 85,420 · 96 trips · 90 kept | 20.9s · 85,420 · 96 trips · 90 kept |
| annul 1 from 06:00: NB 07:05 | 3.5s · 85,473 · 97 trips · 85 kept | 4.5s · no legal timetable | 4.9s · no legal timetable | 3.5s · 85,473 · 97 trips · 85 kept | 5.0s · 85,473 · 97 trips · 85 kept |
| annul 1 from 12:00: SB 13:02 | 4.0s · 85,577 · 96 trips · 88 kept | 0.2s · 85,647 · 96 trips · 85 kept | 0.4s · 85,621 · 96 trips · 85 kept | 17.0s · 85,577 · 96 trips · 88 kept | 15.8s · 85,574 · 96 trips · 89 kept |
| annul 1 from 15:00: NB 16:20 | 4.4s · 86,051 · 96 trips · 87 kept | 4.2s · no legal timetable | 4.1s · no legal timetable | 16.1s · 86,051 · 96 trips · 87 kept | 15.9s · 86,051 · 96 trips · 88 kept |
| annul 1 from 17:00: SB 18:11 | 1.4s · 85,433 · 96 trips · 91 kept | 2.9s · no legal timetable | 3.5s · no legal timetable | 1.6s · 85,433 · 96 trips · 91 kept | 3.0s · 85,433 · 96 trips · 90 kept |
| annul 2 from 08:00: NB 09:14, SB 09:38 | 8.0s · 85,534 · 96 trips · 86 kept | 6.8s · no legal timetable | 6.7s · no legal timetable | 7.3s · 85,534 · 96 trips · 86 kept | 8.1s · 85,534 · 96 trips · 86 kept |
| annul 2 from 12:00: NB 13:00, NB 13:42 | 12.2s · 87,165 · 94 trips · 84 kept | 7.9s · 87,633 · 94 trips · 41 kept | 18.6s · 86,824 · 94 trips · 42 kept | 23.1s · 87,165 · 94 trips · 84 kept | 19.6s · 87,165 · 94 trips · 84 kept |
| annul 3 from 15:00: NB 15:38, SB 16:03, NB 17:02 | 15.8s · 88,195 · 94 trips · 79 kept | 5.3s · no legal timetable | 5.4s · no legal timetable | 30.1s · 88,195 · 94 trips · 79 kept | 30.1s · 88,159 · 94 trips · 77 kept |
| annul 4 from 06:30 (2 NB, 2 SB) | 90.3s · 87,355 · 94 trips · 75 kept | 5.9s · no legal timetable | 5.7s · no legal timetable | 30.1s · no legal timetable | 30.4s · no legal timetable |
| fleet 7 from 08:00 to 12:00 | 91.8s · 87,657 · 94 trips · 77 kept | 50.8s · 87,860 · 94 trips · 75 kept | 80.9s · 87,164 · 94 trips · 40 kept | 30.1s · 87,675 · 94 trips · 77 kept | 30.2s · no legal timetable |
| fleet 7 from 12:00 to 16:00 | 90.3s · 86,872 · 94 trips · 75 kept | 12.8s · 91,424 · 90 trips · 45 kept | 24.0s · 90,908 · 90 trips · 43 kept | 30.1s · 87,143 · 94 trips · 75 kept | 30.2s · no legal timetable |

Not completed: the three longer fleet cases (7 vehicles from 15:00 and from 06:30 to end of day, 6 vehicles 08:00-11:00). The app's method was stopped after about 15 minutes on the first of them.

## What it shows

- **Annulling one or two trips** is solved to optimality in 1-23 s by the repair MILP. This is the method the app uses.
- **Solver-free local search** (shift / insert / delete / block-shift moves with a 0.1 ms feasibility check) found a legal timetable in only 2 of 10 annulment cases. Single-track meets couple the trains too tightly for small moves. Note: these runs started from a timetable that still contained the annulled trip (since fixed in the script), which made the search's job harder.
- **Fleet reductions**: splicing in the stored 7-vehicle timetable and repairing the joins is legal and sometimes quicker, but the 30 s MILP gave a better timetable in the 12:00-16:00 case (94 trips against 90).
- **Stronger meet cliques** (an interval of NB against an interval of SB departures) gave no speed-up and in two fleet cases the solver found nothing within the limit.
- The LP relaxation is already tight: 0.2% gap on a one-trip annulment, 1.7% on a four-hour fleet reduction.

## CP-SAT prototype (app/cpsat.py)

One departure-time variable per train instead of one binary per minute. Tested on two annulments while another job was using both cores, so timings are pessimistic:

| Disruption | CP-SAT | HiGHS repair MILP |
|---|---|---|
| annul NB 09:14 from 08:00 | 22 s, 87,537 (proven optimal for its own search space) | 3 s, 85,541 |
| annul SB 10:21 from 08:00 | 30 s limit, 85,504 | 6-17 s, 85,420 |

It is slower here, and its search space is narrower (each train may move at most 25 minutes and trains are never relocated), which is why its optimum is worse in the first case. OR-Tools 9.15 also crashed on the reservoir constraint, so vehicles are modelled with a counting rule instead. Not yet a win; worth a fair run on a machine with more cores.

## Gurobi

Run `run_gurobi_benchmark.command` (Mac) or `python tools/bench_replan.py --backend gurobi`. Results are written to `bench_results_gurobi.md`.
