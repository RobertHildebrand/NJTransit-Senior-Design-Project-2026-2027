# PyInstaller build recipe. Run from the project folder:
#     pyinstaller --noconfirm packaging/RiverLINE.spec
# Produces dist/RiverLINE/ (Windows: RiverLINE.exe inside) and, on a Mac, dist/RiverLINE.app.
import sys
from pathlib import Path

root = Path(SPECPATH).parent

a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    datas=[(str(root / "web"), "web"), (str(root / "resources"), "resources")],
    hiddenimports=["app.engine", "app.exporter", "app.replan", "app.fastplan", "app.planner", "app.library", "highspy", "app.server", "app.workspace",
                   "riverline.constraints", "riverline.objectives"],
    excludes=["ortools", "matplotlib", "pandas", "IPython", "pytest", "PyQt5", "PySide6", "gurobipy"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="RiverLINE",
          console=False,            # no black terminal window; the app shows its own small window
          upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="RiverLINE", upx=False)
if sys.platform == "darwin":
    app = BUNDLE(coll, name="RiverLINE.app", icon=None, bundle_identifier="edu.vt.ise.riverline",
                 info_plist={"CFBundleDisplayName": "River LINE Scheduler", "CFBundleShortVersionString": "1.3.0",
                             "NSHighResolutionCapable": True})
