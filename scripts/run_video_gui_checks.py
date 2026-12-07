"""Offscreen Qt GUI verification for the P5 „Wideo” tab (runs in .venv310).

Uses the CC BY project ``Rxbyn_-_Bad_Side_24090af9`` (non-private!) so every
captured screenshot can be stored in ``reports/p5_evidence/gui/``.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402


def spin(app, ms=100):
    t1 = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < t1:
        app.processEvents()
        time.sleep(0.02)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(paths.REPORTS / "p5_evidence" / "gui"))
    ap.add_argument("--generator", default="ltx25_nvfp4")
    ap.add_argument("--profile", default="preview")
    a = ap.parse_args()
    out = paths.ensure_inside(Path(a.out), "dowody GUI wideo")
    out.mkdir(parents=True, exist_ok=True)

    pdir = paths.PROJECTS / "Rxbyn_-_Bad_Side_24090af9"
    aj = json.loads((pdir / "analysis.json").read_text(encoding="utf-8"))
    audio_path = aj["audio"]["path"]

    from PySide6.QtWidgets import QApplication
    from src.gui.app import MainWindow
    from src.videogen import assets as VA

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win.resize(1520, 960)
    win.show()
    win.set_file(audio_path)
    spin(app, 600)

    checks = []

    def check(name, cond, detail=""):
        checks.append({"name": name, "status": "PASS" if cond else "FAIL", "detail": detail})
        print(f"{'PASS' if cond else 'FAIL'} {name} {detail}", flush=True)

    vtab = win.video_tab
    win.tabs.setCurrentWidget(vtab)
    vtab.refresh()
    spin(app, 400)

    # 1. Subtabs present
    sub_names = [vtab.sub.tabText(i) for i in range(vtab.sub.count())]
    check("4_subtabs", sub_names == ["Modele", "Klipy", "Kolejka", "Storyboard wideo"], str(sub_names))

    # 2. Modele table populated + screenshot
    vtab.sub.setCurrentIndex(0)
    spin(app, 300)
    check("models_table_populated", vtab.mtable.rowCount() >= 6, f"rows={vtab.mtable.rowCount()}")
    win.grab().save(str(out / "gui_video_models.png"))

    # 3. Klipy table lists 5 unique clips
    vtab.sub.setCurrentIndex(1)
    spin(app, 300)
    check("clips_unique_count", vtab.ctable.rowCount() == 5, f"rows={vtab.ctable.rowCount()}")

    # 4. Select profile & generator in Queue tab, generate 1 real clip from GUI
    vtab.sub.setCurrentIndex(2)
    pi = vtab.profile_combo.findData(a.profile)
    if pi >= 0:
        vtab.profile_combo.setCurrentIndex(pi)
    gi = vtab.gen_combo.findData(a.generator)
    if gi >= 0:
        vtab.gen_combo.setCurrentIndex(gi)
    spin(app, 200)

    # Unlock CLIP_002 (AI clip!) if previously locked from earlier test
    st = VA.VideoAssetStore(pdir)
    c2 = st.clip("CLIP_002")
    if c2 and c2.get("locked"):
        st.set_locked("CLIP_002", False)
    if c2 and c2.get("accepted"):
        st.set_accepted("CLIP_002", False)
    v_before = len((st.clip("CLIP_002") or {}).get("versions") or [])

    vtab.start_run(clips=["CLIP_002"], force=True)
    t0 = time.perf_counter()
    saw_progress = False
    while vtab.running() and time.perf_counter() - t0 < 900:
        app.processEvents()
        if any(e.get("event") in ("progress", "clip_start", "clip_done") for e in vtab.events):
            saw_progress = True
        time.sleep(0.1)
    spin(app, 500)
    win.grab().save(str(out / "gui_video_queue.png"))

    st.reload()
    v_after = len((st.clip("CLIP_002") or {}).get("versions") or [])
    saw_vram_rel = any(e.get("event") == "vram_released" for e in vtab.events)
    check("gui_real_ai_generation_clip2", v_after == v_before + 1, f"versions {v_before}->{v_after} in {time.perf_counter()-t0:.1f}s")
    check("gui_progress_events", saw_progress, f"events={len(vtab.events)}")
    check("gui_vram_released", saw_vram_rel, "")

    # 5. Klipy tab: select CLIP_002 (row 1), inspect player/strip, manual accept + lock + screenshot
    vtab.refresh()
    vtab.sub.setCurrentIndex(1)
    vtab.ctable.selectRow(1)
    spin(app, 400)
    vtab._step_frame(1)
    spin(app, 150)
    vtab._set_accept(True)
    vtab._toggle_lock()
    spin(app, 300)
    st.reload()
    check("gui_manual_accept_and_lock", bool(st.clip("CLIP_002").get("locked") and st.clip("CLIP_002").get("accepted")), "")
    win.grab().save(str(out / "gui_video_clips.png"))

    # 6. Locked clip protected from forced regeneration
    vtab.start_run(clips=["CLIP_002"], force=True)
    t_lk = time.perf_counter()
    while vtab.running() and time.perf_counter() - t_lk < 60:
        app.processEvents()
        time.sleep(0.05)
    spin(app, 300)
    st.reload()
    v_after_lock = len((st.clip("CLIP_002") or {}).get("versions") or [])
    skipped_lock = any(e.get("event") == "skip" and e.get("clip_id") == "CLIP_002" for e in vtab.events)
    check("gui_locked_clip_protected", v_after_lock == v_after and skipped_lock, f"versions={v_after_lock}, skipped={skipped_lock}")

    # 7. Storyboard wideo tab: shots table, seek audio, real playback with music + screenshot
    vtab.sub.setCurrentIndex(3)
    spin(app, 300)
    check("storyboard_shots_count", vtab.sbtable.rowCount() == 11, f"shots={vtab.sbtable.rowCount()}")
    win.grab().save(str(out / "gui_video_storyboard.png"))

    # Click shot 2 and check audio seek
    shs = vtab.shots()
    vtab._sb_clicked(2, 0)
    spin(app, 200)
    pos_s = win.player.position() / 1000.0
    check("storyboard_seek_audio", abs(pos_s - shs[2]["start"]) < 0.25, f"pos={pos_s:.2f} vs {shs[2]['start']:.2f}")

    # Open VideoStoryboardPlayer at t=0 and play >= 5.5s across shot 1 (has video) -> shot 2 (missing video -> P4 fallback!)
    win.player.setPosition(0)
    vtab.open_storyboard_player()
    spin(app, 300)
    tp0 = time.perf_counter()
    saved_sb_shot = False
    while time.perf_counter() - tp0 < 6.0:
        app.processEvents()
        if not saved_sb_shot and time.perf_counter() - tp0 > 1.2:
            vtab.sb_dialog.grab().save(str(out / "gui_video_storyboard_player.png"))
            saved_sb_shot = True
        time.sleep(0.05)
    win.player.stop()
    log = list(vtab.sb_dialog.shown_log)
    vtab.sb_dialog.close()
    has_vid_shown = any(x["has_video"] for x in log)
    check("storyboard_real_playback", len(log) >= 2 and has_vid_shown, f"transitions={len(log)} log={log[:4]}")

    # 8. Clean shutdown without orphan comfyui processes
    win.close()
    spin(app, 400)
    check("clean_shutdown", not vtab.running(), "")

    passed = sum(1 for c in checks if c["status"] == "PASS")
    summary = {"passed": passed, "total": len(checks), "checks": checks}
    (out / "gui_video_checks.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"GUI VIDEO CHECKS: {passed}/{len(checks)}", flush=True)
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
