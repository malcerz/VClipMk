"""1.0.3 interface checks (offscreen Qt, no GPU, ~1 min): band performance controls in the simple view, their
agreement with the advanced Director tab, shot-kind labels / filter, "Odrzuć" + automatic regeneration option.

    .venv310\\Scripts\\python.exe scripts\\run_1_0_3_gui_checks.py

Music: a synthetic 5 s sine (no private material). The director plan shown in Storyboard / Ujęcia / Scenariusz is
the 1.0.3 unit-test plan of the CC BY song (JamendoLyrics: Lower Loveday - Is It Right, 50 % concert).
Evidence: reports/1_0_3_evidence/gui.json + screenshots/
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
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QFormLayout, QMessageBox, QPushButton  # noqa: E402

from src import paths  # noqa: E402
from src.production import projects as PRJ  # noqa: E402

EVID = paths.REPORTS / "1_0_3_evidence"
SHOTS = EVID / "screenshots"
PLAN = paths.PROJECTS / "Lower_Loveday_-_Is_It_Right__84e34482" / "director_unittest_103"
R = {"checks": []}


def check(name, ok, **info):
    R["checks"].append({"name": name, "pass": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:260], flush=True)


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    tdir = paths.ensure_inside(paths.TEMP / "t103_gui", "test")
    shutil.rmtree(tdir, ignore_errors=True)
    tdir.mkdir(parents=True)
    mp3 = tdir / "zespol_test.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=5", "-b:a", "128k", str(mp3)],
                   env=paths.child_env(), check=True)
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    app = QApplication(sys.argv)
    from src.gui.app import MainWindow
    w = MainWindow()
    w.resize(1366, 768)
    w.show()
    pv = w.production

    def show_band():
        from PySide6.QtWidgets import QScrollArea
        wdg = pv.band_slider
        while wdg is not None and not isinstance(wdg, QScrollArea):
            wdg = wdg.parentWidget()
        if wdg is not None:
            wdg.ensureWidgetVisible(pv.band_info, 20, 20)
            wdg.ensureWidgetVisible(pv.band_slider, 20, 60)
        pump(0.2)

    def pump(sec=0.3):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.02)

    pv.drop_files([str(mp3)])
    pump(0.5)
    pdir = pv.pdir
    check("nowy projekt z syntetycznego audio", pdir is not None and pdir.exists(), project=str(pdir and pdir.name))

    # ---- defaults: 0 %, controls disabled, option on
    check("domyślnie udział zespołu 0 % (zgodność ze starszymi projektami)",
          pv.band_share.value() == 0 and pv.band_slider.value() == 0 and pv.orch.band_settings()["band_share"] == 0)
    check("przy 0 % miejsce występu i A2V wyłączone, proporcja koncert/studio ukryta",
          not pv.band_venue.isEnabled() and not pv.band_a2v.isEnabled() and not pv.band_ratio_row.isVisible())
    check("„Automatycznie regeneruj odrzucone” domyślnie włączone", pv.auto_regen.isChecked()
          and pv.orch.state.data["inputs"].get("auto_regen_rejected") is True)
    # controls below "Styl" in the simple form (all settings available before the scenario)
    form = pv.style_edit.parentWidget().layout()
    rows = {}
    for i in range(form.rowCount()):
        it = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
        if it and it.widget():
            rows[it.widget().text()] = i
    check("suwak „Udział ujęć zespołu” i miejsce występu pod polem „Styl”",
          rows.get("Styl", 99) < rows.get("Udział ujęć zespołu", -1) < rows.get("Miejsce występu", -1), rows=rows)

    # ---- exact value + 5 % slider
    pv.band_share.setValue(33.0)
    pump(0.1)
    check("dokładna wartość 33 % w polu liczbowym; suwak na najbliższym kroku 5 %",
          pv.band_share.value() == 33.0 and pv.band_slider.value() == 35)
    pv._autosave()
    check("zapis w projekcie: 0.33 (dokładnie, bez zaokrąglenia do 5 %)",
          abs(pv.orch.state.data["inputs"]["band_share"] - 0.33) < 1e-9, saved=pv.orch.state.data["inputs"]["band_share"])
    pv.band_slider.setValue(52)
    pump(0.1)
    check("suwak przeskakuje co 5 % (52 → 50) i ustawia pole liczbowe", pv.band_slider.value() == 50 and pv.band_share.value() == 50.0)
    check("przy udziale > 0 % miejsce występu aktywne", pv.band_venue.isEnabled() and pv.band_a2v.isEnabled())
    pv.band_venue.setCurrentIndex(pv.band_venue.findData("mixed"))
    pump(0.1)
    check("tryb Mieszane: dodatkowy suwak koncert/studio, domyślnie 50/50",
          pv.band_ratio_row.isVisible() and pv.band_ratio_row.isEnabled() and pv.band_ratio.value() == 50,
          label=pv.band_ratio_label.text())
    pv.band_ratio.setValue(70)
    pv._autosave()
    show_band()
    w.grab().save(str(SHOTS / "simple_band_controls_16x9.png"))
    inp = pv.orch.state.data["inputs"]
    check("ustawienia zespołu zapisane w projekcie", inp["band_share"] == 0.5 and inp["band_venue"] == "mixed"
          and inp["band_concert_ratio"] == 0.7, inp={k: inp.get(k) for k in pv.orch.BAND_KEYS})
    pv.open_project(pdir)
    pump(0.4)
    check("po ponownym otwarciu projektu ustawienia przywrócone",
          pv.band_share.value() == 50 and pv.band_venue.currentData() == "mixed" and pv.band_ratio.value() == 70)
    pv.band_share.setValue(0.0)
    pump(0.1)
    check("powrót do 0 % wyłącza kontrolki występu", not pv.band_venue.isEnabled() and not pv.band_ratio_row.isEnabled())
    pv._autosave()

    # ---- director plan with band shots (CC BY unit-test plan) → simple ↔ advanced agreement
    shutil.copytree(PLAN, pdir / "director", dirs_exist_ok=True)
    st_file = pdir / "director" / "work" / "state.json"
    st = json.loads(st_file.read_text(encoding="utf-8"))
    st.pop("accepted", None)
    st_file.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    pv.orch.director = None
    bs = pv.orch.band_settings()
    check("budżet reżysera jest wspólnym źródłem ustawień zespołu", bs["band_share"] == st["settings"]["budget"].get("band_share"),
          director=st["settings"]["budget"].get("band_share"), simple=bs["band_share"])
    pv.open_project(pdir, stage="scenario")
    pump(0.5)
    check("widok prosty pokazuje ustawienia z zaawansowanej zakładki Reżyser",
          abs(pv.band_share.value() - 100 * st["settings"]["budget"]["band_share"]) < 0.01, shown=pv.band_share.value())
    pv.band_share.setValue(25.0)
    pv.band_venue.setCurrentIndex(pv.band_venue.findData("studio"))
    pv._autosave()
    pump(0.2)
    b = json.loads(st_file.read_text(encoding="utf-8"))["settings"]["budget"]
    check("zmiana w widoku prostym zapisana w budżecie reżysera (zakładka zaawansowana)",
          b.get("band_share") == 0.25 and b.get("band_venue") == "studio", budget={k: b.get(k) for k in pv.orch.BAND_KEYS})
    dt = w.director_tab
    dt._put_budget(b)
    check("zakładka zaawansowana pokazuje 25 % / studio", dt.band_share.value() == 25.0 and dt.band_venue.currentData() == "studio")
    dt.band_share.setValue(40.0)
    dt.band_venue.setCurrentIndex(dt.band_venue.findData("concert"))
    ub = dt._budget_from_ui()
    pv.orch.get_director().update_settings({"budget": {k: ub[k] for k in pv.orch.BAND_KEYS}})
    pv.orch.director = None
    pv.open_project(pdir, stage="scenario")
    pump(0.4)
    check("zmiana w zakładce zaawansowanej widoczna w widoku prostym (40 % / koncert)",
          pv.band_share.value() == 40.0 and pv.band_venue.currentData() == "concert")

    # ---- scenario: target vs planned
    html = pv.scenario_view.toHtml()
    check("scenariusz: sekcja „Zespół” z udziałem docelowym i zaplanowanym", "Zespół" in html and ("cel / plan" in html or  # 1.0.4: table
                                                                        ("Zadane" in html and "Zaplanowane" in html)))
    w.grab().save(str(SHOTS / "scenario_band_plan.png"))

    # ---- storyboard / shots: kind labels and filter, Odrzuć
    pv.show_stage("storyboard")
    pump(0.4)
    texts = [pv.sb_gallery.item(i).text() for i in range(pv.sb_gallery.count())]
    check("Storyboard: etykiety Fabuła / Koncert, filtr rodzaju widoczny",
          any("Koncert" in t for t in texts) and any("Fabuła" in t for t in texts) and pv.sb_filter.isVisible(), n=len(texts))
    pv.sb_filter.setCurrentIndex(pv.sb_filter.findData("performance_concert"))
    pump(0.2)
    t2 = [pv.sb_gallery.item(i).text() for i in range(pv.sb_gallery.count())]
    clip_t2 = [t for t in t2 if t.startswith("#")]
    check("filtr „Koncert” pokazuje tylko ujęcia koncertowe", clip_t2 and all("Koncert" in t for t in clip_t2), n=len(clip_t2))
    w.grab().save(str(SHOTS / "storyboard_kind_filter.png"))
    pv.sb_filter.setCurrentIndex(pv.sb_filter.findData("narrative"))
    pump(0.2)
    t3 = [pv.sb_gallery.item(i).text() for i in range(pv.sb_gallery.count()) if pv.sb_gallery.item(i).text().startswith("#")]
    check("filtr „Fabuła” ukrywa ujęcia zespołu", t3 and not any("Koncert" in t for t in t3))
    pv.sb_filter.setCurrentIndex(0)
    sb_btns = [b.text() for b in pv.pages.widget(1).findChildren(QPushButton)]
    sh_btns = [b.text() for b in pv.pages.widget(2).findChildren(QPushButton)]
    check("Storyboard i Ujęcia mają przycisk „Odrzuć”", "Odrzuć" in sb_btns and "Odrzuć" in sh_btns)
    pv.show_stage("shots")
    pump(0.3)
    t4 = [pv.sh_gallery.item(i).text() for i in range(pv.sh_gallery.count())]
    check("Ujęcia: etykiety rodzaju i filtr", any("Koncert" in t for t in t4) and pv.sh_filter.isVisible())

    # ---- 9:16 + 480p: controls still reachable
    pv.show_stage("scenario")
    pv.format_combo.setCurrentIndex(pv.format_combo.findData("9:16"))
    pv.gen_res_combo.setCurrentIndex(pv.gen_res_combo.findData("480p"))
    pump(0.4)
    w.resize(1280, 720)
    pump(0.3)
    sc = pv.band_slider
    vis = sc.isVisible() and pv.btn_scenario.isVisible() and pv.btn_accept_scn.isVisible()
    check("9:16 / 480p, okno 1280×720: suwak zespołu i przyciski etapu dostępne", vis, aspect=pv.format_combo.currentData())
    show_band()
    w.grab().save(str(SHOTS / "simple_band_controls_9x16_1280x720.png"))

    pv.shutdown()
    w.close()
    pump(0.5)
    if pdir and Path(pdir).exists() and Path(pdir).parent == paths.PROJECTS:
        shutil.rmtree(pdir, ignore_errors=True)
    shutil.rmtree(tdir, ignore_errors=True)
    PRJ.save_ui_state(last_project=None, last_audio=None, recent=[r for r in PRJ.ui_state().get("recent", [])
                                                                   if Path(r["project"]).exists()])
    (EVID / "gui.json").write_text(json.dumps(R, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [c["name"] for c in R["checks"] if not c["pass"]]
    print(f"\n{len(R['checks']) - len(bad)}/{len(R['checks'])} PASS" + (f" — FAIL: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
