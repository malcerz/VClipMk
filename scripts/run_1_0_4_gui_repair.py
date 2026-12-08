"""1.0.4: storyboard repair of an existing project in the REAL (visible, Windows platform) Qt window.

Not offscreen: the main window is shown on the desktop and driven through its own widgets — one click on the
storyboard start ("Generuj brakujące", the same as the start after the scenario acceptance); from then on the
application continues the queue by itself. Nothing is accepted (a guard fails the run if any slot becomes accepted),
the video stage is never started.

    .venv310\\Scripts\\python.exe scripts\\run_1_0_4_gui_repair.py <project dir> [--copy-accept-check] [--minutes 40]

Evidence (no images, no prompts, no lyrics): reports/1_0_4_evidence/gui_repair*.json. Screenshots of the window show
the user's private images: they go to temp/1_0_4/screens/ (never into git).

--copy-accept-check: runs on a COPY made in temp/1_0_4/copy/: one accepted master is set back to "waiting for
acceptance", the GUI must show the frames blocked by it, then the master is accepted through the GUI and the automatic
continuation must start a worker by itself (cancelled right away: the copy is not generated).
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

os.environ["VCLIPMK_NO_RESUME"] = "1"
os.environ["VCLIPMK_UI_MODE"] = "simple"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton  # noqa: E402

from src import paths  # noqa: E402

EVID = paths.REPORTS / "1_0_4_evidence"
SHOTS = paths.ensure_inside(paths.TEMP / "1_0_4" / "screens", "zrzuty")
R = {"checks": [], "dialogs": [], "log": [], "tasks": []}


def check(name, ok, **info):
    R["checks"].append({"name": name, "pass": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:300], flush=True)


def _dialog(kind, answer):
    def f(*a, **k):
        texts = [str(x) for x in a if isinstance(x, str)]
        R["dialogs"].append({"kind": kind, "text": " | ".join(texts)[:300], "answer": str(answer)})
        print("DIALOG", kind, texts[:2], flush=True)
        return answer
    return staticmethod(f)


def accepted_set(orch):
    ia = orch.state.images() or {}
    return sorted(k for k, s in (ia.get("slots") or {}).items() if s.get("accepted") or s.get("locked"))


def snapshot(pv):
    ov = pv.orch.storyboard_overview()
    return {"tab_ref": pv.sb_tabs.tabText(0), "tab_sb": pv.sb_tabs.tabText(1), "tab_current": pv.sb_tabs.currentIndex(),
            "count_line": pv.sb_count.text(), "progress_bar": pv.progress.value(), "activity": pv.activity.text(),
            "busy": pv.busy(), "task": pv.task_kind if pv.busy() else None, "percent": ov["percent"],
            "references": {k: ov["references"][k] for k in ("total", "generated", "accepted")},
            "frames": {k: ov["frames"][k] for k in ("total", "generated", "accepted")},
            "runnable": ov["runnable"], "complete": ov["complete"], "user_action": ov["user_action_pl"],
            "items": {k: {"status": i["status_pl"], "reason": i["reason_pl"], "provisional": i.get("provisional"),
                          "versions": len(i["versions"])} for k, i in ov["items"].items()}}


def main(argv):
    pdir = Path(argv[1]).resolve()
    copy_check = "--copy-accept-check" in argv
    minutes = float(argv[argv.index("--minutes") + 1]) if "--minutes" in argv else 40.0
    tag = "gui_accept_copy" if copy_check else "gui_final_view" if "--view-only" in argv else "gui_repair"
    SHOTS.mkdir(parents=True, exist_ok=True)
    EVID.mkdir(parents=True, exist_ok=True)
    if copy_check:  # never the user's project: a copy in temp/
        dst = paths.ensure_inside(paths.TEMP / "1_0_4" / "copy" / pdir.name, "kopia")
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(pdir, dst, ignore=shutil.ignore_patterns("videos", "edit", "exports", "*.mp4"))
        pdir = dst
    QMessageBox.warning = _dialog("warning", QMessageBox.Ok)
    QMessageBox.information = _dialog("information", QMessageBox.Ok)
    QMessageBox.critical = _dialog("critical", QMessageBox.Ok)
    QMessageBox.question = _dialog("question", QMessageBox.No)  # never confirm anything on the user's behalf
    app = QApplication(sys.argv)
    print("Qt platform:", app.platformName(), flush=True)
    R["qt_platform"] = app.platformName()
    from src.gui.app import MainWindow
    w = MainWindow()
    w.resize(1600, 980)
    w.show()
    w.raise_()
    pv = w.production

    def pump(sec=0.3):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.02)

    def shot(name):
        p = SHOTS / f"{tag}_{name}.png"
        app.primaryScreen().grabWindow(w.winId()).save(str(p))
        return str(p)

    pump(1.0)
    pv.open_project(pdir, stage="storyboard")
    pump(2.0)
    orch = pv.orch
    before_acc = accepted_set(orch)
    q = json.loads((pdir / "assets" / "image_queue.json").read_text(encoding="utf-8"))
    R["planner_after_open"] = q.get("planner")
    check("otwarcie projektu przebudowało kolejkę planerem 1.0.4 (bez generowania)", q.get("planner") == "1.0.4" and not pv.busy(),
          planner=q.get("planner"))
    s0 = snapshot(pv)
    R["initial"] = s0
    shot("01_open_references")
    pv.sb_tabs.setCurrentIndex(1)
    pump(0.5)
    shot("02_open_storyboard")
    check("start: 100 % tylko gdy wszystkie klatki istnieją", (s0["percent"] < 100) == (not s0["complete"])
          and (pv.progress.value() < 100) == (not s0["complete"]), percent=s0["percent"], bar=pv.progress.value(),
          complete=s0["complete"])
    check("start: osobne liczniki w zakładkach", s0["tab_ref"].startswith("Referencje") and s0["tab_sb"].startswith("Storyboard"),
          tabs=[s0["tab_ref"], s0["tab_sb"]])

    if copy_check:
        return accept_check(app, w, pv, pump, shot, before_acc, tag)
    if "--view-only" in argv:  # final look at the project: nothing is clicked, nothing generated
        R["view"] = {k: s0[k] for k in ("tab_ref", "tab_sb", "count_line", "percent", "complete", "user_action", "items")}
        R["view"]["stage_error"] = (orch.state.data.get("errors") or {}).get("storyboard")
        R["view"]["problem_banner_visible"] = pv.problem.isVisible()
        check("widok końcowy: brak nieaktualnego błędu etapu", not R["view"]["stage_error"] and not pv.problem.isVisible())
        pv.show_stage("scenario")
        pump(1.0)
        if hasattr(pv, "band_info"):
            R["view"]["band_info"] = pv.band_info.text()
            from PySide6.QtWidgets import QScrollArea
            wdg = pv.band_info
            while wdg is not None and not isinstance(wdg, QScrollArea):
                wdg = wdg.parentWidget()
            if wdg is not None:
                wdg.ensureWidgetVisible(pv.band_info, 20, 20)
            pump(0.5)
        shot("95_scenario_band_report")
        assert accepted_set(orch) == before_acc
        return finish(app, w, "gui_final_view")

    # the button of the STORYBOARD page (the shots page has its own "Generuj brakujące"): the action bar of sb_count
    bar = pv.sb_count.parentWidget()
    btn = next(b for b in bar.findChildren(QPushButton) if b.text() == "Generuj brakujące")
    n_queue0 = len(orch.state.data.get("queue") or [])
    btn.click()  # the one start of the storyboard session
    pump(1.0)
    check("jedno kliknięcie uruchamia sesję automatyczną", orch.storyboard_auto_active() and pv.busy(),
          auto=orch.storyboard_auto_active(), busy=pv.busy())
    t_end = time.time() + 60 * minutes
    last_log = 0.0
    last_shot = time.time()
    idle_since = None
    seen = []
    max_parallel = 0
    while time.time() < t_end:
        pump(1.0)
        if pv.busy():
            idle_since = None
            key = (pv.task_kind, pv.task_id)
            if not seen or seen[-1] != key:
                seen.append(key)
                R["tasks"].append({"kind": pv.task_kind, "id": pv.task_id, "at": time.strftime("%H:%M:%S")})
                print("TASK", pv.task_kind, pv.task_id, flush=True)
        else:
            idle_since = idle_since or time.time()
            if time.time() - idle_since > 15:  # nothing started by the automatic continuation for 15 s: the session ended
                break
        # never two generators: count the storyboard tasks marked running in the project state
        running = [t for t in orch.state.data.get("queue") or [] if t.get("stage") == "storyboard" and t.get("status") == "running"]
        max_parallel = max(max_parallel, len(running))
        if time.time() - last_log > 30:
            last_log = time.time()
            s = snapshot(pv)
            R["log"].append({"at": time.strftime("%H:%M:%S"), **{k: s[k] for k in ("count_line", "progress_bar", "percent",
                                                                                    "activity", "task", "runnable")}})
            print("STATE", time.strftime("%H:%M:%S"), s["percent"], s["count_line"][:160], "|", s["activity"][:100], flush=True)
        if time.time() - last_shot > 120:
            last_shot = time.time()
            shot(f"run_{time.strftime('%H%M%S')}")
    pump(2.0)
    s1 = snapshot(pv)
    R["final"] = s1
    pv.sb_tabs.setCurrentIndex(1)
    pump(0.5)
    shot("90_final_storyboard")
    pv.sb_tabs.setCurrentIndex(0)
    pump(0.5)
    shot("91_final_references")
    it = s1["items"]
    for c in ("CLIP_004", "CLIP_005"):
        k = f"clip:{c}:start"
        check(f"{c}: klatka wygenerowana", it[k]["status"] in ("Gotowy", "Zaakceptowany") and it[k]["versions"] >= 1, **it[k])
    check("wszystkie klatki storyboardu istnieją", s1["complete"], frames=s1["frames"])
    check("koniec: brak 100 % bez klatek / akcja użytkownika podana", (s1["percent"] < 100) == (not s1["complete"])
          and (s1["user_action"] or s1["complete"]), percent=s1["percent"], action=s1["user_action"])
    after_acc = accepted_set(orch)
    check("nic nie zostało zaakceptowane za użytkownika", after_acc == before_acc, before=len(before_acc), after=len(after_acc))
    check("jeden generator naraz", max_parallel <= 1, max_parallel=max_parallel)
    new_tasks = (orch.state.data.get("queue") or [])[n_queue0:]
    R["project_tasks"] = [{k: t.get(k) for k in ("stage", "kind", "status", "seconds", "error")} for t in new_tasks]
    check("etap wideo nie został uruchomiony", not any(t["stage"] != "storyboard" for t in new_tasks) and
          not (orch.state.gate("storyboard") or {}).get("accepted"), tasks=[(t["stage"], t["kind"]) for t in new_tasks])
    check("jedno ręczne uruchomienie, dalej tylko automatyczna kontynuacja",
          [t["kind"] for t in new_tasks][:1] == ["storyboard"] and all(t["kind"] == "storyboard_auto" for t in new_tasks[1:]),
          tasks=[t["kind"] for t in new_tasks])
    return finish(app, w, tag)


def accept_check(app, w, pv, pump, shot, before_acc, tag):
    """Copy of the project: master back to 'waiting', then accept it in the GUI -> automatic start."""
    orch = pv.orch
    target = "char:CHAR_82:master"
    store = orch.image_store()
    with store.transaction():
        store.slot(target)["accepted"] = False
    # delete the two start frames that use the guitarist so they have to be made after the acceptance
    ia = orch.state.images()
    for k in ("clip:CLIP_004:start", "clip:CLIP_005:start"):
        if (ia["slots"].get(k) or {}).get("chosen"):
            with store.transaction():
                store.slot(k)["chosen"] = None
    pv.refresh_all()
    pump(1.0)
    orch.set_storyboard_auto(False)  # the copy inherits the user's active session: start from "off"
    orch.state.set_error("storyboard", "błąd poprzedniego przebiegu (test)")  # must not survive the next start
    pv.refresh_all()
    pump(0.5)
    # the user's single start (storyboard page button); the copy is not generated: cancelled right away
    bar = pv.sb_count.parentWidget()
    next(b for b in bar.findChildren(QPushButton) if b.text() == "Generuj brakujące").click()
    pump(1.0)
    check("kopia: start przyciskiem zapisuje sesję automatyczną (także po przeładowaniu stanu)",
          orch.storyboard_auto_active() and orch.state.reload().data.get("x_storyboard_auto", {}).get("active"),
          busy=pv.busy(), auto=orch.state.data.get("x_storyboard_auto"))
    if pv.busy():
        orch.cancel()
        t0 = time.time()
        while pv.busy() and time.time() - t0 < 120:
            pump(0.5)
    pump(1.0)
    check("kopia: anulowanie nie uruchamia kolejnego przebiegu", not pv.busy())
    check("kopia: błąd poprzedniego przebiegu usunięty przy starcie (także po przeładowaniu)",
          "storyboard" not in (orch.state.reload().data.get("errors") or {}), errors=orch.state.data.get("errors"))
    s0 = snapshot(pv)
    R["copy_before"] = {k: s0[k] for k in ("count_line", "percent", "runnable", "user_action")}
    R["copy_before"]["CLIP_004"] = s0["items"]["clip:CLIP_004:start"]
    pv.sb_tabs.setCurrentIndex(1)
    pump(0.5)
    shot("10_copy_blocked_storyboard")
    check("kopia: klatka czeka na akceptację gitarzysty (konkretny powód)",
          "Oczekuje na zaakceptowanie referencji" in (s0["items"]["clip:CLIP_004:start"]["reason"] or "")
          and "CHAR_82" in (s0["items"]["clip:CLIP_004:start"]["reason"] or ""), item=s0["items"]["clip:CLIP_004:start"])
    check("kopia: zablokowane klatki nie są w kolejce; akcja użytkownika tylko gdy nic nie może ruszyć",
          "clip:CLIP_004:start" not in s0["runnable"] and "clip:CLIP_005:start" not in s0["runnable"]
          and (bool(s0["runnable"]) or (s0["user_action"] or "").startswith("Zaakceptuj")),
          runnable=s0["runnable"], action=s0["user_action"])
    # the user's click: select the master in the references tab and press its "Akceptuj"
    pv.sb_tabs.setCurrentIndex(0)
    pump(0.3)
    g = pv.sb_ref_gallery
    row = next(i for i in range(g.count()) if (g.item(i).data(Qt.UserRole) or {}).get("slot") == target)
    g.setCurrentRow(row)
    pump(0.3)
    shot("11_copy_select_master")
    pv._sb_accept(True)  # the "Akceptuj" button of the selected image
    t0 = time.time()
    started = None
    while time.time() - t0 < 10:
        pump(0.2)
        if pv.busy():
            started = pv.task_kind
            break
    shot("12_copy_after_accept")
    check("po akceptacji w GUI kolejka rusza sama (bez „Generuj brakujące”)", started == "storyboard_auto", task=started,
          activity=pv.activity.text())
    if pv.busy():
        orch.cancel()  # the copy is not generated
        t0 = time.time()
        while pv.busy() and time.time() - t0 < 120:
            pump(0.5)
    check("anulowanie zatrzymuje automatyczną kontynuację", not pv.busy() and getattr(pv, "_sb_stop_auto", False))
    return finish(app, w, tag)


def finish(app, w, tag):
    R["passed"] = sum(c["pass"] for c in R["checks"])
    R["failed"] = sum(not c["pass"] for c in R["checks"])
    (EVID / f"{tag}.json").write_text(json.dumps(R, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\n{R['passed']} PASS, {R['failed']} FAIL", flush=True)
    w.close()
    app.processEvents()
    return 0 if not R["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
