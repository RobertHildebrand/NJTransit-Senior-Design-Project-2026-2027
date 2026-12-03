@echo off
rem Run from source on Windows (no build needed). Needs Python 3.10+.
cd /d "%~dp0"
if not exist .run_env (python -m venv .run_env && call .run_env\Scripts\activate.bat && python -m pip install --upgrade pip && python -m pip install -r requirements.txt) else (call .run_env\Scripts\activate.bat)
python main.py
