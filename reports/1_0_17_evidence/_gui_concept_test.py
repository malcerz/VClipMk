"""VClipMk 1.0.17 — real GUI test of the concept selection (MainWindow → simple view → stage „1. Scenariusz”).

Real widgets: the three concept radio buttons and „Użyj zaznaczonej” are clicked with QTest in the real MainWindow;
the scenario is really rebuilt by the Director (local LLM, Ollama) for every switch C3 → C1 → C2 → C3, then the
window is closed and the project reopened in a NEW MainWindow. Works on a COPY of an existing project (the original is
never touched). No image / video generation: the automatic storyboard queue is disabled for the test process only.

Usage:  .venv310\\Scripts\\python.exe reports\\1_0_17_evidence\\_gui_concept_test.py <source project dir>
"""
import src  # noqa: F401  (paths bootstrap + write guard)

import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

from src import paths
from src.production import projects as PRJ

EVID = paths.ROOT / "reports" / "1_0_17_evidence"
PRIV = EVID / "screenshots_private"  # the song is private: screenshots stay local (not committed)
LOG = paths.ROOT / "logs" / "vclipmk.log"
SEQ = [2, 0, 1, 2]  # C3 → C1 → C2 → C3
LIT = {0: ("literal", 100), 1: ("mixed", 50), 2: ("artistic", 20)}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16] if Path(p).exists() else None


