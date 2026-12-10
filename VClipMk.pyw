"""VClipMk 1.0.10: Silent GUI launcher (runs via pythonw.exe — zero console windows).

Performs path isolation bootstrap and launcher_check silently in-process before starting the Qt GUI.
If a critical environment problem is detected, shows a native error dialog instead of a console window.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _alert(title: str, message: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
    except Exception:
        pass


def run() -> int:
    sys_drive = os.environ.get("SystemDrive", "C:").rstrip("\\").lower()
    if str(ROOT.drive).lower() == sys_drive:
        _alert("VClipMk — błąd lokalizacji", f"VClipMk nie może działać z dysku systemowego ({sys_drive}).")
        return 1

    try:
        import src  # noqa: F401  (src/paths.py bootstrap + write guard)
        from src import logging_hub as LH
        LH.init_logging()
        LH.install_std_capture()
        LH.log("launcher", "INFO", f"Start VClipMk {src.__version__} (tryb bez konsoli, {Path(sys.executable).name})")
    except Exception as exc:
        _alert("VClipMk — błąd konfiguracji ścieżek", f"Kontrola lokalizacji zapisu nie powiodła się:\n{exc}")
        return 1

    try:
        from src import launcher_check
        rc = launcher_check.main(["--quiet"])
        if rc == 2:
            LH.log("launcher", "ERROR", "Krytyczny problem konfiguracji — szczegóły w logs\\system_check.txt")
            _alert(
                "VClipMk — krytyczny problem konfiguracji",
                "Wykryto krytyczny problem konfiguracji.\nSzczegóły zapisano w logs\\system_check.txt.",
            )
            return 2
    except Exception as exc:
        from src import logging_hub as LH
        LH.log_exception("launcher", "Błąd kontroli startowej", exc)

    from src.gui.app import main as gui_main
    return gui_main()


if __name__ == "__main__":
    raise SystemExit(run())
