#!/bin/bash
# Builds dist/RiverLINE.app. Needs Python 3.10+ on this Mac (only on the Mac that builds, not on the client's).
set -e
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
"$PY" -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10 or later is required"'
"$PY" -c 'import tkinter' 2>/dev/null || echo "Note: this Python has no tkinter; the app will run without its small control window (use Quit in the dashboard)."
"$PY" -m venv .build_env
source .build_env/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm packaging/RiverLINE.spec
(cd dist && ditto -c -k --keepParent RiverLINE.app "RiverLINE-Mac-$(uname -m).zip")
echo
echo "Done. dist/RiverLINE.app is the app; dist/RiverLINE-Mac-$(uname -m).zip is the copy to hand over."
