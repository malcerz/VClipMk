import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401  (src/paths.py: J:\VClipMk paths, env redirects, write guard)
from src.gui.app import main  # noqa: E402

if __name__ == '__main__':
    raise SystemExit(main())
