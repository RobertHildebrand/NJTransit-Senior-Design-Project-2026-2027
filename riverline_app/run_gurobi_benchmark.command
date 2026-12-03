#!/bin/bash
# Runs the replanning benchmark with Gurobi on this Mac. Double-click to start.
# Results: bench_results_gurobi.md / .json and bench_gurobi.log in this folder.
cd "$(dirname "$0")"
exec > >(tee bench_gurobi.log) 2>&1
echo "River LINE replanning benchmark (Gurobi)  $(date)"
NEED='import gurobipy, numpy, scipy, yaml, openpyxl'
PY=""
for cand in python3 "$HOME/anaconda3/bin/python" "$HOME/opt/anaconda3/bin/python" /opt/anaconda3/bin/python "$HOME/miniconda3/bin/python" /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "$NEED" 2>/dev/null; then PY="$cand"; break; fi
done
if [ -z "$PY" ]; then
  echo "No Python with gurobipy found; creating a private environment in .bench_env (one-time, needs internet)..."
  BASE=python3; command -v python3 >/dev/null 2>&1 || BASE="$HOME/anaconda3/bin/python"
  "$BASE" -m venv .bench_env && source .bench_env/bin/activate && python -m pip install -q --upgrade pip && python -m pip install -q -r requirements.txt gurobipy || { echo "SETUP FAILED"; echo "BENCH_DONE setup_failed"; read -n 1 -s -r -p "Press any key to close"; exit 1; }
  PY=python
fi
echo "Using: $PY  ($("$PY" --version 2>&1))"
"$PY" - <<'PYEOF'
import gurobipy as gp, platform, os
print("Gurobi", ".".join(map(str, gp.gurobi.version())), "|", platform.platform(), "|", os.cpu_count(), "cores")
try:
    m = gp.Model(); x = m.addVars(2500, vtype="B"); m.addConstr(x.sum() <= 5); m.setParam("OutputFlag", 0); m.optimize()
    print("Licence check: full-size models OK")
except gp.GurobiError as e:
    print("LICENCE PROBLEM:", e); print("The benchmark models have 5,000-15,000 variables; a size-limited licence cannot run them.")
    raise SystemExit(3)
PYEOF
if [ $? -ne 0 ]; then echo "BENCH_DONE licence_problem"; read -n 1 -s -r -p "Press any key to close"; exit 1; fi
"$PY" tools/bench_replan.py --backend gurobi --limit 30
echo "BENCH_DONE exit=$?  $(date)"
read -n 1 -s -r -p "Finished. Press any key to close this window."
