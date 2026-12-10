"""VClipMk 1.0.10: Central logging hub (rotating disk log + bounded in-memory ring buffer + live GUI subscribers).

All application modules, worker stdout/stderr streamers, FFmpeg invocations, and GUI events write here.
Disk logs are stored strictly inside ``J:\\VClipMk\\logs\\vclipmk.log`` with rotation (5 MB x 5 backups).
Secrets and tokens are automatically redacted before writing to memory or disk.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable

from src import paths

LOG_DIR = paths.ROOT / "logs"
MAIN_LOG_FILE = LOG_DIR / "vclipmk.log"
MAX_MEMORY_ENTRIES = 5000
MAX_FILE_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 5

LEVEL_ORDER = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}

_SECRET_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\b(hf_[A-Za-z0-9]{10,})\b"), "[REDACTED_HF_TOKEN]"),
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{12,})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"((?:api[_-]?key|token|password|passwd|secret|authorization)\s*[=:]\s*)([^\s,;\"']{4,})", re.IGNORECASE),
     r"\1[REDACTED]"),
]


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


@dataclass(frozen=True)
class LogEntry:
    timestamp: str
    level: str
    module: str
    message: str

    def format_line(self) -> str:
        return f"{self.timestamp} | {self.level:<7s} | {self.module} | {self.message}"


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        redacted = redact_secrets(msg)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
        return True


class _MemoryAndDispatchHandler(logging.Handler):
    def __init__(self, maxlen: int = MAX_MEMORY_ENTRIES):
        super().__init__(level=logging.DEBUG)
        self._lock = threading.RLock()
        self._entries: deque[LogEntry] = deque(maxlen=maxlen)
        self._modules: set[str] = set()
        self._subscribers: list[Callable[[LogEntry], None]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.created))
            ts_ms = f"{ts}.{int(record.msecs):03d}"
            lvl = record.levelname if record.levelname in LEVEL_ORDER else "INFO"
            mod = record.name
            if mod.startswith("vclipmk."):
                mod = mod[len("vclipmk."):]
            elif mod == "vclipmk":
                mod = "app"
            msg = record.getMessage()
            if record.exc_info and not record.exc_text:
                record.exc_text = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            if record.exc_text:
                msg = f"{msg}\n{record.exc_text}" if msg else record.exc_text
            msg = redact_secrets(msg)
            entry = LogEntry(timestamp=ts_ms, level=lvl, module=mod, message=msg)
            with self._lock:
                self._entries.append(entry)
                self._modules.add(mod)
                subs = list(self._subscribers)
            for cb in subs:
                try:
                    cb(entry)
                except Exception:
                    pass
        except Exception:
            pass

    def snapshot(self, min_level: str = "DEBUG", module: str | None = None) -> list[LogEntry]:
        min_num = LEVEL_ORDER.get(min_level.upper(), 10)
        with self._lock:
            out = []
            for e in self._entries:
                if LEVEL_ORDER.get(e.level, 20) < min_num:
                    continue
                if module and module != "Wszystkie" and e.module != module:
                    continue
                out.append(e)
            return out

    def modules(self) -> list[str]:
        with self._lock:
            return sorted(self._modules)

    def subscribe(self, callback: Callable[[LogEntry], None]) -> None:
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[LogEntry], None]) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)


_INIT_LOCK = threading.Lock()
_INITIALIZED = False
_HUB_HANDLER: _MemoryAndDispatchHandler | None = None
_FILE_HANDLER: RotatingFileHandler | None = None
_STD_INSTALLED = False


def init_logging(log_file: Path | None = None) -> logging.Logger:
    """Initialize the central ``vclipmk`` logger once (safe to call repeatedly)."""
    global _INITIALIZED, _HUB_HANDLER, _FILE_HANDLER
    with _INIT_LOCK:
        root_log = logging.getLogger("vclipmk")
        if _INITIALIZED:
            return root_log
        root_log.setLevel(logging.DEBUG)
        root_log.propagate = False

        redact_flt = _RedactFilter()
        _HUB_HANDLER = _MemoryAndDispatchHandler(maxlen=MAX_MEMORY_ENTRIES)
        _HUB_HANDLER.addFilter(redact_flt)
        root_log.addHandler(_HUB_HANDLER)

        target = paths.ensure_inside(log_file or MAIN_LOG_FILE, "centralny plik logu")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            fh = RotatingFileHandler(
                str(target),
                maxBytes=MAX_FILE_BYTES,
                backupCount=BACKUP_COUNT,
                encoding="utf-8",
                delay=True,
            )
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(logging.Formatter(
                "%(asctime)s.%(msecs)03d | %(levelname)-7s | %(name)s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            ))
            fh.addFilter(redact_flt)
            root_log.addHandler(fh)
            _FILE_HANDLER = fh
        except OSError:
            pass

        _INITIALIZED = True
        return root_log


def get_logger(module: str = "app") -> logging.Logger:
    init_logging()
    clean = (module or "app").strip().replace(" ", "_")
    if clean.startswith("src."):
        clean = clean[4:]
    if not clean.startswith("vclipmk."):
        clean = f"vclipmk.{clean}"
    return logging.getLogger(clean)


def log(module: str, level: str, message: str) -> None:
    logger = get_logger(module)
    lvl = LEVEL_ORDER.get(str(level or "INFO").upper(), logging.INFO)
    logger.log(lvl, "%s", message)


def log_exception(module: str, message: str, exc: BaseException | None = None) -> None:
    logger = get_logger(module)
    if exc is not None:
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
        logger.error("%s\n%s", message, tb)
    else:
        logger.exception("%s", message)


def subscribe(callback: Callable[[LogEntry], None]) -> None:
    init_logging()
    if _HUB_HANDLER is not None:
        _HUB_HANDLER.subscribe(callback)


def unsubscribe(callback: Callable[[LogEntry], None]) -> None:
    if _HUB_HANDLER is not None:
        _HUB_HANDLER.unsubscribe(callback)


def get_entries(min_level: str = "DEBUG", module: str | None = None) -> list[LogEntry]:
    init_logging()
    if _HUB_HANDLER is None:
        return []
    return _HUB_HANDLER.snapshot(min_level=min_level, module=module)


def get_modules() -> list[str]:
    init_logging()
    if _HUB_HANDLER is None:
        return []
    return _HUB_HANDLER.modules()


def log_dir() -> Path:
    d = paths.ensure_inside(LOG_DIR, "katalog logów")
    d.mkdir(parents=True, exist_ok=True)
    return d


class _StreamToLogger:
    """Tee stdout/stderr into the central log hub without breaking original streams or recursion."""

    def __init__(self, orig, module: str, level: int):
        self._orig = orig
        self._module = module
        self._level = level
        self._buf = ""
        self._lock = threading.Lock()
        self._in_write = threading.local()

    def write(self, data: str) -> int:
        if not data:
            return 0
        if self._orig is not None:
            try:
                self._orig.write(data)
            except Exception:
                pass
        if getattr(self._in_write, "active", False):
            return len(data)
        self._in_write.active = True
        try:
            with self._lock:
                self._buf += data
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    line = line.rstrip("\r")
                    if line.strip():
                        get_logger(self._module).log(self._level, "%s", line)
        finally:
            self._in_write.active = False
        return len(data)

    def flush(self) -> None:
        if self._orig is not None:
            try:
                self._orig.flush()
            except Exception:
                pass
        with self._lock:
            rem = self._buf.strip()
            self._buf = ""
        if rem and not getattr(self._in_write, "active", False):
            self._in_write.active = True
            try:
                get_logger(self._module).log(self._level, "%s", rem)
            finally:
                self._in_write.active = False

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self) -> str:
        return getattr(self._orig, "encoding", "utf-8") or "utf-8"


def install_std_capture() -> None:
    """Capture sys.stdout and sys.stderr in the GUI process so console output lands in the Log tab."""
    global _STD_INSTALLED
    if _STD_INSTALLED:
        return
    init_logging()
    sys.stdout = _StreamToLogger(sys.stdout, "stdout", logging.INFO)
    sys.stderr = _StreamToLogger(sys.stderr, "stderr", logging.WARNING)
    _STD_INSTALLED = True
