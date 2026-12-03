@echo off
rem Builds dist\RiverLINE\RiverLINE.exe. Needs Python 3.10+ on this PC (only on the PC that builds, not on the client's).
cd /d "%~dp0.."
where python >nul 2>nul || (echo Python was not found. Install it from python.org, tick "Add python.exe to PATH", then run this again. & pause & exit /b 1)
python -m venv .build_env || (pause & exit /b 1)
call .build_env\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller || (pause & exit /b 1)
python -m PyInstaller --noconfirm packaging\RiverLINE.spec || (pause & exit /b 1)
powershell -NoProfile -Command "Compress-Archive -Force -Path dist\RiverLINE -DestinationPath dist\RiverLINE-Windows.zip"
echo.
echo Done. Give the client dist\RiverLINE-Windows.zip. They unzip it and double-click RiverLINE.exe.
pause
