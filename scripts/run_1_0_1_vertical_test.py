"""1.0.1 real-generation check (GPU, ~15–25 min): social 9:16 format end-to-end on 2 short clips + 480p exports.

    .venv310\\Scripts\\python.exe scripts\\run_1_0_1_vertical_test.py

Song: Rxbyn — "Bad Side", instrumental 75 s derivative (JamendoLyrics, CC BY), the finished 16:9 P7.1 test project.
1. hard-linked duplicate ``_v916`` -> format 9:16, test budget (fragment 20–30 s, max 2 unique clips), profile
   "Szybki", generation 480p, export 480p; P1/P2 must come from cache (no new analysis)
2. P3 Director (only the stages invalidated by the format), P4 storyboard, P5 clips — all vertical, natively
3. P6/P7 export 480x854 with a lyric-style caption: proportions, safe area of the caption, A/V sync
4. hard-linked duplicate ``_h480`` (16:9, untouched material) -> 480p export 854x480 without any AI regeneration
Evidence: reports/1_0_1_evidence/vertical.json + frames (CC BY material only).
"""
import hashlib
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
from src.production import formats as FMT  # noqa: E402
from src.production import projects as PRJ  # noqa: E402
from src.production.orchestrator import Orchestrator  # noqa: E402

BASE = "Rxbyn_-_Bad_Side_instrumental_75s_8634a953"
EVID = paths.REPORTS / "1_0_1_evidence"
R = {"checks": [], "timeline": []}
CAPTION = "Zażółć gęślą jaźń — napis testowy 1.0.1"


def check(name, ok, **info):
    R["checks"].append({"name": name, "pass": bool(ok), **info})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(info, ensure_ascii=False, default=str)[:300], flush=True)


def probe(p):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,r_frame_rate,duration:format=duration",
                          "-of", "json", str(p)], capture_output=True, text=True, env=paths.child_env()).stdout
    d = json.loads(out)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), {})
    a = next((s for s in d["streams"] if s["codec_type"] == "audio"), {})
    return {"width": v.get("width"), "height": v.get("height"), "fps": v.get("r_frame_rate"), "v_dur": float(v.get("duration") or 0),
            "a_dur": float(a.get("duration") or 0), "dur": float(d["format"]["duration"])}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def step(label, fn):
    t0 = time.time()
    print(f"--- {label} …", flush=True)
    r = fn()
    R["timeline"].append({"step": label, "seconds": round(time.time() - t0, 1)})
    print(f"--- {label}: {time.time() - t0:.1f} s", flush=True)
    return r


