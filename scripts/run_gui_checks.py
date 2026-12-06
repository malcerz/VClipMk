"""GUI checks for P1.2 (offscreen Qt, real worker, real models / caches).

Usage: run_gui_checks.py <audio copy> --out <folder>
Exports land next to the audio copy (use a copy inside temp/, not the private
collection).
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))  # offscreen has no system fonts
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from PySide6.QtCore import QEventLoop, QTimer, QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QTextEdit, QTableWidget, QGroupBox  # noqa: E402
from PySide6.QtMultimedia import QMediaPlayer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

RESULTS = []


def check(name, ok, **info):
    RESULTS.append({"name": name, "status": "PASS" if ok else "FAIL", **info})
    print(("PASS " if ok else "FAIL ") + name, info if info else "", flush=True)
    return ok


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(int(ms), loop.quit)
    loop.exec()


def wait_until(cond, timeout_s, step_ms=100):
    t = time.perf_counter()
    while time.perf_counter() - t < timeout_s:
        if cond():
            return True
        wait(step_ms)
    return cond()


def run_worker(w, timeout_s=1800):
    done = {"ok": None, "err": None}
    w.worker.finished_result.connect(lambda _: done.update(ok=True))
    w.worker.failed.connect(lambda e: done.update(ok=False, err=e))
    t = time.perf_counter()
    wait_until(lambda: done["ok"] is not None, timeout_s, 200)
    wait(300)
    return done, time.perf_counter() - t


def visible_texts(widget):
    texts = []
    for lab in widget.findChildren(QLabel):
        texts.append(lab.text())
    for te in widget.findChildren(QTextEdit):
        texts.append(te.toPlainText())
    for tb in widget.findChildren(QTableWidget):
        for r in range(tb.rowCount()):
            for c in range(tb.columnCount()):
                it = tb.item(r, c)
                if it:
                    texts.append(it.text())
    for gb in widget.findChildren(QGroupBox):
        texts.append(gb.title())
    return texts


def shot(w, out, name, tab=None):
    if tab is not None:
        w.tabs.setCurrentIndex(tab)
    wait(400)
    path = out / f"{name}.png"
    w.grab().save(str(path))
    return path.name


def click_timeline(w, x):
    import pyqtgraph as pg
    vb = w.timeline.plotItem.vb
    scene_pt = vb.mapViewToScene(pg.Point(x, 0.5))
    view_pt = w.timeline.mapFromScene(scene_pt)
    QTest.mouseClick(w.timeline.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(int(view_pt.x()), int(view_pt.y())))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--skip-reanalysis", action="store_true")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    from src.gui.app import MainWindow
    from src.gpu.monitor import global_vram
    app = QApplication.instance() or QApplication([])
    w = MainWindow()
    w.resize(1600, 1040)
    w.show()
    w.audio.setVolume(0.25)
    w.set_file(str(a.audio))
    wait(1500)
    w.mode.setCurrentText("Pełna")
    check("Tryb Pełna zaznacza wszystkie silniki i szczegółową analizę segmentów",
          all(c.isChecked() for c in w.custom_checks.values()) and w.detailed.isChecked())
    check("Domyślna precyzja Music Flamingo = NF4", w.precision.currentData() == "auto",
          options=[w.precision.itemText(i) for i in range(w.precision.count())])
    w.start()
    done, took = run_worker(w)
    check("Pełna analiza w GUI zakończona", bool(done["ok"]), seconds=round(took, 1), error=(done["err"] or "")[:300])
    r = w.result
    segs = w.segments()
    check("Tabela segmentów wypełniona", w.sections.rowCount() == len(segs) > 0, rows=w.sections.rowCount())
    shots = {"summary_pl": shot(w, a.out, "gui_summary_pl", 0)}
    pal = [x for x in w.visual_box.findChildren(QLabel) if x.styleSheet().startswith("background:#")]
    check("Podsumowanie: rzeczywista paleta kolorów (próbki HEX)", len(pal) >= 4, swatches=len(pal),
          hexes=[x.text().split("\n")[0] for x in pal])
    # language toggle
    tr = (r.get("translations_pl") or {}).get("track") or {}
    en = (r.get("music_flamingo") or {}).get("answers") or {}
    QTest.mouseClick(w.lang_buttons["EN"], Qt.LeftButton)
    wait(300)
    ok_en = w.answer_labels["mood"].text() == en.get("mood")
    shots["summary_en"] = shot(w, a.out, "gui_summary_en", 0)
    QTest.mouseClick(w.lang_buttons["PL"], Qt.LeftButton)
    wait(300)
    ok_pl = w.answer_labels["mood"].text() == tr.get("mood")
    check("Przełącznik PL/EN zmienia opisy", ok_en and ok_pl, en_ok=ok_en, pl_ok=ok_pl)
    # timeline click -> table selection + player position
    w.tabs.setCurrentIndex(2)
    wait(500)
    target = segs[2]
    mid = (target["start"] + target["end"]) / 2
    w.timeline.setXRange(0, r["audio"]["duration_seconds"], padding=0)
    wait(300)
    click_timeline(w, mid)
    wait(800)
    sel = w.sections.selectionModel().selectedRows()
    pos = w.player.position() / 1000
    check("Kliknięcie segmentu na osi czasu zaznacza wiersz i ustawia odtwarzacz",
          w.selected_segment == target["id"] and sel and sel[0].row() == 2 and abs(pos - target["start"]) < 0.3,
          selected=w.selected_segment, row=sel[0].row() if sel else None, player_s=round(pos, 3), segment_start=target["start"])
    detail = w.detail_text.text()
    check("Opis wybranego segmentu, klimat, długość ujęć i paleta segmentu widoczne",
          "Opis muzyczny" in detail and "Długość ujęć" in w.detail_reco.text() and w.segment_palette.count() >= 3,
          palette_items=w.segment_palette.count())
    shots["structure_pl"] = shot(w, a.out, "gui_structure_pl", 2)
    QTest.mouseClick(w.lang_buttons["EN"], Qt.LeftButton)
    wait(300)
    seg_en = (target["music_flamingo"].get("answers_en") or {}).get("description", "")
    check("Szczegóły segmentu po EN", seg_en[:40] in w.detail_text.text())
    shots["structure_en"] = shot(w, a.out, "gui_structure_en", 2)
    QTest.mouseClick(w.lang_buttons["PL"], Qt.LeftButton)
    wait(300)
    # play segment and auto-stop at its end
    QTest.mouseClick(w.play_segment_btn, Qt.LeftButton)
    wait(1500)
    p1 = w.player.position() / 1000
    playing = w.player.playbackState() == QMediaPlayer.PlayingState
    w.player.setPosition(int((target["end"] - 0.6) * 1000))
    wait(1800)
    stopped = w.player.playbackState() != QMediaPlayer.PlayingState
    p2 = w.player.position() / 1000
    check("Przycisk odtworzenia segmentu: start od początku segmentu i zatrzymanie na końcu",
          playing and target["start"] <= p1 < target["start"] + 2.5 and stopped and abs(p2 - target["end"]) < 0.5,
          pos_after_1_5s=round(p1, 3), stopped=stopped, stop_pos=round(p2, 3), segment_end=target["end"])
    # monitor modes
    for idx in range(1, w.monitor.count()):
        w.monitor.setCurrentIndex(idx)
        mode = w.monitor.currentData()
        ok = wait_until(lambda: w.monitor_mode == mode, 60)
        src_ = w.player.source().toLocalFile()
        check(f"Odsłuch: {w.monitor.currentText()}", ok and src_.endswith(".wav") and mode in Path(src_).name,
              file=Path(src_).name)
    w.monitor.setCurrentIndex(0)
    wait_until(lambda: w.monitor_mode == "original", 30)
    check("Powrót do oryginalnej muzyki", w.player.source().toLocalFile().lower().endswith(".mp3"))
    shots["rhythm"] = shot(w, a.out, "gui_rhythm", 1)
    shots["dsp"] = shot(w, a.out, "gui_dsp", 3)
    shots["models"] = shot(w, a.out, "gui_models", 4)
    shots["benchmark"] = shot(w, a.out, "gui_benchmark", 5)
    # no raw JSON / dicts
    texts = [t for t in visible_texts(w) if t]
    raw = [t[:80] for t in texts if re.search(r"\{\s*['\"]\w+['\"]\s*:", t) or re.search(r"\[\s*\{", t)]
    check("Brak surowego JSON / słowników Python w GUI", not raw, offending=raw[:5])
    # boundary edit
    s0, s1 = segs[0], segs[1]
    new_b = round(s0["end"] + 1.5, 2)
    w.sections.item(0, 2).setText(f"{new_b:.2f}")
    w.sections.item(1, 1).setText(f"{new_b:.2f}")
    w.manual_sections()
    wait(800)
    nsegs = w.segments()
    folder = w.analysis_folder()  # P3.0: projects/<stem>_<sha8> inside J:\VClipMk
    exported = json.loads((folder / "analysis.json").read_text(encoding="utf-8"))
    bnd = [c for c in w.result["cut_candidates"]["items"] if c["kind"] == "segment_boundary"]
    check("Edycja granic: przeliczenie segmentów, unieważnienie opisów zmienionych segmentów, eksport",
          abs(nsegs[0]["end"] - new_b) < 1e-6 and abs(nsegs[1]["start"] - new_b) < 1e-6
          and nsegs[0]["music_flamingo"]["status"] == "not_analyzed" and nsegs[2]["music_flamingo"]["status"] == "success"
          and abs(bnd[0]["time"] - new_b) < 1e-3 and exported["segments_detailed"]["basis"] == "manual_corrections",
          new_boundary=new_b, s01_status=nsegs[0]["music_flamingo"]["status"], s03_status=nsegs[2]["music_flamingo"]["status"],
          s01_beats=nsegs[0]["beat_count"], old_s01_beats=s0["beat_count"])
    shots["structure_after_edit"] = shot(w, a.out, "gui_structure_after_edit", 2)
    if not a.skip_reanalysis:
        # single-segment re-analysis of the edited S02
        w.sections.selectRow(1)
        wait(300)
        before = global_vram()
        QTest.mouseClick(w.reanalyze_btn, Qt.LeftButton)
        done, took = run_worker(w)
        mf = w.result["benchmark"].get("Music Flamingo", {})
        s2 = w.segments()[1]
        check("Ponowna analiza jednego segmentu bez powtarzania całego utworu",
              bool(done["ok"]) and mf.get("segments_run") == 1 and mf.get("cache_hit_track") and
              s2["music_flamingo"]["status"] == "success" and not s2["music_flamingo"].get("cache_hit"),
              seconds=round(took, 1), segments_run=mf.get("segments_run"), segments_cached=mf.get("segments_cached"),
              songformer_cache=w.result["benchmark"].get("SongFormer", {}).get("cache_hit"),
              beat_cache=w.result["benchmark"].get("Beat This!", {}).get("cache_hit"),
              qwen_calls=w.result["benchmark"].get("Qwen", {}).get("calls"), error=(done["err"] or "")[:300])
        # cancel during active segment inference
        w.sections.selectRow(3)
        wait(300)
        base = global_vram()
        QTest.mouseClick(w.reanalyze_btn, Qt.LeftButton)
        seen = wait_until(lambda: "segment S04" in w.status.text(), 180, 100)
        wait(2500)
        t_cancel = time.perf_counter()
        QTest.mouseClick(w.cancel_btn, Qt.LeftButton)
        done, _ = run_worker(w, 120)
        took = time.perf_counter() - t_cancel
        after = global_vram()
        check("Anulowanie w GUI podczas aktywnej inferencji Music Flamingo",
              seen and done["ok"] is False and w.analyze_btn.isEnabled() and after["used_bytes"] - base["used_bytes"] < 300 * 2 ** 20,
              inference_seen=seen, cancel_to_ui_ready_s=round(took, 2), message=(done["err"] or "")[:120],
              vram_delta_mb=round((after["used_bytes"] - base["used_bytes"]) / 2 ** 20, 1))
    files = sorted(p.name for p in folder.iterdir())
    check("Eksport: komplet plików", {"analysis.json", "benchmark.json", "beats.csv", "sections.csv", "cut_candidates.csv",
                                     "analysis.md"} <= set(files), files=files)
    out = {"results": RESULTS, "screenshots": shots,
           "summary": "PASS" if all(x["status"] == "PASS" for x in RESULTS) else "FAIL"}
    (a.out / "gui_checks.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(out["summary"])
    w.close()


if __name__ == "__main__":
    main()
