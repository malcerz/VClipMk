"""P7.1 orphan-task recovery checks (no GPU, a few seconds).

    .venv310\\Scripts\\python.exe scripts\\test_p71_recovery.py

Covers: dead PID, PID reused by another process (creation time differs), legacy record without creation time
whose PID now belongs to a younger process, a task of this process whose thread no longer runs, a live owner in
another process (must stay running), an orphaned worker process (stopped, verified by PID + creation time),
recover_all() at application start and the stage status derived from it.
Evidence: reports/p7_1_evidence/recovery_test.json
"""
import json
import os
import shutil
import subprocess
import sys
import time

import src  # noqa: F401
import psutil

from src import paths
from src.production import projects as PRJ
from src.production import state as S

R = {"checks": []}


def check(name, ok, **info):
    R["checks"].append({"name": name, "pass": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:240], flush=True)


def sleeper(sec=120):
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({sec})"], env=paths.child_env())


def main():
    pdir = paths.PROJECTS / "_p71_recovery_test"
    shutil.rmtree(pdir, ignore_errors=True)
    st = S.ProductionState(pdir)
    me = S.process_identity()
    dead = sleeper(0)
    dead.wait()
    other = sleeper()           # a live process "of another VClipMk instance"
    worker = sleeper()          # orphaned P5 worker
    time.sleep(0.5)
    oth = S.process_identity(other.pid)
    wk = S.process_identity(worker.pid)
    parent = psutil.Process(os.getpid()).parent()
    q = [
        {"id": "T_dead", "stage": "scenario", "kind": "scenario", "params": {}, "status": "running", "pid": dead.pid,
         "create_time": 1.0, "created_at": S.now()},
        {"id": "T_reused", "stage": "storyboard", "kind": "storyboard", "params": {}, "status": "running",
         "pid": parent.pid, "create_time": parent.create_time() - 1000, "created_at": S.now()},
        {"id": "T_legacy_reused", "stage": "shots", "kind": "shots", "params": {}, "status": "running", "pid": other.pid,
         "started_at": "2020-01-01 00:00:00", "created_at": "2020-01-01T00:00:00+00:00"},
        {"id": "T_own_no_thread", "stage": "edit", "kind": "edit", "params": {}, "status": "running", **me, "created_at": S.now()},
        {"id": "T_other_alive", "stage": "edit", "kind": "edit", "params": {}, "status": "running", **oth, "created_at": S.now()},
        {"id": "T_paused_dead", "stage": "shots", "kind": "shots", "params": {}, "status": "paused", "pid": dead.pid,
         "created_at": S.now()},
    ]
    st.data["queue"] = q
    st.data["running"] = {"stage": "shots", "pid": dead.pid, "create_time": 1.0, "worker_pid": wk["pid"],
                          "worker_create_time": wk["create_time"], "label_pl": "test", "paused": False, "at": S.now()}
    st.save()
    check("status before recovery is not 'generating' for a dead owner", S.ProductionState(pdir).status("shots") != "generating",
          status=S.ProductionState(pdir).status("shots"))

    rec = PRJ.recover_all().get(pdir.name, [])
    st = S.ProductionState(pdir)
    stat = {t["id"]: t["status"] for t in st.data["queue"]}
    why = {t["id"]: t.get("interrupted_reason") for t in st.data["queue"]}
    check("dead PID -> interrupted", stat["T_dead"] == "interrupted", reason=why["T_dead"])
    check("PID reused (creation time differs) -> interrupted", stat["T_reused"] == "interrupted", reason=why["T_reused"])
    check("legacy record, PID now younger than the task -> interrupted", stat["T_legacy_reused"] == "interrupted",
          reason=why["T_legacy_reused"])
    check("own process, task thread not running -> interrupted", stat["T_own_no_thread"] == "interrupted",
          reason=why["T_own_no_thread"])
    check("live owner in another process -> stays running", stat["T_other_alive"] == "running")
    check("paused task of a dead process -> interrupted", stat["T_paused_dead"] == "interrupted")
    check("running record cleared", st.data["running"] is None)
    try:
        worker.wait(timeout=10)
        stopped = True
    except subprocess.TimeoutExpired:
        stopped = False
    check("orphaned worker process stopped (PID + creation time verified)", stopped and any(r.get("worker_stopped") for r in rec))
    check("foreign live process untouched", other.poll() is None)
    check("resumable: interrupted tasks listed as pending", len([t for t in st.pending_tasks() if t["status"] == "interrupted"]) == 5)
    log = paths.ROOT / "logs" / "task_recovery.log"
    check("recovery logged", log.exists() and pdir.name in log.read_text(encoding="utf-8").splitlines()[-1])

    # task registered in this process (thread alive) must survive a recovery pass; finishing unregisters it
    t = st.enqueue("scenario", "scenario", {"x": 1}, dedupe=False)
    st.task_start(t["id"], label_pl="test")
    st.set_running("scenario", label_pl="test")
    S.ProductionState(pdir).recover_after_crash()
    st2 = S.ProductionState(pdir)
    check("live task of this process stays running", next(x for x in st2.data["queue"] if x["id"] == t["id"])["status"] == "running"
          and st2.data["running"] is not None and st2.status("scenario") == "generating")
    st.task_update(t["id"], status="done")
    st.set_running(None)
    check("finished task unregistered", t["id"] not in S._ACTIVE_TASKS)

    # re-running recovery is a no-op (idempotent)
    check("second recovery pass changes nothing", S.ProductionState(pdir).recover_after_crash() == [])
    other.kill()
    shutil.rmtree(pdir, ignore_errors=True)
    R["passed"] = sum(c["pass"] for c in R["checks"])
    R["total"] = len(R["checks"])
    out = paths.REPORTS / "p7_1_evidence" / "recovery_test.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(R, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"RECOVERY: {R['passed']}/{R['total']} PASS")
    return 0 if R["passed"] == R["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
