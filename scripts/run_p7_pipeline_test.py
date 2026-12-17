"""P7 §15: instrumental song (no lyrics) through the production orchestrator, cancel during P5 and resume.

    .venv310\\Scripts\\python.exe scripts\\run_p7_pipeline_test.py instrumental

Reduced scale on the user's request (2026-12-07): full P1/P3 analysis, 20–30 s fragment, at most 7 unique clips,
~480p video with the fastest verified profile ("Szybki": LTX-2.5 INT8 preview). The full-song test from scratch
was replaced by the simple-interface E2E test (scripts/run_p71_e2e_gui.py).
Mode A (automatic): acceptances are recorded as "auto", never "manual" — exports stay drafts.
Song: the Demucs accompaniment stem of Rxbyn — "Bad Side" (CC BY, JamendoLyrics; derivative: vocals removed, first 75 s).
"""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import src  # noqa: F401
from src import paths
from src.production import projects as PRJ
from src.production.orchestrator import Cancelled, Orchestrator, default_edit_settings

EVID = paths.REPORTS / "p7_evidence" / "pipeline"
JAM = paths.DATASETS / "jamendolyrics"
INSTR_SRC = paths.CACHE / "lyrics" / "24090af9ca4886bb0551f7c1896c249af3311cce1c585092054ed5c428834d44" / "sep-htdemucs-s1" / "accompaniment.wav"
INSTR = paths.DATASETS / "p7_instrumental" / "Rxbyn_-_Bad_Side_instrumental_75s.flac"


def log_events(path):
    fh = open(path, "a", encoding="utf-8")
    last = {"t": 0, "label": None}

    def on(ev):
        lab = ev.get("label_pl")
        if ev.get("kind") != "progress" or lab != last["label"] and time.time() - last["t"] > 2:
            fh.write(json.dumps({k: v for k, v in ev.items() if k != "event"}, ensure_ascii=False) + "\n")
            fh.flush()
            last.update(t=time.time(), label=lab)
            print(f"[{ev['stage']}] {ev.get('kind')}: {lab} {ev.get('percent') or ''}", flush=True)
    return on


def summary(orch, t0, extra=None):
    st = orch.state
    st.reload()
    ex = (st.data.get("exports") or [])
    return {"project": orch.pdir.name, "audio": orch.audio.name, "wall_seconds": round(time.time() - t0, 1),
            "timings": st.data.get("timings"), "gates": st.data.get("gates"), "status": st.summary(),
            "export": ex[-1] if ex else None, "clips": len(st.shot_items()),
            "procedural": sum(1 for i in st.shot_items() if i.get("procedural")), **(extra or {})}


def instrumental():
    if not INSTR.exists():
        INSTR.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(INSTR_SRC), "-t", "75", "-af", "afade=t=out:st=72:d=3",
                        "-c:a", "flac", str(INSTR)], check=True, env=paths.child_env())
        (INSTR.parent / "SOURCE.txt").write_text(
            "Rxbyn - Bad Side (JamendoLyrics, CC BY) — vocals removed with Demucs htdemucs, first 75 s. "
            "Derivative used only for the VClipMk P7 instrumental test.\n", encoding="utf-8")
    pdir, audio = PRJ.new_project(INSTR)
    on = log_events(EVID / "instrumental_events.jsonl")
    orch = Orchestrator(pdir, audio, on_event=on)
    orch.set_inputs(lyrics_text="", style="", hints="", quality_profile="fast", budget_profile="test",
                    budget_overrides={"excerpt_start": 20.0, "excerpt_seconds": 10.0, "max_clips": 7})
    t0 = time.time()
    out = {}

    def target():
        try:
            out["result"] = orch.run_auto("auto", default_edit_settings("fast"))
        except Cancelled:
            out["result"] = "cancelled"
        except Exception as e:  # noqa: BLE001
            out["result"] = f"error: {e}"
    th = threading.Thread(target=target)
    th.start()
    cancel_at = None
    while th.is_alive():
        time.sleep(3)
        try:
            items = orch.state.shot_items() if orch.state.gate("storyboard").get("accepted") else []
        except Exception:  # noqa: BLE001
            items = []
        done = [i for i in items if i["status"] != "missing" and not i.get("procedural")]
        if cancel_at is None and len(done) >= 2:
            cancel_at = {"t": round(time.time() - t0, 1), "clips_done": [i["clip_id"] for i in done]}
            print("=== CANCEL during P5", cancel_at, flush=True)
            orch.cancel()
    th.join()
    first = {"result_1": out.get("result"), "cancel": cancel_at}
    va = orch.state.videos() or {}
    versions_before = {cid: list(c.get("versions") or []) for cid, c in (va.get("clips") or {}).items()}
    # resume in a fresh orchestrator (as after an application restart)
    orch2 = Orchestrator(pdir, audio, on_event=on)
    orch2.state.recover_after_crash()
    t1 = time.time()
    rec = orch2.run_auto("auto", default_edit_settings("fast"))
    va2 = orch2.state.videos() or {}
    regenerated = [cid for cid, v in versions_before.items() if v and (va2["clips"][cid].get("versions") or []) != v]
    return summary(orch2, t0, {**first, "resume_seconds": round(time.time() - t1, 1), "versions_before_resume": versions_before,
                               "regenerated_after_resume": regenerated, "result": rec})


def main(argv):
    EVID.mkdir(parents=True, exist_ok=True)
    which = argv[0]
    res = {"instrumental": instrumental}[which]()
    (EVID / f"pipeline_{which}.json").write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({k: res[k] for k in ("wall_seconds", "timings", "status")}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
