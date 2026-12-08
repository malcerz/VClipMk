"""P7.1 end-to-end test driven ONLY through the simple interface (ProductionView buttons), real generation.

    .venv310\\Scripts\\python.exe scripts\\run_p71_e2e_gui.py

Automated (offscreen Qt with system fonts) — it clicks the same buttons a user would; it is not a manual test.
This is also the final P7 §15 application test, reduced on the user's request (2026-12-07, 2026-12-08): P1/P2/P3
(existing caches reused), storyboard and at most 5 unique clips for the 20–30 s fragment only, video generated
at ~480p with the fastest verified profile, all acceptance stages, one image and one clip regenerated,
edit + export of the fragment, A/V sync verification.
P7.1 fix (2026-12-08): the first run "timed out" because the PC was put to sleep manually for 8 h and the limit used
the wall clock. Limits now count only active time (suspend gaps are detected and reported) and a no-progress
watchdog dumps thread stacks, worker processes and GPU memory before failing, so a real hang can be diagnosed.
Song: Lower Loveday — "Is It Right" (JamendoLyrics, CC BY-SA 3.0, never analysed before: no P1/P2 cache) in a separate
project folder (``_p71_e2e``).
Evidence: reports/p7_1_evidence/e2e.json + screenshots (CC BY material only).
"""
import faulthandler
import json
import os
import subprocess
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))
os.environ["VCLIPMK_NO_RESUME"] = "1"
os.environ["VCLIPMK_UI_MODE"] = "simple"

import src  # noqa: E402,F401
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from src import paths  # noqa: E402
from src.production import projects as PRJ  # noqa: E402

EVID = paths.REPORTS / "p7_1_evidence"
SHOTS = EVID / "screenshots"
AUDIO = paths.DATASETS / "jamendolyrics" / "mp3" / "Lower_Loveday_-_Is_It_Right_.mp3"
LYR = paths.DATASETS / "jamendolyrics" / "lyrics" / "Lower_Loveday_-_Is_It_Right_.txt"
EXCERPT, MAX_CLIPS = (20.0, 30.0), 5
R = {"checks": [], "timeline": [], "suspend_gaps": []}
SUSPEND_GAP = 30.0      # one GUI loop iteration longer than this = the machine was asleep (not counted as work)
STALL_LIMIT = 1200.0    # s of active time without any progress event from the task thread = hang → diagnostics


def gpu_state():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        used, total, util = [int(x) for x in out.split(",")]
        return {"vram_used_mb": used, "vram_total_mb": total, "util_pct": util}
    except Exception as e:  # noqa: BLE001
        return {"error": repr(e)}


def diagnostics(label):
    """Hang evidence: stacks of all Python threads, our child processes, GPU memory."""
    import psutil
    f = EVID / f"hang_{label[:20].replace(' ', '_')}.txt"
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(f"GPU: {gpu_state()}\n")
        for c in psutil.Process().children(recursive=True):
            try:
                fh.write(f"child {c.pid} {c.name()} {c.status()} cpu={c.cpu_times().user:.1f}s {' '.join(c.cmdline())[:200]}\n")
            except psutil.Error:
                pass
        fh.flush()
        faulthandler.dump_traceback(file=fh, all_threads=True)
    return str(f.relative_to(paths.ROOT))


def check(name, ok, **info):
    R["checks"].append({"name": name, "pass": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:300], flush=True)


