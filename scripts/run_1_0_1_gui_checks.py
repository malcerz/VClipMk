"""1.0.1 interface checks (offscreen Qt, no GPU, ~1 min): ACE-Step import paths, format and resolutions in the simple
interface and their agreement with the advanced tabs.

    .venv310\\Scripts\\python.exe scripts\\run_1_0_1_gui_checks.py

* MP3 + JSON dropped together -> new project, JSON field + lyrics filled, metadata stored in the project
* MP3 picked alone with a same-name JSON beside it -> JSON found automatically
* MP3 without JSON -> lyrics empty, no JSON, the user is told it can be chosen manually
* manual "Wybierz…" of a JSON -> attached to the current music
* Format / generation / final resolution saved in the project and restored on reopen
* simple -> advanced (Director tab shows 9:16) and advanced -> simple (Director tab 16:9 -> simple view 16:9)
* Montaż stage resolution = final resolution of stage 1; 480p unchecks AI upscaling; export settings 480x854
Screenshots: only the CC BY instrumental (Rxbyn - Bad Side) and synthetic files.
Evidence: reports/1_0_1_evidence/gui.json + screenshots/
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))
os.environ["VCLIPMK_NO_RESUME"] = "1"
os.environ["VCLIPMK_UI_MODE"] = "simple"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox  # noqa: E402

from src import paths  # noqa: E402
from src.production import projects as PRJ  # noqa: E402

EVID = paths.REPORTS / "1_0_1_evidence"
SHOTS = EVID / "screenshots"
BASE = "Rxbyn_-_Bad_Side_instrumental_75s_8634a953"
R = {"checks": []}


def check(name, ok, **info):
    R["checks"].append({"name": name, "pass": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:260], flush=True)


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    tdir = paths.ensure_inside(paths.TEMP / "t101_gui", "test")
    shutil.rmtree(tdir, ignore_errors=True)
    tdir.mkdir(parents=True)
    src_dir = paths.DATASETS / "acestep_postpunk"
    # synthetic music (5 s sine, no private material) + the ACE-Step JSON of the test dataset
    for name in ("para", "sam", "reczny"):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={330 + len(name) * 40}:duration=5",
                        "-b:a", "128k", str(tdir / f"{name}.mp3")], env=paths.child_env(), check=True)
    shutil.copy2(src_dir / "acestep_postpunk.json", tdir / "para.json")
    shutil.copy2(src_dir / "acestep_postpunk.json", tdir / "dowolna_nazwa.json")
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    app = QApplication(sys.argv)
    from src.gui.app import MainWindow
    w = MainWindow()
    w.resize(1680, 1000)
    w.show()
    pv = w.production
    created = []

    def pump(sec=0.3):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.02)

    # 1) MP3 + JSON dropped together
    pv.drop_files([str(tdir / "para.json"), str(tdir / "para.mp3")])
    pump()
    created.append(pv.pdir)
    inp = pv.orch.state.data["inputs"]
    check("drop MP3 + JSON: project created, JSON attached, lyrics filled",
          pv.audio.name == "para.mp3" and Path(pv.ace_edit.text()).name == "para.json" and len(pv.lyrics.toPlainText()) > 50
          and inp.get("acestep_json") and (inp.get("lyrics_text") or "").strip() and "Zaimportowano" in pv.ace_info.text(),
          ace_info=pv.ace_info.text()[:120])
    check("ACE-Step duration mismatch reported (measured audio wins)", (inp.get("acestep_reconcile") or {}).get("mismatch")
          and (inp["acestep_reconcile"]["duration_used"] or 0) < 6)
    orch = pv.orch
    text, meta = orch.lyrics_text()
    check("lyrics for P2/P3 come from the (editable) text field", text.strip() == pv.lyrics.toPlainText().strip() and meta["caption"])
    pv.lyrics.setPlainText(pv.lyrics.toPlainText() + "\ndopisany wers")
    pv._save_inputs()
    check("edited lyrics are kept (JSON does not overwrite the field)", "dopisany wers" in orch.lyrics_text()[0])

    # 2) MP3 picked alone, same-name JSON beside it
    shutil.copy2(tdir / "para.json", tdir / "sam_para.json")
    shutil.copy2(tdir / "sam.mp3", tdir / "sam_para.mp3")
    QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (str(tdir / "sam_para.mp3"), ""))
    pv.pick_audio()
    pump()
    created.append(pv.pdir)
    check("pick MP3 -> same-name JSON found automatically", Path(pv.ace_edit.text()).name == "sam_para.json"
          and pv.orch.state.data["inputs"].get("acestep_json"))

    # 3) MP3 alone (no JSON)
    QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (str(tdir / "sam.mp3"), ""))
    pv.new_project()
    pump()
    created.append(pv.pdir)
    check("MP3 only: no JSON, empty lyrics, hint about manual choice",
          not pv.ace_edit.text() and not pv.lyrics.toPlainText().strip() and not pv.orch.state.data["inputs"].get("acestep_json")
          and "ręcznie" in pv.ace_info.text())

    # 4) manual JSON choice for the current music
    QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (str(tdir / "dowolna_nazwa.json"), ""))
    pv.load_ace()
    pump()
    check("manual JSON choice attached to the current music", Path(pv.ace_edit.text()).name == "dowolna_nazwa.json"
          and pv.audio.name == "sam.mp3" and len(pv.lyrics.toPlainText()) > 50)
    pv.clear_ace()
    check("JSON can be detached (lyrics stay)", not pv.orch.state.data["inputs"].get("acestep_json") and pv.lyrics.toPlainText().strip())

    # 5) format + resolutions on a finished project (hard-linked duplicate), simple <-> advanced
    dst = paths.PROJECTS / f"{BASE}_t101gui"
    shutil.rmtree(dst, ignore_errors=True)
    PRJ.duplicate(paths.PROJECTS / BASE, "t101gui")
    created.append(dst)
    pv.open_project(dst)
    pump(1.0)
    check("finished 1.0.0 project opens as 16:9 with its resolutions", pv.format_combo.currentData() == "16:9"
          and pv.gen_res_combo.currentData() == "480p", gen=pv.gen_res_combo.currentData(), exp=pv.exp_res_combo.currentData())
    pv.format_combo.setCurrentIndex(pv.format_combo.findData("9:16"))
    pv.exp_res_combo.setCurrentIndex(pv.exp_res_combo.findData("480p"))
    pump(0.5)
    summ = pv.orch.state.summary()
    check("simple view: 9:16 marks scenario / storyboard / shots for update", all(summ[k] == "needs_update" for k in
                                                                                  ("scenario", "storyboard", "shots")), status=summ)
    check("previews follow 9:16 proportions", pv.sb_gallery.iconSize().height() > pv.sb_gallery.iconSize().width()
          and pv.ed_thumb.height() > pv.ed_thumb.width())
    pv.show_stage("edit")
    pump(0.5)
    es = pv.edit_settings()
    check("Montaż stage: 480p = final resolution, no AI upscaling, 480x854",
          pv.ed_res.currentData() == "480p" and not pv.ed_ai_up.isChecked()
          and (es["production"]["width"], es["production"]["height"]) == (480, 854), production=es["production"])
    pv.show_stage("scenario")
    pump(0.3)
    w.grab().save(str(SHOTS / "scenario_9x16_480p.png"))
    # reopen: settings restored from the project
    pv.open_project(dst)
    pump(0.5)
    check("format and resolutions saved in the project (reopen)", pv.format_combo.currentData() == "9:16"
          and pv.exp_res_combo.currentData() == "480p" and pv.gen_res_combo.currentData() == "480p")
    # advanced Director tab sees 9:16
    w.set_mode("advanced") if hasattr(w, "set_mode") else None
    w.set_file(str(PRJ.audio_of(dst)))
    pump(1.0)
    dt = w.director_tab
    dt.refresh()
    pump(0.5)
    check("advanced Director tab shows the format chosen in the simple view", dt.asp.currentData() == "9:16"
          and dt.bw["height"].value() > dt.bw["width"].value(), asp=dt.asp.currentData())
    # advanced -> simple
    dt.asp.setCurrentIndex(dt.asp.findData("16:9"))
    dt.bw["width"].setValue(1280)
    dt.bw["height"].setValue(720)
    dt._save_settings()
    pv.refresh_all()
    pump(0.3)
    check("format changed in the advanced Director tab is shown by the simple view",
          pv.format_combo.currentData() == "16:9" and pv.orch.aspect() == "16:9")
    pv.show_stage("edit")
    es = pv.edit_settings()
    check("export settings follow the format again (854x480)", (es["production"]["width"], es["production"]["height"]) == (854, 480))
    # advanced Montaż tab lists resolutions in the project format
    w.editing_tab.refresh()
    pump(0.5)
    labels = [w.editing_tab.cb_res.itemText(i) for i in range(w.editing_tab.cb_res.count())]
    check("advanced Montaż tab: resolutions in the project format, 480p available", any("854×480" in x for x in labels), labels=labels)

    pv.shutdown()
    w.close()
    pump(0.5)
    for d in created:
        if d and Path(d).exists() and Path(d).parent == paths.PROJECTS:
            shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(tdir, ignore_errors=True)
    PRJ.save_ui_state(last_project=None, last_audio=None, recent=[r for r in PRJ.ui_state().get("recent", [])
                                                                   if Path(r["project"]).exists()])
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / "gui.json").write_text(json.dumps(R, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [c["name"] for c in R["checks"] if not c["pass"]]
    print(f"\n{len(R['checks']) - len(bad)}/{len(R['checks'])} PASS" + (f" — FAIL: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
