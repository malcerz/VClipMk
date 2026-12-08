"""P7 Â§16 accuracy suite on real rendered output (synthetic project of the P6 suite, no mocks).

The synthetic clips carry a white bar whose X position encodes exact source time (x = 40 + 200 px/s),
solid colours per clip (cut detection) and 1 kHz audio markers at 0.5 / 6.0 / 11.5 s.
Checks: geometry (no stretching), exact frame counts / PTS for 24->30/48/60 and 16->24, interpolated
frame positions (correct timesteps for non-integer ratios), no interpolation across cuts, no black frames,
audio sync start/middle/end, cache reuse when only subtitles change, cancel + resume without repeating work,
static (procedural) clips never interpolated, VRAM released after the worker.

    .venv310\\Scripts\\python.exe scripts\\test_p7_accuracy.py [--quick]
"""
import copy
import importlib.util
import json
import sys
import threading
import time
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.editing import planner as PLAN  # noqa: E402
from src.editing import timeline as TL  # noqa: E402
from src.editing import validation as VAL  # noqa: E402
from src.postprocess import engine as ENG  # noqa: E402
from src.postprocess import geometry as GEO  # noqa: E402
from src.postprocess import retime as RT  # noqa: E402

_spec = importlib.util.spec_from_file_location("p6acc", ROOT / "scripts" / "test_p6_accuracy.py")
P6 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P6)

RESULTS = []
OUT = paths.REPORTS / "p7_evidence" / "accuracy"


