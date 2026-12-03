#!/bin/bash
# Run from source on a Mac (no build needed). Double-click this file.
cd "$(dirname "$0")"
PY=${PYTHON:-python3}
if [ ! -d .run_env ]; then
  "$PY" -m venv .run_env && source .run_env/bin/activate && python -m pip install --upgrade pip && python -m pip install -r requirements.txt
else
  source .run_env/bin/activate
fi
python main.py
