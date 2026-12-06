"""Keep Windows from idle-sleeping while an analysis runs.

SetThreadExecutionState applies to the calling thread, so the request is set
and cleared in the thread that runs the analysis. It blocks idle sleep only;
the display may still turn off, and an explicit Sleep or closed lid still
sleeps. No system settings are changed.
"""
import contextlib
import sys

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


@contextlib.contextmanager
def keep_awake():
    active = False
    if sys.platform == "win32":
        try:
            import ctypes
            active = bool(ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))
        except Exception:  # noqa: BLE001 - best effort, never block the analysis
            active = False
    try:
        yield active
    finally:
        if active:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