def main():
    EVID.mkdir(parents=True, exist_ok=True)
    SHOTS.mkdir(parents=True, exist_ok=True)
    QMessageBox.warning = staticmethod(lambda *a, **k: R["timeline"].append({"dialog": a[1:3]}) or QMessageBox.Ok)
    app = QApplication(sys.argv)
    from src.gui.app import MainWindow
    w = MainWindow()
    R["_window"] = w  # closed cleanly by _main_safe() on failure (cancels the running task first)
    w.resize(1680, 1000)
    w.show()
    pv = w.production
    t_all = time.time()
    ev_stat = {"last": time.monotonic(), "n": 0, "max_latency_s": 0.0}
    orig_on_event = pv._on_event

    def on_event(ev):  # measures task thread -> GUI signal latency and progress liveness
        now = time.time()
        ev_stat["n"] += 1
        ev_stat["last"] = time.monotonic()
        if ev.get("t"):
            ev_stat["max_latency_s"] = max(ev_stat["max_latency_s"], round(now - ev["t"], 3))
        return orig_on_event(ev)
    pv._on_event = on_event
    check("startup recovery ran (orphaned tasks -> interrupted)", isinstance(getattr(w, "recovered_tasks", None), dict),
          recovered={k: len(v) for k, v in (w.recovered_tasks or {}).items()})

    def pump(sec=0.3):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.02)

    def wait(label, limit=7200):
        """Active-time limit (sleep excluded) + no-progress watchdog; a task must also start within 60 s."""
        gpu0 = gpu_state()
        t0, active, prev = time.time(), 0.0, time.monotonic()
        n0 = ev_stat["n"]
        ev_stat["last"] = time.monotonic()
        pump(0.5)
        while pv.busy():
            pump(0.5)
            nowm = time.monotonic()
            step, prev = nowm - prev, nowm
            if step > SUSPEND_GAP:  # machine slept / process frozen by the OS: not work time, not a hang
                R["suspend_gaps"].append({"step": label, "gap_s": round(step, 1), "at": time.strftime("%H:%M:%S")})
                ev_stat["last"] = nowm
                continue
            active += step
            if active > limit:
                raise TimeoutError(f"{label}: przekroczono {limit} s aktywnej pracy ({diagnostics(label)})")
            if nowm - ev_stat["last"] > STALL_LIMIT:
                raise TimeoutError(f"{label}: brak postępu przez {STALL_LIMIT:.0f} s ({diagnostics(label)})")
        pump(1.0)
        dt = round(time.time() - t0, 1)
        R["timeline"].append({"step": label, "seconds": dt, "active_seconds": round(active, 1), "events": ev_stat["n"] - n0,
                              "max_gui_latency_s": ev_stat["max_latency_s"], "gpu_before": gpu0,
                              "activity": pv.activity.text(), "status": pv.orch.state.summary()})
        print(f"--- {label}: {dt} s · {ev_stat['n'] - n0} events · {pv.activity.text()}", flush=True)
        return dt

    def shot(name):
        pump(0.5)
        w.grab().save(str(SHOTS / f"{name}.png"))

    # ---- project + inputs (what a user types / pastes)
    # a fresh test project every run (created only by this script); P1/P2 model caches in cache/ are global and reused
    import shutil
    old = paths.ensure_inside(paths.Path(str(paths.project_dir(AUDIO)) + "_p71_e2e"), "projekt testowy E2E")
    if old.exists():
        shutil.rmtree(old)
    pdir, audio = PRJ.new_project(AUDIO, name_suffix="p71_e2e")
    pv.open_project(pdir, audio, stage="scenario")
    pv.lyrics.setPlainText(LYR.read_text(encoding="utf-8"))
    pv.style_edit.setText("akwarela, miękkie światło, sny")
    pv.budget_combo.setCurrentIndex(pv.budget_combo.findData("test"))
    pv.excerpt_from.setValue(EXCERPT[0])
    pv.excerpt_to.setValue(EXCERPT[1])
    pv.max_clips.setValue(MAX_CLIPS)
    pv.profile_combo.setCurrentIndex(pv.profile_combo.findData("fast"))
    shot("01_stage1_inputs")
    check("simple mode is default (no technical tabs visible)", w.mode_stack.currentIndex() == 0)

    # ---- stage 1 (an interrupted stage-1 task of an earlier run is resumed with the resume button)
    resumable = pv.resume_box.isVisibleTo(w) and getattr(pv, "_interrupted", None) and pv._interrupted["stage"] == "scenario"
    R["timeline"].append({"stage1_start": "resume_interrupted" if resumable else "btn_scenario",
                          "resume_text": pv.resume_text.text() if resumable else None})
    if resumable:
        pv.orch.set_inputs(budget_overrides={"excerpt_start": EXCERPT[0], "excerpt_seconds": EXCERPT[1] - EXCERPT[0],
                                             "max_clips": MAX_CLIPS})
        pv.resume_btn.click()
    else:
        pv.btn_scenario.click()
    wait("Generuj scenariusz (P1+P2+P3)")
    st = pv.orch.state
    check("stage 1 ready for acceptance", st.status("scenario") == "review", status=st.status("scenario"))
    check("scenario view shows concepts", len(getattr(pv, "_concept_radios", [])) >= 1, concepts=len(getattr(pv, "_concept_radios", [])))
    d = pv.orch.get_director()
    rng = d.time_range()
    gq = sorted((pdir / "director" / "versions").glob("v*/generation_queue.json"))[-1]
    n_clips = len({(c.get("neutral") or c).get("clip_id") for c in json.loads(gq.read_text(encoding="utf-8"))["clips"]} - {None})
    check(f"director limited to the 20–30 s fragment and <= {MAX_CLIPS} unique clips",
          abs(rng[0] - EXCERPT[0]) < 0.01 and abs(rng[1] - EXCERPT[1]) < 0.01 and 0 < n_clips <= MAX_CLIPS,
          range=rng, unique_clips=n_clips)
    check("P1 + P2 computed for the new song", all(k in (st.data.get("timings") or {}) for k in ("P1", "P2", "P3")),
          timings=st.data.get("timings"))
    shot("02_stage1_scenario")
    # gate: no storyboard before scenario acceptance (orchestrator refuses)
    pv.run_storyboard()
    wait("storyboard before scenario acceptance (must be refused)")
    check("gate: storyboard refused before scenario acceptance", pv.problem.isVisible() and "zaakceptuj" in pv.problem_text.text().lower(),
          text=pv.problem_text.text()[:160])

    pv.btn_accept_scn.click()  # accept + automatically start the storyboard
    wait("Akceptuj i generuj storyboard (P4)")
    check("scenario accepted manually", st.gate("scenario").get("kind") == "manual")
    # manual P4 mode: references (characters / locations / props) first, keyframes after the user accepts them
    rounds = 0
    while any(i["status"] == "missing" for i in st.storyboard_items()) and rounds < 4:
        waiting = [r for r in st.reference_items() if r["status"] == "review"]
        if rounds == 0:
            check("storyboard stage reports references waiting (not 'ready') and status review",
                  not waiting or ("Referencje gotowe" in pv.activity.text() and st.status("storyboard") == "review"),
                  activity=pv.activity.text()[:160], status=st.status("storyboard"), waiting=len(waiting))
            shot("03a_stage2_references")
        if not waiting:
            break
        pv._sb_accept_valid()                     # "Akceptuj wszystkie poprawne"
        pump(0.5)
        pv.run_storyboard()                       # "Generuj brakujące"
        wait(f"Generuj brakujące (runda {rounds + 1})")
        rounds += 1
    R["timeline"].append({"reference_rounds": rounds})
    items = st.storyboard_items()
    check("storyboard generated", items and all(i["status"] != "missing" for i in items), n=len(items))
    shot("03_stage2_storyboard")

    # gate: no video before storyboard acceptance
    pv.run_shots()
    wait("ujęcia przed akceptacją storyboardu (must be refused)")
    check("gate: no video before storyboard acceptance", pv.problem.isVisible() and not (st.videos() or {}).get("videos"),
          text=pv.problem_text.text()[:160])

    # regenerate ONE image
    pv.sb_gallery.setCurrentRow(next(i for i in range(pv.sb_gallery.count()) if not pv.sb_gallery.item(i).data(0x0100).get("ref")))
    sel = pv._sb_cur()
    before = len((st.images()["slots"][sel["slot"]]).get("versions") or [])
    others_before = {i["slot"]: i.get("chosen") for i in st.storyboard_items() if i["slot"] != sel["slot"]}
    pv._sb_regen()
    wait("Generuj ponownie (1 obraz)")
    after = len((st.images()["slots"][sel["slot"]]).get("versions") or [])
    others_after = {i["slot"]: i.get("chosen") for i in st.storyboard_items() if i["slot"] != sel["slot"]}
    check("regenerate one image adds a version, others untouched", after == before + 1 and others_before == others_after,
          slot=sel["slot"], versions=[before, after])

    # go back to stage 1 and forward: nothing lost, no recomputation started
    chosen = {i["slot"]: i.get("chosen") for i in st.storyboard_items()}
    pv.stage_buttons["scenario"].click()
    pump(1)
    shot("04_back_to_stage1")
    pv.stage_buttons["storyboard"].click()
    pump(1)
    check("going back keeps storyboard", chosen == {i["slot"]: i.get("chosen") for i in st.storyboard_items()} and not pv.busy())

    # ---- stage 2 accept -> stage 3 generation
    pv.btn_accept_sb.click()
    wait("Akceptuj i generuj ujęcia (P5)")
    check("storyboard accepted manually", st.gate("storyboard").get("kind") == "manual")
    shots = st.shot_items()
    check("all clips generated", shots and all(i["status"] != "missing" for i in shots), n=len(shots),
          procedural=sum(1 for i in shots if i.get("procedural")))
    vids = [v for v in (st.videos() or {}).get("videos", {}).values() if not v.get("procedural")]
    hs = sorted({int(v.get("height") or (v.get("params") or {}).get("height") or 0) for v in vids})
    check(f"<= {MAX_CLIPS} unique clips, AI clips generated at ~480p (fastest profile)", len(shots) <= MAX_CLIPS and hs and max(hs) <= 544,
          clips=len(shots), heights=hs)
    shot("05_stage3_shots")

    # regenerate ONE AI clip
    idx = next((n for n in range(pv.sh_gallery.count()) if not pv.sh_gallery.item(n).data(0x0100).get("procedural")), 0)
    pv.sh_gallery.setCurrentRow(idx)
    cid = pv._sh_cur()["clip_id"]
    vb = len(st.videos()["clips"][cid].get("versions") or [])
    other_v = {c: v.get("chosen") for c, v in st.videos()["clips"].items() if c != cid}
    pv._sh_regen()
    wait("Generuj ponownie (1 klip)")
    va = st.videos()
    check("regenerate one clip adds a version, others untouched",
          len(va["clips"][cid].get("versions") or []) == vb + 1 and {c: v.get("chosen") for c, v in va["clips"].items() if c != cid} == other_v,
          clip=cid)

    # accept one clip during review, then accept stage
    pv._sh_accept(True)
    pv.btn_accept_sh.click()
    pump(1)
    check("shots accepted manually -> stage 4", st.gate("shots").get("kind") == "manual" and pv.pages.currentIndex() == 3)

    # ---- stage 4: recompute (preview) with another intensity, then export
    pv.ed_intensity.setValue(70)
    pv.run_edit(preview=True)
    wait("Przelicz montaż (podgląd 720p)")
    prev = sorted((pdir / "exports").glob("*_PODGLAD.*"))
    check("recomputed edit preview rendered", bool(prev), file=prev[-1].name if prev else None)
    pv.ed_res.setCurrentIndex(pv.ed_res.findData("1080p"))
    pv.btn_export.click()
    wait("Eksportuj teledysk (1080p24)")
    ex = (st.data.get("exports") or [])
    rec = ex[-1] if ex else {}
    check("export finished, synced, not a draft (all gates manual)", rec and rec.get("sync_pass") and not rec.get("draft"),
          export={k: rec.get(k) for k in ("path", "width", "height", "fps", "codec", "size_bytes", "seconds", "draft")})
    from src.editing import timeline as TL
    pr = TL.probe_media(rec["path"]) if rec.get("path") else {}
    vdur = (pr.get("video") or {}).get("num_frames", 0) / 24.0
    check("exported fragment length == 10 s (video frames and audio)",
          abs(vdur - (EXCERPT[1] - EXCERPT[0])) <= 1 / 24 + 1e-6 and abs(((pr.get("audio") or {}).get("duration") or 0) - vdur) <= 1 / 24 + 0.03,
          video_s=vdur, audio_s=(pr.get("audio") or {}).get("duration"))
    shot("06_stage4_export")

    # subtitles-only change: P7 cache must be reused (no AI reprocessing)
    pv.ed_subs.setChecked(False)
    pv.btn_export.click()
    wait("Eksport po zmianie napisów")
    rec2 = (st.data.get("exports") or [{}])[-1]
    pp = rec2.get("postprocess") or {}
    # profile without AI (fast: Lanczos) renders P6 directly — nothing to recompute; with AI the per-shot cache must hit
    check("subtitle change: no AI reprocessing (P7 cache hit or no AI stage in the profile)",
          bool(pp.get("skipped")) or (pp.get("processed") in (0, None) and (pp.get("cache_hits") or 0) == (pp.get("segments") or -1)),
          postprocess=pp)

    # ---- simple / advanced consistency
    w.set_ui_mode("advanced")
    pump(1)
    w.tabs.setCurrentWidget(w.images_tab)
    pump(2)
    from src.imagegen.assets import AssetStore as ImageStore
    from src.videogen.assets import VideoAssetStore as VideoStore
    ia, vs = ImageStore(pdir), VideoStore(pdir)
    acc_imgs = {k for k, s in ia.data["slots"].items() if s.get("accepted")}
    acc_simple = {i["slot"] for i in st.storyboard_items() if i["status"] == "accepted"}
    check("advanced P4 store == simple storyboard acceptance", acc_simple <= acc_imgs, simple=len(acc_simple), store=len(acc_imgs))
    acc_v = {c for c, x in vs.data["clips"].items() if x.get("accepted")}
    check("advanced P5 store == simple shot acceptance", {i["clip_id"] for i in st.shot_items() if i["status"] == "accepted"} == acc_v,
          n=len(acc_v))
    shot("07_advanced_tabs")
    w.tabs.setCurrentWidget(w.models_panel)
    pump(2)
    shot("08_model_manager")
    w.set_ui_mode("simple")
    pump(1)
    check("timings recorded per stage", all(k in (st.data.get("timings") or {}) for k in ("P1", "P2", "P3", "P4", "P5", "P6", "P7")),
          timings=st.data.get("timings"))
    check("task thread -> GUI progress latency < 2 s", ev_stat["max_latency_s"] < 2.0, max_latency_s=ev_stat["max_latency_s"],
          events=ev_stat["n"])
    check("no orphaned 'running' task left in production.json",
          not any(t["status"] == "running" for t in PRJ.ProductionState(pdir).data["queue"]) and not PRJ.ProductionState(pdir).data.get("running"))
    R.pop("_window", None)
    R["wall_seconds"] = round(time.time() - t_all, 1)
    R["project"] = pdir.name
    R["passed"] = sum(c["pass"] for c in R["checks"])
    R["total"] = len(R["checks"])
    (EVID / "e2e.json").write_text(json.dumps(R, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"E2E: {R['passed']}/{R['total']} PASS in {R['wall_seconds']} s")
    w.close()
    return 0 if R["passed"] == R["total"] else 1


def _main_safe():
    try:
        return main()
    except Exception as e:  # noqa: BLE001 — record the failure with the checks done so far
        import traceback
        check("E2E finished without an exception", False, error=repr(e), tb=traceback.format_exc()[-1500:])
        win = R.pop("_window", None)
        if win is not None:
            try:
                win.close()  # MainWindow.closeEvent -> ProductionView.shutdown(): cancel + wait for the task thread
            except Exception as exc:  # noqa: BLE001
                check("window closed cleanly after the failure", False, error=repr(exc))
        R["passed"] = sum(c["pass"] for c in R["checks"])
        R["total"] = len(R["checks"])
        EVID.mkdir(parents=True, exist_ok=True)
        (EVID / "e2e.json").write_text(json.dumps(R, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
        print(f"E2E: {R['passed']}/{R['total']} PASS (aborted)")
        return 1


if __name__ == "__main__":
    raise SystemExit(_main_safe())
