"""GUI checks of the P4 tab "Obrazy" (offscreen Qt).

python scripts/run_images_gui_checks.py <audio> --out <folder> [--screenshots] [--generate SLOT[,SLOT]] [--cancel-test]

Expects a P3 export (director/versions/v###) for the audio and, for the
storyboard / slideshow checks, generated keyframes (scripts: runner CLI).
Screenshots only for openly licensed material (CC BY JamendoLyrics song).
--generate runs the image worker from the GUI for the given slots (forced
regeneration of a single image); --cancel-test starts a run of all missing
images and cancels it after the first image.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: E402,F401
from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

RESULTS = []


def check(name, ok, **info):
    RESULTS.append({"name": name, **info, "status": "PASS" if ok else "FAIL"})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:300] if info else "", flush=True)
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


def comfy_processes():
    import psutil
    return [p.pid for p in psutil.process_iter(["cmdline"]) if "src.imagegen.comfy_boot" in (p.info["cmdline"] or [])]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--out", required=True)
    ap.add_argument("--screenshots", action="store_true")
    ap.add_argument("--generate", default="")
    ap.add_argument("--cancel-test", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    from src.gui.app import MainWindow
    from src.imagegen import models as M
    w = MainWindow()
    w.resize(1800, 1080)
    w.show()
    w.set_file(str(Path(a.audio)))
    tab = w.images_tab
    w.tabs.setCurrentWidget(tab)
    wait(500)
    tab.refresh()
    names = [tab.sub.tabText(i) for i in range(tab.sub.count())]
    check("subtabs", names == ["Modele", "Postacie", "Lokalizacje i rekwizyty", "Storyboard graficzny", "Kolejka generowania"], names=names)
    check("project_loaded", tab.exp is not None and tab.store is not None, source=tab.src.text())
    check("models_table", tab.mtable.rowCount() == len(M.GENERATORS), rows=tab.mtable.rowCount())
    bench = [tab.mtable.item(r, 7).text() for r in range(tab.mtable.rowCount())]
    check("models_benchmark_values_shown", any(v != "–" for v in bench), values=bench)
    if not tab.exp:
        return finish(out, w, app)
    bible = tab.exp["bible"]
    n_chars = len(bible.get("characters") or [])
    check("characters_listed", tab.chars.items.count() == n_chars, listed=tab.chars.items.count(), bible=n_chars)
    unused = [tab.chars.items.item(i).text() for i in range(tab.chars.items.count()) if "nieużywany" in tab.chars.items.item(i).text()]
    used_ids = set(tab.used.get("char", {}))
    check("unused_characters_marked", len(unused) == n_chars - len([c for c in bible.get("characters") or [] if c["id"] in used_ids]),
          unused=len(unused))
    shots = tab.shots()
    check("storyboard_rows", tab.sb.rowCount() == len(shots), rows=tab.sb.rowCount(), shots=len(shots))
    with_img = sum(1 for s in shots if tab.keyframe_path(s["clip_id"]))
    check("storyboard_info", str(len(shots)) in tab.sb_info.text(), info=tab.sb_info.text(), with_image=with_img)
    # click on a shot (not the thumbnail) → player position = shot start
    if shots:
        w.tabs.setCurrentWidget(tab)
        tab.sub.setCurrentIndex(3)
        wait_until(lambda: w.player.duration() > 0, 10)
        r = min(3, len(shots) - 1)
        tab._sb_clicked(r, 1)
        wait(400)
        pos = w.player.position() / 1000.0
        check("shot_click_sets_player_position", abs(pos - shots[r]["start"]) < 0.15, player=pos, shot_start=shots[r]["start"])
        # slideshow follows the player position (exact shot times)
        tab.slideshow()
        w.player.pause()
        errs = []
        for s in shots[: min(len(shots), 25)]:
            for t in (s["start"] + 0.02, (s["start"] + s["end"]) / 2, s["end"] - 0.03):
                tab.slides.on_pos(int(t * 1000))
                if tab.slides.cur != s["shot_id"]:
                    errs.append((s["shot_id"], round(t, 3), tab.slides.cur))
        check("slideshow_shot_mapping", not errs, checked=min(len(shots), 25) * 3, errors=errs[:5])
        # real playback: transitions logged against the player clock
        tab.slides.shown_log.clear()
        start = shots[0]["start"]
        w.player.setPosition(int(start * 1000))
        w.player.play()
        wait(8000)
        w.player.pause()
        log = tab.slides.shown_log
        lat = [round(e["player_s"] - e["shot_start"], 3) for e in log[1:]]
        played = w.player.position() / 1000.0 - start
        # must really play (≥ 5 s of the 8 s window) and change slides on time
        check("slideshow_playback_sync", played >= 5 and bool(lat) and max(lat) <= 0.25 and min(lat) >= -0.001,
              played_s=round(played, 2), transitions=len(lat), latency_max=max(lat) if lat else None,
              latency_mean=round(sum(lat) / len(lat), 3) if lat else None)
        (out / "slideshow_log.json").write_text(json.dumps({"played_s": played, "log": log}, indent=1), encoding="utf-8")
        if a.screenshots and with_img:
            tab.slides.on_pos(int((shots[min(2, len(shots) - 1)]["start"] + 0.1) * 1000))
            wait(200)
            tab.slides.grab().save(str(out / "gui_images_slideshow.png"))
        tab.slides.close()
    if a.screenshots:
        for i, nm in enumerate(["models", "characters", "world", "storyboard", "queue"]):
            tab.sub.setCurrentIndex(i)
            wait(300)
            w.grab().save(str(out / f"gui_images_{nm}.png"))
    if a.generate:
        slots = a.generate.split(",")
        # as the user would in manual mode: accept and lock the chosen references first
        for k, s in tab.store.data["slots"].items():
            if not k.startswith("clip:") and tab.store.chosen_image(k):
                tab.store.set_accepted(k, True)
                tab.store.set_locked(k, True)
        tab.refresh(keep=True)
        before = {s: list((tab.store.slot(s) or {}).get("versions") or []) for s in slots}
        locked = {k: s.get("chosen") for k, s in tab.store.data["slots"].items() if s.get("locked")}
        tab.start_run(slots=slots, force=True)
        ok = wait_until(lambda: not tab.running(), 900)
        tab.store.reload()
        after = {s: list((tab.store.slot(s) or {}).get("versions") or []) for s in slots}
        check("regenerate_selected_from_gui", ok and all(len(after[s]) == len(before[s]) + 1 for s in slots),
              before={k: len(v) for k, v in before.items()}, after={k: len(v) for k, v in after.items()})
        check("locked_references_untouched", all(tab.store.data["slots"][k].get("chosen") == v for k, v in locked.items()),
              locked=len(locked))
        check("server_stopped_after_run", not comfy_processes())
        ev = [e for e in tab.events if e.get("event") == "vram_release"]
        check("vram_released_event", bool(ev), release=ev[-1] if ev else None)
        if locked:
            lk = sorted(locked)[0]
            n0 = len(tab.store.slot(lk).get("versions") or [])
            tab.start_run(slots=[lk], force=True)
            wait_until(lambda: not tab.running(), 300)
            tab.store.reload()
            check("locked_reference_not_regenerated_even_forced",
                  len(tab.store.slot(lk).get("versions") or []) == n0 and tab.store.slot(lk).get("chosen") == locked[lk],
                  slot=lk, events=[e.get("event") for e in tab.events][:6])
        if a.screenshots:
            tab.sub.setCurrentIndex(4)
            wait(300)
            w.grab().save(str(out / "gui_images_queue_after_run.png"))
    if a.cancel_test:
        jobs_before = json.loads((tab.store.root / "image_queue.json").read_text(encoding="utf-8")) \
            if (tab.store.root / "image_queue.json").exists() else {}
        tab.start_run()
        got = wait_until(lambda: any(e.get("event") == "image" for e in tab.events) or not tab.running(), 900)
        t0 = time.perf_counter()
        tab.send("cancel")
        stopped = wait_until(lambda: not tab.running(), 300)
        q = json.loads((tab.store.root / "image_queue.json").read_text(encoding="utf-8"))
        check("cancel_stops_worker", got and stopped and (q.get("run") or {}).get("state") in ("cancelled", "finished"),
              state=(q.get("run") or {}).get("state"), seconds=round(time.perf_counter() - t0, 1))
        check("cancel_no_running_jobs_left", not [k for k, j in q["jobs"].items() if j.get("status") == "running"])
        check("cancel_server_stopped", not comfy_processes())
        check("queue_persisted_for_resume", bool(q.get("jobs")) and len(q["jobs"]) >= len((jobs_before or {}).get("jobs") or {}))
    return finish(out, w, app)


def finish(out, w, app):
    t0 = time.perf_counter()
    w.close()
    check("close_with_shutdown", not comfy_processes(), seconds=round(time.perf_counter() - t0, 2))
    app.processEvents()
    ok = sum(r["status"] == "PASS" for r in RESULTS)
    (out / "gui_images_checks.json").write_text(json.dumps({"pass": ok, "total": len(RESULTS), "results": RESULTS},
                                                           ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{ok}/{len(RESULTS)} PASS")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