def jread(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def main(src_dir):
    src_dir = Path(src_dir)
    test_dir = paths.ensure_inside(src_dir.parent / (src_dir.name + "_cfix1017"), "kopia testowa")
    if not test_dir.exists():
        shutil.copytree(src_dir, test_dir)
    PRIV.mkdir(parents=True, exist_ok=True)
    ui_backup = PRJ._read(PRJ.UI_STATE) if PRJ.UI_STATE.exists() else None

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton, QRadioButton
    from src.gui.app import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)

    def pump(sec=0.2):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.02)

    def new_window():
        w = MainWindow()
        w.show()
        pv = w.production
        # test process only: never start image / video generation after a finished scenario
        pv._sb_continue = lambda *a, **k: False
        pv._drain_regen = lambda *a, **k: False
        pv.open_project(str(test_dir), stage="scenario")
        pv.show_stage("scenario")
        pump(1.0)
        return w, pv

    def radios(pv):
        rs = {int(r.objectName().rsplit("_", 1)[1]): r for r in pv.findChildren(QRadioButton)
              if r.objectName().startswith("concept_radio_") and r.isVisible()}
        return dict(sorted(rs.items()))

    def gui_state(pv):
        rs = radios(pv)
        return {"checked": [i for i, r in rs.items() if r.isChecked()],
                "group_checked_id": pv._concept_group.checkedId(),
                "labels": {i: r.text() for i, r in rs.items()}}

    pdir = test_dir
    inputs = {"analysis.json": pdir / "analysis.json", "lyrics_alignment.json": pdir / "lyrics" / "lyrics_alignment.json",
              "director/work/interpretation.json": pdir / "director" / "work" / "interpretation.json",
              "director/work/concepts.json": pdir / "director" / "work" / "concepts.json"}
    before = {k: sha(p) for k, p in inputs.items()}
    log0 = LOG.stat().st_size if LOG.exists() else 0
    res = {"project_copy": test_dir.name, "sequence": [f"C{i + 1}" for i in SEQ], "steps": [], "ok": True}

    w, pv = new_window()
    res["initial"] = gui_state(pv)
    for n, target in enumerate(SEQ, 1):
        rs = radios(pv)
        QTest.mouseClick(rs[target], Qt.LeftButton)
        pump(0.3)
        st_click = gui_state(pv)
        # the original bug: any refresh before „Użyj zaznaczonej” rebuilt the radios from the last export
        pv.refresh_page()
        pv.refresh_all()
        pump(0.3)
        st_refresh = gui_state(pv)
        use = next(b for b in pv.findChildren(QPushButton) if b.objectName() == "concept_use_button" and b.isVisible())
        t0 = time.time()
        QTest.mouseClick(use, Qt.LeftButton)
        pump(0.5)
        st_running = gui_state(pv)
        while pv.busy():
            pump(0.5)
            if time.time() - t0 > 1800:
                raise TimeoutError("scenario generation > 30 min")
        pump(1.5)
        secs = round(time.time() - t0, 1)
        st_after = gui_state(pv)
        orch = pv.orch
        sel = orch.concept_selection()
        dstate = jread(pdir / "director" / "work" / "state.json")
        vdir = orch.state.director_dir()
        cj = jread(vdir / "concepts.json")
        heads = {f: (jread(vdir / f).get("concept") or {}).get("index")
                 for f in ("interpretation.json", "concepts.json", "visual_bible.json", "screenplay.json",
                           "storyboard.json", "generation_queue.json", "editing_plan.json")}
        ep = jread(vdir / "editing_plan.json")
        lit = ep.get("literalism") or {}
        concept = cj["concepts"][target]
        exp_mode, exp_pct = LIT[target]
        chk = {
            "gui_click_checked": st_click["checked"] == [target],
            "gui_kept_after_refresh": st_refresh["checked"] == [target] and st_refresh["group_checked_id"] == target,
            "gui_running_shows_target": st_running["checked"] == [target],
            "gui_after_checked": st_after["checked"] == [target],
            "gui_after_label_selected": "(wybrana)" in st_after["labels"][target],
            "director_state": dstate["settings"]["chosen_concept"] == target and dstate["settings"]["concept_mode"] == "manual",
            "orchestrator_selection": sel["index"] == target and sel["mode"] == "manual",
            "export_concepts_json": cj["chosen_concept"] == target and cj.get("concept_mode") == "manual"
                                    and cj.get("chosen_concept_id") == f"C{target + 1}",
            "export_headers_all_files": all(v == target for v in heads.values()),
            "concept_literalism": concept.get("literalism_mode") == exp_mode and int(concept.get("target_literal_pct") or 0) == exp_pct,
            "editing_plan_literalism": lit.get("mode") == exp_mode and int(lit.get("target_literal_pct") or 0) == exp_pct,
            "export_record": (dstate["exports"][-1].get("concept_index") == target),
        }
        step = {"n": n, "target": f"C{target + 1}", "index": target, "seconds": secs, "version": vdir.name,
                "gui": {"after_click": st_click["checked"], "after_refresh": st_refresh["checked"],
                        "while_running": st_running["checked"], "after_run": st_after["checked"],
                        "label_after_run": st_after["labels"][target]},
                "director": {"chosen_concept": dstate["settings"]["chosen_concept"], "concept_mode": dstate["settings"]["concept_mode"]},
                "export": {"chosen_concept": cj["chosen_concept"], "concept_mode": cj.get("concept_mode"),
                           "chosen_concept_id": cj.get("chosen_concept_id"), "headers": heads,
                           "literalism": {k: lit.get(k) for k in ("mode", "target_literal_pct", "achieved_literal_pct",
                                                                  "achieved_time_share_pct") if k in lit}},
                "checks": chk, "ok": all(chk.values())}
        res["steps"].append(step)
        res["ok"] &= step["ok"]
        pv.grab().save(str(PRIV / f"step{n}_C{target + 1}.png"))
        print(json.dumps({k: step[k] for k in ("n", "target", "seconds", "version", "ok")}, ensure_ascii=False), flush=True)
        if not step["ok"]:
            print(json.dumps(step, ensure_ascii=False, indent=1), flush=True)

    # ---- reopen: close the window, open the project in a NEW MainWindow (new Orchestrator / Director objects)
    w.close()
    pump(0.5)
    w.deleteLater()
    pump(0.5)
    w2, pv2 = new_window()
    st = gui_state(pv2)
    from src.director.engine import Director
    d = Director(pv2.audio, project_dir=pdir)
    last = SEQ[-1]
    res["reopen"] = {"gui_checked": st["checked"], "label": st["labels"].get(last),
                     "director_new_object": {"chosen_concept": d.settings["chosen_concept"], "concept_mode": d.settings["concept_mode"]},
                     "ok": st["checked"] == [last] and "(wybrana)" in st["labels"][last]
                           and d.settings["chosen_concept"] == last and d.settings["concept_mode"] == "manual"}
    res["ok"] &= res["reopen"]["ok"]
    pv2.grab().save(str(PRIV / "reopen.png"))
    w2.close()
    pump(0.5)

    after = {k: sha(p) for k, p in inputs.items()}
    res["unchanged_inputs"] = {k: before[k] == after[k] for k in inputs}
    res["ok"] &= all(res["unchanged_inputs"].values())
    with open(LOG, "rb") as f:
        f.seek(log0)
        tail = f.read().decode("utf-8", "replace").splitlines()
    keys = ("Wybrana koncepcja", "Ręczny wybór koncepcji", "Koncepcja dla etapów P3", "Użyj zaznaczonej", "Dosłowność (",
            "Analiza muzyki", "Synchronizacja tekstu")
    res["log"] = [ln.split(" | ", 3)[-1][:200] for ln in tail if any(k in ln for k in keys)]
    res["p1_p2_rerun_in_log"] = any(("Analiza muzyki" in ln or "Synchronizacja tekstu" in ln) for ln in res["log"])
    res["ok"] &= not res["p1_p2_rerun_in_log"]

    if ui_backup is not None:
        PRJ.atomic_write(PRJ.UI_STATE, ui_backup)
    (EVID / "gui_concept_test.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("RESULT ok =", res["ok"], flush=True)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
