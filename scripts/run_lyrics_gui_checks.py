"""GUI checks for the P2 'Tekst piosenki' tab (offscreen Qt, real worker
processes and models; separation / transcription come from cache on reruns).

python scripts/run_lyrics_gui_checks.py <audio copy> <lyrics.txt> --out <folder> [--analysis analysis.json]
       [--screenshots]

Use an audio copy inside temp/ (exports land next to it). Screenshots should
only be taken for openly licensed material (e.g. a CC BY JamendoLyrics song).
"""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

RESULTS = []


def check(name, ok, **info):
    RESULTS.append({"name": name, **info, "status": "PASS" if ok else "FAIL"})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False) if info else "", flush=True)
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("lyrics")
    ap.add_argument("--out", required=True)
    ap.add_argument("--analysis")
    ap.add_argument("--screenshots", action="store_true")
    ap.add_argument("--mode", default="auto")
    ap.add_argument("--fresh", action="store_true", help="delete this file's lyrics cache first (cold run, cancel test)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    from src.gui.app import MainWindow
    from src.audio.io import decode_audio
    w = MainWindow()
    w.resize(1600, 1000)
    w.show()
    audio = Path(a.audio)
    if a.analysis:  # P1 analysis in the project folder, as the GUI exports it (P3.0: projects/<stem>_<sha8>)
        from src.paths import project_dir
        dst = project_dir(audio)
        dst.mkdir(parents=True, exist_ok=True)
        if Path(a.analysis).resolve() != (dst / "analysis.json").resolve():
            shutil.copy(a.analysis, dst / "analysis.json")
    if a.fresh:
        from src.lyrics.pipeline import CACHE, file_sha256
        shutil.rmtree(CACHE / file_sha256(audio), ignore_errors=True)
    w.set_file(str(audio))
    tab = w.lyrics_tab
    w.tabs.setCurrentWidget(tab)
    tab.import_file(a.lyrics)
    check("import_txt", tab.doc is not None and tab.doc["has_text"], lines=len(tab.doc["lines"]), language=tab.doc["language"])
    idx = tab.mode.findData(a.mode)
    tab.mode.setCurrentIndex(idx)
    # ---- 1. synchronisation (cancel first, then real run)
    tab.start_sync()
    wait_until(lambda: "Whisper" in tab.status.text() or "Demucs" in tab.status.text() or not tab.busy, 120, 50)
    t_cancel = time.perf_counter()
    tab.cancel()
    ok = wait_until(lambda: not tab.busy, 90)
    check("cancel_during_sync", ok and tab.res is None, seconds=round(time.perf_counter() - t_cancel, 2), status=tab.status.text()[:120])
    t = time.perf_counter()
    tab.start_sync()
    ok = wait_until(lambda: not tab.busy, 1800, 200)
    took = time.perf_counter() - t
    res = tab.res
    check("sync_completes", ok and res is not None, seconds=round(took, 1), status=tab.status.text()[:160])
    if not res:
        (out / "lyrics_gui_checks.json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False), encoding="utf-8")
        return 1
    s = res["summary"]
    check("table_rows", tab.table.rowCount() == len(res["lines"]), rows=tab.table.rowCount())
    check("timeline_regions", len(tab.regions) == sum(1 for ln in res["lines"] if ln["start"] is not None), regions=len(tab.regions))
    folder = tab.out_folder()
    check("auto_export_files", all((folder / f"lyrics_alignment.{e}").exists() for e in ("json", "lrc", "srt", "csv")))
    check("p1_linked", res.get("p1_analysis") is not None and res["p1_analysis"].get("audio_sha256_matches") is True
          if a.analysis else True, p1=res.get("p1_analysis"))
    check("no_vram_leak", all(v.get("vram_released") in (True, None) for v in res["benchmark"]["stages"].values()))
    if a.screenshots:
        w.grab().save(str(out / "gui_lyrics_tab.png"))
    # ---- 2. karaoke: line and word highlight follow the player position
    first = next(ln for ln in res["lines"] if ln["start"] is not None and ln["status"] in ("aligned", "uncertain"))
    word = next((x for x in first["words"] if x.get("start") is not None), None)
    tab.on_position(int(((word or first)["start"] + 0.02) * 1000))
    html = tab.karaoke.text()
    check("karaoke_line_and_word", first["id"] in html and "#ffd166" in html, line=first["id"])
    if a.screenshots:
        tab.plot.setXRange(max(0, first["start"] - 6), first["start"] + 14)
        wait(200)
        w.grab().save(str(out / "gui_lyrics_karaoke.png"))
    # ---- 3. playback modes keep the position
    w.player.setPosition(int(first["start"] * 1000))
    wait_until(lambda: abs(w.player.position() - int(first["start"] * 1000)) < 50, 5)
    positions = {}
    for mode in ("vocals", "instruments", "metronome", "original"):
        before = w.player.position()
        tab.play_combo.setCurrentIndex(tab.play_combo.findData(mode))
        wait_until(lambda: tab.play_mode == mode, 60)
        wait_until(lambda: tab._pending_seek is None, 10)
        wait(400)
        positions[mode] = {"before_ms": before, "after_ms": w.player.position(), "source": Path(w.player.source().toLocalFile()).name}
    ok = all(abs(v["after_ms"] - v["before_ms"]) <= 60 for v in positions.values())
    check("playback_modes_keep_position", ok and len({v["source"] for v in positions.values()}) == 4, positions=positions)
    # stems: same length as the original
    from src.lyrics.audio import decode
    orig = decode(str(audio), sr=16000)
    voc = decode(res["separation"]["files"]["vocals"], sr=16000)
    check("separation_same_length", abs(len(orig) - len(voc)) <= 2, original=len(orig), vocals=len(voc))
    # ---- 4. manual edits: drag on timeline, table edit, set at player, offset, undo
    lid = first["id"]
    reg = tab.regions[lid]
    o0, o1, s0 = first["start"], first["end"], first["status"]
    reg.setRegion((o0 + 0.25, o1 + 0.25))
    reg.sigRegionChangeFinished.emit(reg)
    wait(300)
    ln = tab.line(lid)
    check("drag_region_manual", ln["status"] == "manual" and abs(ln["start"] - (o0 + 0.25)) < 0.01
          and res["manual_corrections"][-1]["type"] == "drag_on_timeline", start=ln["start"])
    tab.undo()
    wait(100)
    ln = tab.line(lid)
    check("undo_restores", abs(ln["start"] - o0) < 1e-6 and ln["status"] == s0
          and not any(c["line_id"] == lid for c in res["manual_corrections"]), start=ln["start"], status=ln["status"])
    row = [x["id"] for x in res["lines"]].index(lid)
    tab.table.selectRow(row)
    w.player.setPosition(int((o0 + 0.5) * 1000))
    wait_until(lambda: abs(w.player.position() - int((o0 + 0.5) * 1000)) < 50, 5)
    tab.set_here("start")
    wait(200)
    ln = tab.line(lid)
    check("set_start_at_player", abs(ln["start"] - w.player.position() / 1000) < 0.06 and ln["status"] == "manual", start=ln["start"])
    tab.undo()
    item = tab.table.item(row, 2)
    item.setText(f"{o1 + 0.4:.3f}")
    wait(300)
    ln = tab.line(lid)
    check("table_edit_end", abs(ln["end"] - (o1 + 0.4)) < 0.01 and ln["status"] == "manual", end=ln["end"])
    tab.undo()
    tab.offset.setValue(0.2)
    tab.set_offset()
    wait(200)
    lrc = (folder / "lyrics_alignment.lrc").read_text(encoding="utf-8")
    from src.lyrics.export import _lrc_time
    check("global_offset_exports", f"[{_lrc_time(o0 + 0.2)}]" in lrc and res["global_offset_seconds"] == 0.2)
    tab.undo()
    check("offset_undo", (res.get("global_offset_seconds") or 0) == 0 and tab.offset.value() == 0)
    # ---- 5. re-align the selected line only (window, no new transcription)
    others_before = {x["id"]: (x["start"], x["end"], x["status"]) for x in res["lines"] if x["id"] != lid}
    tab.table.selectRow(row)
    t = time.perf_counter()
    tab.realign_selected()
    ok = wait_until(lambda: not tab.busy, 600)
    ln = tab.line(lid)
    check("realign_selected_line", ok and "realigned_in_window" in ln["flags"] and res["manual_corrections"][-1]["type"] == "realign_window",
          seconds=round(time.perf_counter() - t, 1), status=ln["status"], start=ln["start"], previous_start=o0)
    check("realign_does_not_touch_other_lines",
          all((x["start"], x["end"], x["status"]) == others_before[x["id"]] for x in res["lines"] if x["id"] != lid))
    tab.undo()
    # ---- 6. text change: separation + transcription from cache, alignment recomputed
    txt = tab.editor.toPlainText()
    tab.editor.setPlainText(txt + f"\n\nla la la extra line not sung {int(time.time())}\n")
    tab.reparse()
    t = time.perf_counter()
    tab.start_sync()
    ok = wait_until(lambda: not tab.busy, 1800, 200)
    st = tab.res["benchmark"]["stages"]
    sep_hit = st.get("Demucs", {}).get("cache_hit") is True
    tr_hit = all(v.get("cache_hit") for k, v in st.items() if k.startswith("Whisper Large"))
    al_new = any(not v.get("cache_hit") for k, v in st.items() if k.startswith("WhisperX") or k.startswith("stable-ts"))
    extra = tab.res["lines"][-1]
    check("text_change_reuses_cache", ok and sep_hit and tr_hit and al_new, seconds=round(time.perf_counter() - t, 1),
          stages={k: v.get("cache_hit") for k, v in st.items()})
    check("unsung_line_not_synced", extra["status"] in ("unmatched", "uncertain") and extra["status"] != "aligned",
          status=extra["status"], start=extra["start"])
    tab.editor.setPlainText(txt)
    if a.screenshots:
        tab.table.selectRow(row)
        w.grab().save(str(out / "gui_lyrics_after_edit.png"))
    (out / "lyrics_gui_checks.json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False), encoding="utf-8")
    fails = [r for r in RESULTS if r["status"] != "PASS"]
    print(f"{len(RESULTS) - len(fails)}/{len(RESULTS)} PASS")
    w.close()
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
