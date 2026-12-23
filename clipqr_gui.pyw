"""Windows launcher for the ClipQR widget. Opens without a console window."""

import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().with_name("clipqr_gui.py")), run_name="__main__")
