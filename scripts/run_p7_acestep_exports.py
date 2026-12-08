"""P7 §14: final ACE-Step exports from existing P5 material (no AI regeneration of images or clips).

    .venv310\\Scripts\\python.exe scripts\\run_p7_acestep_exports.py [excerpt|full|all] [--only 1080P24,4K60]

Uses the 24-shot STANDARD P6 plan (mode script, intensity 0.5) and the production profile choices
(upscaler / interpolator from ``src.postprocess.profiles``). Draft status is kept: P5 clips were never
accepted manually, so the summary marks every export as a draft. Private outputs stay in the project folder;
only numbers go to reports/p7_evidence/acestep_p7_summary.json.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

import src  # noqa: F401
from src import paths
from src.editing import auto as AUTO
from src.editing import store as STORE
from src.postprocess import engine as ENG
from src.postprocess import profiles as PF

PROJ = paths.PROJECTS / "acestep_postpunk_95eb493b_p4economy"
OUT_JSON = paths.REPORTS / "p7_evidence" / "acestep_p7_summary.json"
STD = PF.load()["standard"]
VFG = STD.get("interpolator_optional") or PF.load()["high"].get("interpolator_optional") or {"kind": "vfg", "mode": "MEDIUM"}
UP = STD["upscaler"]
TARGETS = {
    "1080P24": {"resolution": "1080p", "fps": "24/1", "interpolator": {"kind": "none"}},
    "1080P60": {"resolution": "1080p", "fps": "60/1", "interpolator": VFG},
    "4K24": {"resolution": "2160p", "fps": "24/1", "interpolator": {"kind": "none"}},
    "4K60": {"resolution": "2160p", "fps": "60/1", "interpolator": VFG},
}


def probe(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,r_frame_rate,nb_read_packets,codec_name,color_primaries,color_transfer:format=duration,size",
                        "-of", "json", str(p)], capture_output=True, text=True, env=paths.child_env())
    return json.loads(r.stdout or "{}")


def standard_plan():
    plan = STORE.EditingStore(PROJ).load()
    if not plan or len(plan.get("shots") or []) != 24:
        r = AUTO.prepare_plan(PROJ, mode="script", intensity=0.5, width=1280, height=720, fps=24, fit_mode="crop",
                              audio_mode="aac", subtitles_enabled=True, show_lyrics=False, allow_draft=True)
        plan = r["plan"]
    assert len(plan["shots"]) == 24, len(plan["shots"])
    return plan


def run(tag, plan, rng=None, name=None):
    s = PF.to_settings(STD, {**TARGETS[tag], "upscaler": UP, "codec": "h265", "quality": "standard"})
    out = PROJ / (name or f"ACE_STEP_P7_{tag}.mp4")
    t0 = time.perf_counter()
    last = {}

    def prog(ev):
        last.update(ev)
        if ev.get("stage") == "postprocess" and int(ev.get("frame") or 0) % 240 == 0:
            print(f"  [{tag}] AI {ev.get('frame')}/{ev.get('total_frames')} {ev.get('fps')} kl./s", flush=True)
    res = ENG.produce(PROJ, plan, s, out, on_progress=prog, range_seconds=rng, allow_missing_placeholder=False)
    wall = time.perf_counter() - t0
    pr = probe(out)
    st = (pr.get("streams") or [{}])[0]
    rr = res["render"]
    pp = res.get("postprocess") or {}
    row = {"tag": tag, "file": out.name, "range_s": rng, "settings": s, "wall_seconds": round(wall, 1),
           "postprocess_seconds": res.get("postprocess_seconds"), "render_seconds": round(wall - (res.get("postprocess_seconds") or 0), 1),
           "postprocess": {k: pp.get(k) for k in ("segments", "cache_hits", "processed", "frames_out", "interpolated_segments",
                                                    "static_segments", "native_procedural", "cache_bytes", "worker")},
           "size_bytes": out.stat().st_size, "probe": {"width": st.get("width"), "height": st.get("height"), "fps": st.get("r_frame_rate"),
                                                       "frames": st.get("nb_read_packets"), "codec": st.get("codec_name"),
                                                       "primaries": st.get("color_primaries"), "transfer": st.get("color_transfer"),
                                                       "duration": (pr.get("format") or {}).get("duration")},
           "sync": rr.get("sync_verification"), "encoder": (rr.get("encoder") or {}).get("actual_encoder"),
           "draft": True, "draft_reason_pl": "klipy P5 nie zostały zaakceptowane ręcznie — eksport roboczy (jak w P6)"}
    print(json.dumps({k: row[k] for k in ("tag", "wall_seconds", "size_bytes", "probe")}), flush=True)
    return row


def main(argv):
    what = argv[0] if argv else "all"
    only = None
    if "--only" in argv:
        only = argv[argv.index("--only") + 1].split(",")
    plan = standard_plan()
    summ = json.loads(OUT_JSON.read_text(encoding="utf-8")) if OUT_JSON.exists() else {}
    summ["plan"] = {"shots": len(plan["shots"]), "mode": "script", "intensity": 0.5, "clips": len({s["clip_id"] for s in plan["shots"]})}
    summ["upscaler"], summ["interpolator_60"] = UP, VFG
    if what in ("excerpt", "all"):
        summ["excerpt"] = run("1080P24", plan, rng=(20.0, 30.0), name="ACE_STEP_P7_EXCERPT_20_30S_1080P24.mp4")
        # subtitle change must not re-run AI (cache hit for every segment)
        p2 = json.loads(json.dumps(plan))
        p2.setdefault("subtitles", {}).setdefault("style", {})["font_size"] = int(((plan.get("subtitles") or {}).get("style") or {}).get("font_size") or 44) + 6
        summ["excerpt_subtitle_change"] = run("1080P24", p2, rng=(20.0, 30.0), name="ACE_STEP_P7_EXCERPT_20_30S_1080P24_SUBS.mp4")
        OUT_JSON.write_text(json.dumps(summ, indent=1, ensure_ascii=False), encoding="utf-8")
    if what in ("full", "all"):
        summ.setdefault("full", {})
        for tag in TARGETS:
            if only and tag not in only:
                continue
            try:
                summ["full"][tag] = run(tag, plan)
            except Exception as e:  # noqa: BLE001
                summ["full"][tag] = {"tag": tag, "error": str(e)[:2000]}
                print(f"{tag} FAILED: {e}", flush=True)
            OUT_JSON.write_text(json.dumps(summ, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
