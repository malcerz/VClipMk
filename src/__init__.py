# VClipMk: every process that imports ``src`` gets the project-only paths
# (J:\VClipMk), the environment redirects and the write guard (src/paths.py).
from src import paths as _paths

_paths.bootstrap()
ROOT = _paths.ROOT
__version__ = '1.0.11'
