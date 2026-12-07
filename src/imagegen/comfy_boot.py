"""Entry point of the VClipMk-managed ComfyUI server (runs in environments/comfyui).

Installs the VClipMk path bootstrap and write guard (src/paths.py) in the
ComfyUI process before ComfyUI starts, so every Python-level write outside
J:\\VClipMk is blocked and logged, exactly as in the other VClipMk workers.

    environments/comfyui/Scripts/python.exe -m src.imagegen.comfy_boot -- <ComfyUI main.py args>
"""
import os
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401  (bootstrap: J:\VClipMk env redirects + write guard)
from src import paths  # noqa: E402

COMFY = paths.ROOT / "engines" / "ComfyUI"


def main():
    argv = sys.argv[1:]
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    os.chdir(COMFY)
    sys.path.insert(0, str(COMFY))
    sys.argv = [str(COMFY / "main.py")] + argv
    runpy.run_path(str(COMFY / "main.py"), run_name="__main__")


if __name__ == "__main__":
    main()