def check(name, ok, detail=None):
    RESULTS.append({"test": name, "pass": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name, json.dumps(detail, ensure_ascii=False, default=str)[:600])


def bar_x(band):
    col = (band.mean(axis=2) > 200).mean(axis=0)
    xs = np.where(col > 0.5)[0]
    return float(xs.mean()) if len(xs) else -1.0


def nvml_used():
    try:
        import pynvml
        pynvml.nvmlInit()
        return pynvml.nvmlDeviceGetMemoryInfo(pynvml.nvmlDeviceGetHandleByIndex(0)).used
    except Exception:
        return None


def expected_src_time(shot_orig, out_frame, out_fps, p_fps, plan_shots_t, idx):
    st = plan_shots_t[idx]
    src_fps = 16 if shot_orig["clip_id"] == "CLIP_002" else 24
    rel = (out_frame - st["start_frame"]) / float(out_fps)
    return shot_orig["source_in_frame"] / src_fps + rel


def main():
    quick = "--quick" in sys.argv
    OUT.mkdir(parents=True, exist_ok=True)
    # ---- geometry
    g = GEO.compute(1280, 704, 1920, 1080, "crop")
    check("G1_ltx_1280x704_to_1080p_exact_16x9_crop", (g.crop_w, g.crop_h, g.aspect_error) == (1248, 702, 0.0), g.as_dict())
    g4 = GEO.compute(1280, 704, 3840, 2160, "crop")
    check("G2_ltx_to_2160p_scale_le_4x", g4.scale_factor <= 4.0 and g4.aspect_error == 0.0, g4.as_dict())
    gl = GEO.compute(1280, 704, 1920, 1080, "letterbox")
    check("G3_letterbox_no_stretch", gl.aspect_error < 0.003 and gl.pad_y > 0, gl.as_dict())

    synth = paths.ensure_inside(paths.TEMP / "p7_synthetic", "projekt syntetyczny P7")
    P6.build_synthetic_project(synth)
    bundle = VAL.load_project_bundle(synth)
    plan = PLAN.build_editing_plan(bundle, mode="script", intensity=0.5, target_fps=24)
    plan["subtitles"]["enabled"] = False

    # ---- retime (pure)
    for fps, exp in (("30/1", 360), ("48/1", 576), ("60/1", 720)):
        d = RT.derive(plan, bundle, 1920, 1080, fps)
        tot = d["plan"]["shots"][-1]["end_frame"]
        cross = 0
        for seg, sh in zip(d["segments"], plan["shots"]):
            lo, hi = min(seg["positions"]), max(seg["positions"])
            if lo < 0 or hi > seg["src_frames"] - 1:
                cross += 1
        check(f"R_{fps.split('/')[0]}fps_total_frames_and_positions_inside_own_clip", tot == exp and cross == 0,
              {"frames": tot, "expected": exp, "segments_outside": cross})
    d60 = RT.derive(plan, bundle, 1920, 1080, "60/1")
    steps = {round(b - a, 6) for s in d60["segments"] if not s["static"] for a, b in zip(s["positions"], s["positions"][1:])}
    check("R_24to60_uses_fractional_timesteps_not_2x", steps <= {0.4, round(16 / 60, 6)}, sorted(steps))

    # ---- real renders
    settings = {"width": 1920, "height": 1080, "fps": "60/1", "upscaler": {"kind": "vsr", "quality": "HIGH"},
                "interpolator": {"kind": "vfg", "mode": "MEDIUM"}, "order": "interp_first", "codec": "h265", "quality": "high"}
    base_vram = nvml_used()
    out60 = OUT / "p7_synth_1080p60_vsr_vfg.mp4"
    t0 = time.perf_counter()
    r = ENG.produce(synth, plan, settings, out60)
    dt = time.perf_counter() - t0
    after_vram = nvml_used()
    pr = TL.probe_media(out60)
    v = pr["video"]
    check("A1_1080p60_exact_frames_duration_geometry",
          v["num_frames"] == 720 and (v["width"], v["height"]) == (1920, 1080) and v["fps_rational"] == "60/1"
          and abs(float(v["stream_duration"]) - 12.0) < 0.02,
          {"frames": v["num_frames"], "w": v["width"], "h": v["height"], "fps": v["fps_rational"],
           "dur": v["stream_duration"], "seconds": round(dt, 2), "pp": r["postprocess"].get("worker")})
    m = P6._measure_audio_markers(out60)
    errs = [x["error_ms"] for x in m]
    check("A2_audio_sync_start_mid_end", all(e is not None and abs(e) <= 30 for e in errs)
          and r["render"]["sync_verification"]["pass"], {"markers": m})
    small = P6._decode_rgb_frames(out60)
    cols = [P6._classify_color(f.reshape(-1, 3).mean(axis=0)) for f in small]
    lum = [float(f.mean()) for f in small]
    check("A3_no_black_or_blended_frames", min(lum) > 40 and all(not c.startswith("OTHER") for c in cols),
          {"min_luma": round(min(lum), 1), "other": [i for i, c in enumerate(cols) if c.startswith("OTHER")][:10]})
    # cut boundaries on the 60 fps grid: colour changes exactly at derived start frames, never a mixed frame
    st60 = d60["plan"]["shots"]
    bad = []
    for k in range(1, len(st60)):
        if st60[k]["clip_id"].split("@")[0] == st60[k - 1]["clip_id"].split("@")[0]:
            continue
        b = st60[k]["start_frame"]
        if cols[b - 1] == cols[b] or cols[b - 1].startswith("OTHER") or cols[b].startswith("OTHER"):
            bad.append({"boundary": b, "before": cols[b - 1], "after": cols[b]})
    check("A4_no_interpolation_across_direct_cuts", not bad,
          {"boundaries": [s["start_frame"] for s in st60[1:]], "bad": bad})
    # interpolated bar position = exact source time (for 24 fps LTX-like clip: x_out = (x_src - crop_x) * 1080/702)
    band = P6._decode_full_res_band(out60, w=1920, h=1080, y_slice=(520, 560))
    devs = []
    for idx, (so, sn) in enumerate(zip(plan["shots"], st60)):
        cid = so["clip_id"]
        geo = GEO.compute(1280, 704 if cid in ("CLIP_001", "CLIP_003") else 720, 1920, 1080)
        for f in range(sn["start_frame"] + 1, min(sn["end_frame"] - 1, sn["start_frame"] + 40)):
            ts = expected_src_time(so, f, 60, 24, st60, idx)
            xs = 40 + 200 * ts + 7.5
            if xs > 1250 or (cid == "CLIP_003" and ts * 24 >= 90):
                continue
            exp = (xs - geo.crop_x) * geo.scale_factor
            got = bar_x(band[f])
            if got >= 0:
                devs.append(abs(got - exp))
    devs = np.array(devs)
    check("A5_interpolated_frames_at_exact_temporal_positions_24to60_and_16to60",
          len(devs) > 100 and float(np.percentile(devs, 95)) <= 6.0,
          {"n": int(len(devs)), "median_px": round(float(np.median(devs)), 2), "p95_px": round(float(np.percentile(devs, 95)), 2),
           "max_px": round(float(devs.max()), 2)})
    seg_stats = r["postprocess"]
    check("A6_static_procedural_clip_not_interpolated", seg_stats["static_segments"] >= 1, seg_stats)
    time.sleep(1.0)
    rel = nvml_used()
    check("A7_vram_released_after_worker", base_vram is None or rel is None or rel - base_vram < 300 * 2 ** 20,
          {"baseline_mib": base_vram and base_vram // 2 ** 20, "after_mib": rel and rel // 2 ** 20})

    # ---- cache: subtitles change -> no re-processing
    plan2 = copy.deepcopy(plan)
    plan2["subtitles"]["enabled"] = True
    r2 = ENG.produce(synth, plan2, settings, OUT / "p7_synth_1080p60_subs.mp4")
    check("C1_subtitle_change_reuses_cache_no_reinterpolation", r2["postprocess"]["processed"] == 0
          and r2["postprocess"]["cache_hits"] == r2["postprocess"]["segments"], {k: r2["postprocess"][k] for k in ("segments", "cache_hits", "processed")})

    # ---- cancel + resume (RIFE, 30 fps, 1440p -> new cache keys)
    s3 = {**settings, "fps": "30/1", "width": 2560, "height": 1440, "interpolator": {"kind": "rife"}}
    flag = {"stop": False, "segments_done": 0}

    def prog(ev):
        if ev.get("stage") == "postprocess" and ev["frame"] > ev["total_frames"] * 0.4:
            flag["stop"] = True
    try:
        ENG.produce(synth, plan, s3, OUT / "p7_synth_cancel.mp4", on_progress=prog, cancel_check=lambda: flag["stop"])
        cancelled = False
    except ENG.PostprocessCancelled:
        cancelled = True
    partial = list((synth / "postprocess" / "cache").glob("*.part.mkv"))
    r3 = ENG.produce(synth, plan, s3, OUT / "p7_synth_1440p30_rife.mp4")
    v3 = TL.probe_media(OUT / "p7_synth_1440p30_rife.mp4")["video"]
    check("Q1_cancel_then_resume_without_repeating_completed_segments",
          cancelled and not partial and 0 < r3["postprocess"]["cache_hits"] < r3["postprocess"]["segments"]
          and v3["num_frames"] == 360 and not (OUT / "p7_synth_cancel.mp4").exists(),
          {"cancelled": cancelled, "partial_files": len(partial), "resume": {k: r3["postprocess"][k] for k in ("segments", "cache_hits", "processed")},
           "frames": v3["num_frames"]})

    if not quick:
        # 16 -> 24 with AI interpolation (shots of the 16 fps clip) and 24 fps native: count + speed
        s4 = {**settings, "fps": "24/1", "width": 1920, "height": 1080, "interpolator": {"kind": "vfg", "mode": "HIGH"}}
        r4 = ENG.produce(synth, plan, s4, OUT / "p7_synth_1080p24_16fps_interp.mp4")
        v4 = TL.probe_media(OUT / "p7_synth_1080p24_16fps_interp.mp4")["video"]
        check("F1_16to24_interpolated_exact_288_frames", v4["num_frames"] == 288 and r4["postprocess"]["interpolated_segments"] >= 1,
              {"frames": v4["num_frames"], "interp_segments": r4["postprocess"]["interpolated_segments"]})
        # 4K + Real-ESRGAN tiled (VRAM bounded)
        s5 = {**settings, "fps": "24/1", "width": 3840, "height": 2160, "upscaler": {"kind": "esrgan", "model": "RealESRGAN_x4plus.pth"},
              "interpolator": {"kind": "none"}}
        r5 = ENG.produce(synth, plan, s5, OUT / "p7_synth_2160p24_esrgan.mp4", range_seconds=(0.0, 4.0))
        v5 = TL.probe_media(OUT / "p7_synth_2160p24_esrgan.mp4")["video"]
        check("F2_4k_esrgan_tiled_excerpt_geometry_and_count", (v5["width"], v5["height"], v5["num_frames"]) == (3840, 2160, 96),
              {"w": v5["width"], "h": v5["height"], "frames": v5["num_frames"], "worker": r5["postprocess"].get("worker")})

    summary = {"passed": sum(r["pass"] for r in RESULTS), "total": len(RESULTS), "results": RESULTS}
    (OUT / "p7_accuracy_tests.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"{summary['passed']}/{summary['total']} PASS")
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
