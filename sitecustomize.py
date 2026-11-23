"""GNSS monitor launcher.

This file is intentionally runnable from VS Code. Python may also import a
module named ``sitecustomize`` automatically, so the GUI is started only when
this file is executed directly.
"""
from pathlib import Path
import runpy
import sys
import traceback

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def main():
    runpy.run_path(str(ROOT / "app.py"), run_name="__main__")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        input("上位机启动失败，按回车退出……")
