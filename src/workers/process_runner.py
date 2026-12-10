"""Parent side of the per-model worker processes."""
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import psutil

from src import paths
from src.gpu.monitor import ResourceSampler, global_vram, wait_vram_release
from src.workers.model_jobs import PREFIX

ROOT = Path(__file__).resolve().parents[2]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def python_executable():
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


def kill_tree(pid):
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return []
    procs = parent.children(recursive=True) + [parent]
    for p in procs:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(procs, timeout=10)
    return [p.pid for p in procs]


class ModelProcessError(RuntimeError):
    pass


RESULT_EXIT_GRACE = 60.0  # seconds a worker may take to exit after it delivered its result


def run_job(job, on_event=None, cancelled=lambda: False, grace_seconds=15.0, label="model", python=None,
            module="src.workers.model_jobs"):
    """Run a model job in a child process. Returns (result, process_report).
    Raises InterruptedError on cancel and ModelProcessError on failure.
    ``python``/``module`` select another interpreter (e.g. the isolated
    lyrics environment) and worker module."""
    work = paths.ensure_inside(ROOT / "temp" / "jobs", "katalog zadań")
    work.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:12]
    job = dict(job)
    job["cancel_file"] = str(work / f"{token}.cancel")
    job_path = work / f"{token}.json"
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    log_path = paths.ensure_inside(ROOT / "logs" / f"worker_{job['type']}_{token}.log", "log procesu")
    interpreter = python or python_executable()
    paths.ensure_inside(interpreter, "interpreter procesu roboczego (środowisko poza projektem)")
    env = paths.child_env()  # P3.0: verified redirects (caches, temp, models) for the child
    log_path.parent.mkdir(parents=True, exist_ok=True)
    baseline = global_vram()
    started = time.perf_counter()
    state = {"result": None, "error": None, "cancelled": False, "child": None}
    from src import logging_hub as LH
    from src.process_utils import silent_popen
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        proc = silent_popen([interpreter, "-m", module, str(job_path)],
                            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=log, text=True,
                            encoding="utf-8", errors="replace",
                            env=env, log_module=f"worker.{job['type']}", log_cmd=True, log_level="INFO")
        sampler = ResourceSampler(pid=proc.pid, interval=0.1)
        sampler.start()

        def reader():
            for line in proc.stdout:
                if not line.startswith(PREFIX):
                    log.write(line)
                    if line.strip():
                        LH.log(f"worker.{job['type']}", "DEBUG", line.rstrip())
                    continue
                try:
                    event = json.loads(line[len(PREFIX):])
                except json.JSONDecodeError:
                    continue
                kind = event.get("event")
                if kind == "result":
                    state["result"] = event["result"]
                    state["child"] = event.get("child")
                    state["result_at"] = time.perf_counter()
                elif kind == "error":
                    state["error"] = event.get("message", "") + "\n" + event.get("traceback", "")
                elif kind == "cancelled":
                    state["cancelled"] = True
                    state["child"] = event.get("child")
                if on_event:
                    on_event(event)
        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        cancel_at = None
        killed = False
        killed_after_result = False
        while proc.poll() is None:
            if cancelled() and cancel_at is None:
                Path(job["cancel_file"]).write_text("cancel", encoding="utf-8")
                cancel_at = time.perf_counter()
            if cancel_at is not None and time.perf_counter() - cancel_at > grace_seconds:
                kill_tree(proc.pid)
                killed = True
            # P7 safety net: the result is already delivered, so a worker that hangs while shutting down
            # (e.g. CUDA teardown) must not block the pipeline forever — killed after RESULT_EXIT_GRACE seconds
            if state.get("result_at") and time.perf_counter() - state["result_at"] > RESULT_EXIT_GRACE and not killed_after_result:
                log.write(f"\n[process_runner] proces nie zakończył się {RESULT_EXIT_GRACE:.0f} s po wyniku"
                          " — zabijam drzewo procesów\n")
                kill_tree(proc.pid)
                killed_after_result = True
            time.sleep(0.05)
        thread.join(timeout=5)
        sampler.stop()
    exit_code = proc.returncode
    release = wait_vram_release(proc.pid, baseline["used_bytes"] if baseline else None)
    report = {"label": label, "pid": proc.pid, "exit_code": exit_code, "wall_seconds": round(time.perf_counter() - started, 3),
              "cancel_requested": cancel_at is not None,
              "cancel_to_exit_seconds": round(time.perf_counter() - cancel_at, 3) if cancel_at else None,
              "killed_after_grace": killed, "killed_after_result": killed_after_result,
              "parent_sampler": sampler.as_dict(), "child_sampler": state["child"],
              "global_vram_before_bytes": baseline["used_bytes"] if baseline else None,
              "vram_release": release, "worker_log": str(log_path.relative_to(ROOT))}
    for p in (job_path, Path(job["cancel_file"])):
        try:
            p.unlink()
        except OSError:
            pass
    if cancel_at is not None or state["cancelled"]:
        err = InterruptedError("Analiza anulowana przez użytkownika.")
        err.process_report = report
        raise err
    if state["error"] or state["result"] is None:
        err = ModelProcessError(state["error"] or f"Proces {label} zakończył się kodem {exit_code} bez wyniku (log: {log_path.name}).")
        err.process_report = report
        raise err
    return state["result"], report
