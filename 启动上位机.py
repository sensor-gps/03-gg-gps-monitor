"""Launch the GNSS monitor from the project root.

Run this file with Python, or double-click 启动上位机.bat on Windows.
"""
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
runpy.run_path(str(ROOT / "app.py"), run_name="__main__")
