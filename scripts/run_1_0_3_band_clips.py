"""1.0.3: one short concert clip and one short studio clip at 480p with the installed LTX-2.5 (no new models).

Runs the real path on a duplicate of the CC BY end-to-end project (JamendoLyrics: Lower Loveday - Is It Right,
test budget = 10 s excerpt): band share 50 %, mixed venue 50/50, experimental Audio-to-Video (song excerpt at
the shot position, Demucs vocals for the vocalist when present). Qwen prepares the band in the Visual Bible and
the story/performance; P4 makes only the references and the two start frames the clips need; P5 makes only
those two clips. Nothing else is generated (no full music video).

    .venv310\\Scripts\\python.exe scripts\\run_1_0_3_band_clips.py
Evidence: reports/1_0_3_evidence/band_clips.json + clips/ (frames of the two clips, CC BY material only)
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.production import projects as PRJ  # noqa: E402
from src.production.orchestrator import Orchestrator  # noqa: E402

SRC = paths.PROJECTS / "Lower_Loveday_-_Is_It_Right__84e34482_p71_e2e"
SUFFIX = "p103band"
EVID = paths.REPORTS / "1_0_3_evidence"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def main():
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / "clips").mkdir(exist_ok=True)
    dst = SRC.parent / f"{SRC.name}_{SUFFIX}"
    if not dst.exists():
        log("duplikat projektu (twarde dowiązania mediów)…", PRJ.duplicate(SRC, SUFFIX))
    st0 = json.loads((dst / "production" / "production.json").read_text(encoding="utf-8"))
    audio = Path(st0["audio"] if isinstance(st0["audio"], str) else st0["audio"]["path"])
    o = Orchestrator(dst, audio, on_event=lambda ev: ev.get("kind") in ("done", "error", "format", "band", "regen")
                     and log(ev["stage"], ev.get("label_pl")))
    out = {"project": dst.name, "song": "Lower Loveday - Is It Right (JamendoLyrics, CC BY)", "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    t0 = time.perf_counter()
    # 20 s excerpt / 6 clips: room for a concert block and a studio block in mixed mode (10 s fits only one take)
    o.set_inputs(band_share=0.5, band_venue="mixed", band_concert_ratio=0.5, band_a2v=True, band_a2v_vocals=True,
                 gen_resolution="480p", budget_profile="test",
                 budget_overrides={"excerpt_start": 20.0, "excerpt_seconds": 20.0, "max_clips": 6})
    log("ustawienia zespołu:", o.band_settings())
    if not o.state.gate("scenario").get("accepted"):
        out["scenario_attempts"] = []
        for attempt in range(3):  # like „Generuj scenariusz” in the GUI: only the faulty Director stage is repeated
            o.run_scenario()
            chk = o.scenario_check()
            out["scenario_attempts"].append({k: chk.get(k) for k in ("ok", "scenes", "shots", "clips", "errors")})
            log("kontrola scenariusza:", chk.get("ok"), chk.get("errors"))
            if chk.get("ok"):
                break
        o.accept_scenario(kind="auto")
    out["seconds_scenario"] = round(time.perf_counter() - t0, 1)
    bp = o.band_plan()
    out["band_plan"] = {k: bp.get(k) for k in ("settings", "stats", "budget", "lineup", "lipsync_note_pl")}
    d = o.state.director_dir()
    ep = json.loads((d / "editing_plan.json").read_text(encoding="utf-8"))
    gq = json.loads((d / "generation_queue.json").read_text(encoding="utf-8"))
    neutral = {c["neutral"]["clip_id"]: c["neutral"] for c in gq.get("clips") or []}
    pick = {}
    for kind in ("performance_concert", "performance_studio"):
        cands = [c for c in ep["clips"] if c.get("shot_kind") == kind]
        cands.sort(key=lambda c: (not c.get("audio_sync"), c["id"]))
        if cands:
            pick[kind] = cands[0]["id"]
    out["picked"] = pick
    log("wybrane klipy:", pick, "| plan:", (bp.get("stats") or {}).get("planned"))
    if len(pick) < 2:
        raise SystemExit("Plan nie zawiera jednocześnie klipu koncertowego i studyjnego — zmień proporcję.")
    slots = [f"clip:{cid}:start" for cid in pick.values()]

    t1 = time.perf_counter()
    o.run_storyboard(slots=slots, mode="auto")
    out["seconds_storyboard"] = round(time.perf_counter() - t1, 1)
    ia = o.image_store().data
    out["images"] = {}
    for s in slots:
        sl = ia["slots"].get(s) or {}
        im = ia["images"].get(sl.get("chosen")) or {}
        refs = [r.get("slot") for r in im.get("references") or []]
        out["images"][s] = {"image": im.get("id"), "size": [im.get("width"), im.get("height")], "references": refs}
    out["reference_slots_generated"] = sorted({r for v in out["images"].values() for r in v["references"]})

    # the two clips only (storyboard gate = 'draft': this is a test of two clips, not an accepted storyboard)
    if not o.state.gate("storyboard").get("accepted"):
        o.state.accept("storyboard", "draft", note="1.0.3 test: tylko dwa klipy zespołu")
    t2 = time.perf_counter()
    o.run_shots(clips=list(pick.values()))
    out["seconds_shots"] = round(time.perf_counter() - t2, 1)
    vs = o.video_store().data
    out["clips"] = {}
    for kind, cid in pick.items():
        c = vs["clips"].get(cid) or {}
        v = vs["videos"].get(c.get("chosen")) or {}
        p = o.video_store().abs(v["path"]) if v.get("path") else None
        rec = {"kind": kind, "version": v.get("version_id"), "model": v.get("model"), "size": [v.get("width"), v.get("height")],
               "frames": v.get("num_frames"), "duration_s": v.get("duration_seconds"), "has_audio_track": v.get("has_audio"),
               "seconds": (v.get("benchmark") or {}).get("total_seconds"), "audio_sync": v.get("audio_sync"),
               "framing": neutral.get(cid, {}).get("framing"), "members": neutral.get(cid, {}).get("member_ids"),
               "prompt": v.get("prompt"), "qc_pass": (v.get("qc") or {}).get("pass"),
               "start_frame_sha256": v.get("start_frame_sha256"), "versions": c.get("versions")}
        if p and p.exists():
            for name, t in (("start", 0.2), ("mid", max(0.2, float(v.get("duration_seconds") or 2) / 2))):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(p), "-frames:v", "1",
                                str(EVID / "clips" / f"{kind}_{name}.jpg")], env=paths.child_env(), check=False)
            shutil.copy2(p, EVID / "clips" / f"{kind}.mp4")
        out["clips"][kind] = rec
        log(kind, cid, rec["size"], rec["duration_s"], "s, generacja", rec["seconds"], "s, A2V:", rec["audio_sync"])
    out["seconds_total"] = round(time.perf_counter() - t0, 1)
    out["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (EVID / "band_clips.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = all((r.get("size") or [0])[0] and r.get("has_audio_track") is False and r.get("start_frame_sha256")
             for r in out["clips"].values()) and all(v["image"] for v in out["images"].values())
    log("OK" if ok else "PROBLEM", json.dumps({k: (v["size"], v["duration_s"]) for k, v in out["clips"].items()}))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