def text_bbox(png, w, h):
    """Bounding box of caption pixels (near-white, absent in the frame without caption) — compared with the safe area."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(png), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, env=paths.child_env(), check=True).stdout
    a = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3).astype(int)
    m = (a.min(axis=2) > 235)
    ys, xs = np.nonzero(m)
    if len(xs) == 0:
        return None
    return {"x0": int(xs.min()), "x1": int(xs.max()), "y0": int(ys.min()), "y1": int(ys.max()), "px": int(m.sum())}


def frame(video, t, out):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", str(video), "-frames:v", "1", str(out)],
                   env=paths.child_env(), check=True)
    return out


def caption_check(video):
    """Caption pixels = difference between the export and the same fragment rendered without subtitles (identical
    frames otherwise), so bright picture content is never mistaken for text."""
    import numpy as np
    dst = paths.PROJECTS / f"{BASE}_v916"
    from src.editing import store as STORE
    orch = Orchestrator(dst, PRJ.audio_of(dst))
    es = {"mode": "script", "intensity": 0.5, "subtitles": False, "show_lyrics": False, "transitions": False,
          "production": orch.production_settings()}
    nosub = paths.ensure_inside(paths.TEMP / "t101_nosub.mp4", "test")
    orch.run_edit(es, output_path=nosub, preview=True)
    plan = STORE.EditingStore(dst).load()
    plan["subtitles"]["enabled"] = True  # the project keeps its caption
    STORE.EditingStore(dst).save(plan)

    def rgb(v, t, name):
        f = frame(v, t, EVID / name)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, env=paths.child_env(), check=True).stdout
        return np.frombuffer(raw, dtype=np.uint8).reshape(854, 480, 3).astype(int)
    a, b = rgb(video, 4.5, "v916_480p_caption.png"), rgb(nosub, 4.5, "v916_480p_nocaption.png")
    m = np.abs(a - b).max(axis=2) > 40
    ys, xs = np.nonzero(m)
    (EVID / "v916_480p_nocaption.png").unlink(missing_ok=True)
    nosub.unlink(missing_ok=True)
    bb = {"x0": int(xs.min()), "x1": int(xs.max()), "y0": int(ys.min()), "y1": int(ys.max()), "px": int(m.sum())} if len(xs) else None
    ok = bool(bb) and bb["y1"] <= 854 * 0.80 + 2 and bb["x1"] <= 480 * 0.85 + 2 and bb["x0"] >= 480 * 0.07 - 2 and bb["y0"] >= 854 * 0.11
    check("caption inside the Shorts / Reels / TikTok safe area (bottom 20 %, right 15 %, left 7 %, top 11 %)", ok, bbox=bb,
          safe={"y_max": int(854 * 0.8), "x_max": int(480 * 0.85), "x_min": int(480 * 0.07), "y_min": int(854 * 0.11)})


def vertical():
    dst = paths.PROJECTS / f"{BASE}_v916"
    shutil.rmtree(dst, ignore_errors=True)
    PRJ.duplicate(paths.PROJECTS / BASE, "v916")
    orch = Orchestrator(dst, PRJ.audio_of(dst), on_event=lambda ev: ev.get("kind") in ("done", "error", "format") and
                        print("   ·", ev.get("stage"), ev.get("kind"), (ev.get("label_pl") or "")[:160], flush=True))
    an0 = sha(dst / "analysis.json")
    orch.set_inputs(quality_profile="fast", budget_profile="test", gen_resolution="480p", export_resolution="480p",
                    budget_overrides={"excerpt_start": 20.0, "excerpt_seconds": 10.0, "max_clips": 2}, aspect="9:16")
    check("format 9:16: stages marked for update before regeneration",
          all(orch.state.summary()[k] == "needs_update" for k in ("scenario", "storyboard", "shots")), status=orch.state.summary())
    t_p1 = (orch.state.data.get("timings") or {}).get("P1")
    step("P3 scenariusz 9:16", orch.run_scenario)
    check("P1 music analysis not repeated", sha(dst / "analysis.json") == an0 and (orch.state.data.get("timings") or {}).get("P1") == t_p1)
    d = orch.state.director_dir()
    gq = json.loads((d / "generation_queue.json").read_text(encoding="utf-8"))
    b = gq["config"]["budget"]
    n_clips = len(gq["clips"])
    neutral = [c["neutral"] for c in gq["clips"]]
    check("Director export in 9:16 (budget + every clip vertical)", b["aspect"] == "9:16" and b["height"] > b["width"]
          and all(n["height"] > n["width"] for n in neutral), version=d.name, clips=n_clips, budget=[b["width"], b["height"]])
    vert_words = sum(1 for n in neutral if any(k in (n.get("keyframe_prompt_en") or "").lower() for k in ("vertical", "9:16", "tall", "portrait")))
    R["prompt_samples"] = [{"clip": n["clip_id"], "image_prompt_en": (n.get("keyframe_prompt_en") or "")[:400]} for n in neutral]
    check("Director prompts describe a vertical composition", vert_words >= 1, clips_with_vertical_wording=vert_words, of=n_clips)
    orch.accept_scenario("auto")
    step("P4 storyboard 9:16", lambda: orch.run_storyboard(mode="auto"))
    items = orch.state.storyboard_items()
    dims = {i["clip_id"]: [i.get("width"), i.get("height")] for i in items}
    check("P4 keyframes generated vertically (never cropped from landscape)",
          items and all(i["status"] != "missing" and (i.get("height") or 0) > (i.get("width") or 0) for i in items), keyframes=dims)
    orch.accept_storyboard("auto")
    step("P5 klipy 9:16 480p", orch.run_shots)
    shots = orch.state.shot_items()
    clip_probe = {}
    for s in shots:
        if s.get("path"):
            p = Path(s["path"]) if Path(s["path"]).is_absolute() else dst / s["path"]
            if not p.exists():
                p = dst / "assets" / s["path"]
            clip_probe[s["clip_id"]] = probe(p) if p.exists() else None
    ai = [s for s in shots if not s.get("procedural")]
    check(f"P5: {len(ai)} AI clip(s) generated natively vertical at the 480p tier",
          1 <= len(ai) <= 2 and all(clip_probe.get(s["clip_id"]) and clip_probe[s["clip_id"]]["height"] > clip_probe[s["clip_id"]]["width"]
                                    and min(clip_probe[s["clip_id"]]["width"], clip_probe[s["clip_id"]]["height"]) <= 512 for s in ai),
          clips=clip_probe, models=[s.get("model") for s in shots])
    orch.accept_shots("auto")
    # first export builds the montage plan; then a caption is added and the 480p 9:16 export is made with it
    from src.editing import store as STORE
    es = {"mode": "script", "intensity": 0.5, "subtitles": True, "show_lyrics": False, "transitions": False,
          "production": orch.production_settings()}
    step("P6/P7 plan", lambda: orch.run_edit(es, preview=True))
    plan = STORE.EditingStore(dst).load()
    r0 = plan["editing"]["range_seconds"]
    plan["subtitles"]["custom_entries"] = [{"id": "T101", "kind": "custom", "start": r0[0] + 2.0, "end": r0[0] + 7.0,
                                            "text": CAPTION, "position": "bottom"}]
    STORE.EditingStore(dst).save(plan)
    rec = step("P7 eksport 480p 9:16", lambda: orch.run_edit(es))
    pr = probe(rec["path"])
    check("export 480x854 (9:16), whole fragment, A/V sync verified",
          (pr["width"], pr["height"]) == (480, 854) and rec["sync_pass"] and abs(pr["v_dur"] - pr["a_dur"]) < 0.1
          and abs(pr["dur"] - (r0[1] - r0[0])) < 0.15, probe=pr, file=Path(rec["path"]).name, export=rec)
    check("480p exported without AI upscaling", es["production"]["upscaler"]["kind"] == "lanczos")
    caption_check(rec["path"])
    R["vertical_project"] = dst.name
    R["vertical_export"] = {k: rec[k] for k in ("width", "height", "fps", "codec", "size_bytes", "duration_s", "sync_pass", "aspect",
                                                 "gen_resolution")}
    return orch


def horizontal_480():
    dst = paths.PROJECTS / f"{BASE}_h480"
    shutil.rmtree(dst, ignore_errors=True)
    PRJ.duplicate(paths.PROJECTS / BASE, "h480")
    orch = Orchestrator(dst, PRJ.audio_of(dst))
    va0, ia0 = sha(dst / "assets" / "video_assets.json"), sha(dst / "assets" / "image_assets.json")
    summ0 = orch.state.summary()
    orch.set_inputs(export_resolution="480p")
    es = {"mode": "script", "intensity": 0.5, "subtitles": True, "show_lyrics": False, "transitions": False,
          "production": orch.production_settings()}
    rec = step("P7 eksport 480p 16:9 (bez regeneracji)", lambda: orch.run_edit(es))
    pr = probe(rec["path"])
    check("16:9 export 854x480, A/V sync verified", (pr["width"], pr["height"]) == (854, 480) and rec["sync_pass"]
          and abs(pr["v_dur"] - pr["a_dur"]) < 0.1, probe=pr, file=Path(rec["path"]).name)
    check("export-resolution change: no image / clip regenerated, stages still accepted",
          sha(dst / "assets" / "video_assets.json") == va0 and sha(dst / "assets" / "image_assets.json") == ia0
          and all(orch.state.summary()[k] == summ0[k] for k in ("scenario", "storyboard", "shots")), status=orch.state.summary())
    frame(rec["path"], 5.0, EVID / "h480_frame.png")
    R["horizontal_export"] = {k: rec[k] for k in ("width", "height", "fps", "codec", "size_bytes", "duration_s", "sync_pass")}


def main():
    EVID.mkdir(parents=True, exist_ok=True)
    if "--caption-only" in sys.argv:  # re-check the caption of the existing 9:16 export (no generation)
        prev = json.loads((EVID / "vertical.json").read_text(encoding="utf-8"))
        R.update({k: v for k, v in prev.items() if k != "checks"})
        R["checks"] = [c for c in prev["checks"] if c["name"] != "vertical" and not c["name"].startswith("caption")]
        exp = sorted((paths.PROJECTS / f"{BASE}_v916" / "exports").glob("*_9x16_ROBOCZY.mp4"))[-1]
        caption_check(exp)
        R["vertical_project"] = f"{BASE}_v916"
        R["caption_recheck"] = "PIL absent in .venv310: frame decoding switched to ffmpeg rawvideo; export not regenerated"
        (EVID / "vertical.json").write_text(json.dumps(R, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        bad = [c["name"] for c in R["checks"] if not c["pass"]]
        print(f"\n{len(R['checks']) - len(bad)}/{len(R['checks'])} PASS" + (f" — FAIL: {bad}" if bad else ""))
        return 1 if bad else 0
    t0 = time.time()
    for fn in (horizontal_480, vertical):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            check(fn.__name__, False, error=repr(e), tb=traceback.format_exc()[-1500:])
    R["total_seconds"] = round(time.time() - t0, 1)
    (EVID / "vertical.json").write_text(json.dumps(R, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    bad = [c["name"] for c in R["checks"] if not c["pass"]]
    print(f"\n{len(R['checks']) - len(bad)}/{len(R['checks'])} PASS" + (f" — FAIL: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
