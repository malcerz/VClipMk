"""VClipMk 1.0.10: Central silent process runner (zero visible console windows on Windows).

Every subprocess.Popen, subprocess.run, subprocess.check_output, and QProcess in VClipMk
(main GUI process AND worker processes) must go through this module so that:
- Windows never creates or flashes a console window (CREATE_NO_WINDOW + STARTF_USESHOWWINDOW/SW_HIDE).
- QProcess launches pythonw.exe when available and forwards stdout/stderr to the central log hub.
- Child stdout/stderr pipes are drained asynchronously without deadlocking full OS pipe buffers.
- Process trees are cleanly terminated on cancel/exit without leaving orphan workers.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from src import logging_hub as LH
from src import paths

IS_WINDOWS = os.name == "nt"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def silent_startupinfo():
    """Return a Windows STARTUPINFO configured to hide any child console window."""
    if not IS_WINDOWS:
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return si


def silent_kwargs(extra_flags: int = 0) -> dict[str, Any]:
    """Return subprocess keyword arguments that prevent console windows on Windows."""
    if not IS_WINDOWS:
        return {}
    return {
        "creationflags": NO_WINDOW | int(extra_flags or 0),
        "startupinfo": silent_startupinfo(),
    }


def _apply_silent(kwargs: dict[str, Any]) -> dict[str, Any]:
    kw = dict(kwargs)
    if IS_WINDOWS:
        kw["creationflags"] = int(kw.get("creationflags") or 0) | NO_WINDOW
        if kw.get("startupinfo") is None:
            kw["startupinfo"] = silent_startupinfo()
    return kw


def format_cmd(cmd) -> str:
    if isinstance(cmd, (list, tuple)):
        parts = [str(x) for x in cmd]
        try:
            joined = " ".join(shlex.quote(p) if (" " in p or not p) else p for p in parts)
        except Exception:
            joined = " ".join(parts)
    else:
        joined = str(cmd)
    if len(joined) > 600:
        joined = joined[:597] + "..."
    return LH.redact_secrets(joined)


def _infer_module(cmd, log_module: str | None) -> str:
    if log_module:
        return log_module
    head = str(cmd[0] if isinstance(cmd, (list, tuple)) and cmd else cmd).lower()
    name = Path(head).name
    if "ffmpeg" in name or "ffprobe" in name:
        return "ffmpeg"
    if "wsl" in name:
        return "wsl"
    if "ollama" in name:
        return "ollama"
    return "process"


def silent_popen(cmd, *, log_module: str | None = None, log_cmd: bool = True, log_level: str = "DEBUG", **kwargs) -> subprocess.Popen:
    """Spawn a child process without any visible console window."""
    kw = _apply_silent(kwargs)
    mod = _infer_module(cmd, log_module)
    if log_cmd:
        LH.log(mod, log_level, f"Uruchamianie procesu: {format_cmd(cmd)}")
    proc = subprocess.Popen(cmd, **kw)
    if log_cmd:
        LH.log(mod, "DEBUG", f"Proces uruchomiony (PID={proc.pid})")
    return proc


def silent_run(cmd, *, log_module: str | None = None, log_cmd: bool = False, log_level: str = "DEBUG", **kwargs) -> subprocess.CompletedProcess:
    """Run a child process to completion without any visible console window."""
    kw = _apply_silent(kwargs)
    mod = _infer_module(cmd, log_module)
    t0 = time.perf_counter()
    if log_cmd:
        LH.log(mod, log_level, f"Wykonanie polecenia: {format_cmd(cmd)}")
    try:
        res = subprocess.run(cmd, **kw)
    except subprocess.CalledProcessError as e:
        el = time.perf_counter() - t0
        err_tail = ""
        if getattr(e, "stderr", None):
            err_tail = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, (bytes, bytearray)) else str(e.stderr)
            err_tail = err_tail.strip()[-400:]
        LH.log(mod, "ERROR", f"Błąd procesu (rc={e.returncode}, {el:.2f}s): {format_cmd(cmd)}"
               + (f" | {err_tail}" if err_tail else ""))
        raise
    except subprocess.TimeoutExpired as e:
        el = time.perf_counter() - t0
        LH.log(mod, "ERROR", f"Timeout procesu ({el:.2f}s): {format_cmd(cmd)}")
        raise
    if log_cmd:
        el = time.perf_counter() - t0
        lvl = "DEBUG" if res.returncode == 0 else "WARNING"
        LH.log(mod, lvl, f"Zakończono (rc={res.returncode}, {el:.2f}s): {format_cmd(cmd)}")
    return res


def silent_check_output(cmd, *, log_module: str | None = None, log_cmd: bool = False, **kwargs):
    """Run subprocess.check_output without any visible console window."""
    kw = _apply_silent(kwargs)
    mod = _infer_module(cmd, log_module)
    t0 = time.perf_counter()
    if log_cmd:
        LH.log(mod, "DEBUG", f"Polecenie: {format_cmd(cmd)}")
    try:
        return subprocess.check_output(cmd, **kw)
    except subprocess.CalledProcessError as e:
        el = time.perf_counter() - t0
        LH.log(mod, "ERROR", f"Błąd polecenia (rc={e.returncode}, {el:.2f}s): {format_cmd(cmd)}")
        raise
    except subprocess.TimeoutExpired:
        el = time.perf_counter() - t0
        LH.log(mod, "ERROR", f"Timeout polecenia ({el:.2f}s): {format_cmd(cmd)}")
        raise


def stream_pipe(
    pipe,
    log_module: str = "process",
    level: str = "INFO",
    collect: list[str] | None = None,
    prefix: str = "",
    max_collect: int | None = None,
    on_line=None,
) -> threading.Thread:
    """Drain a text or binary pipe in a daemon thread so OS buffers never deadlock and GUI gets live logs."""
    def _drain():
        if pipe is None:
            return
        try:
            for raw in pipe:
                if isinstance(raw, (bytes, bytearray)):
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                else:
                    line = str(raw).rstrip("\r\n")
                if collect is not None:
                    collect.append(line)
                    if max_collect and len(collect) > max_collect:
                        del collect[:-max_collect]
                if line.strip():
                    LH.log(log_module, level, f"{prefix}{line}" if prefix else line)
                if on_line is not None:
                    try:
                        on_line(line)
                    except Exception:
                        pass
        except Exception:
            pass
    t = threading.Thread(target=_drain, daemon=True, name=f"pipe-{log_module}")
    t.start()
    return t


def preferred_pythonw(py_path: str | Path) -> str:
    """On Windows, prefer sibling ``pythonw.exe`` over ``python.exe`` for QProcess (GUI subsystem = zero console)."""
    p = Path(py_path)
    if IS_WINDOWS and p.name.lower() == "python.exe":
        pw = p.with_name("pythonw.exe")
        if pw.exists():
            return str(pw)
    return str(p)


def configure_qprocess(
    proc,
    program: str | Path,
    args: list[str],
    *,
    env_dict: dict[str, str] | None = None,
    cwd: str | Path | None = None,
    log_module: str = "qprocess",
    merge_channels: bool = False,
) -> str:
    """Configure a PySide6 QProcess with project env, silent pythonw executable, and lifecycle logging."""
    from PySide6.QtCore import QProcess, QProcessEnvironment

    env = QProcessEnvironment()
    for k, v in (env_dict or paths.child_env()).items():
        env.insert(str(k), str(v))
    proc.setProcessEnvironment(env)
    proc.setWorkingDirectory(str(cwd or paths.ROOT))
    if merge_channels:
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    exe = preferred_pythonw(program)
    LH.log(log_module, "INFO", f"Start QProcess: {format_cmd([exe, *args])}")
    proc.finished.connect(
        lambda code, _st: LH.log(
            log_module,
            "INFO" if code == 0 else "WARNING",
            f"Zakończono QProcess (kod={code}): {Path(exe).name}",
        )
    )
    proc.errorOccurred.connect(
        lambda err: LH.log(log_module, "ERROR", f"Błąd QProcess ({err}): {proc.errorString()}")
    )
    return exe


def kill_tree(pid: int, timeout: float = 10.0) -> list[int]:
    """Terminate a process and all its descendants cleanly so no orphan workers remain."""
    try:
        import psutil
    except Exception:
        return []
    try:
        parent = psutil.Process(int(pid))
    except psutil.NoSuchProcess:
        return []
    procs = parent.children(recursive=True) + [parent]
    for p in procs:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(procs, timeout=timeout)
    return [p.pid for p in procs]
