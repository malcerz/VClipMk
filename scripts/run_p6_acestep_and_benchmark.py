"""P6 §14 Real ACE-Step music video test & §15 Encoder benchmark suite.

Runs strictly on existing P3/P4/P5 assets of ``projects/acestep_postpunk_95eb493b_p4economy``
WITHOUT regenerating any image or video clip and WITHOUT writing anything to C:.

Outputs inside project directory (gitignored):
  * ACE_STEP_P6_EXCERPT_30S.mp4
  * ACE_STEP_P6_STANDARD.mp4
  * ACE_STEP_P6_DYNAMIC.mp4
  * ACE_STEP_P6_CALM.mp4
  * ACE_STEP_P6_STANDARD_LOSSLESS_AUDIO.mkv

Visual review sheets (private, gitignored):
  * reports/p6_evidence/private/acestep_review/sheet_*.jpg (every single shot: start/mid/end!)
  * reports/p6_evidence/private/acestep_review/clip_focus_{002,004,008,017}.jpg

Public sanitized metrics:
  * reports/p6_evidence/benchmark/p6_export_benchmark.json
  * reports/p6_evidence/acestep_p6_summary.json
"""
import copy
import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.editing import auto as AUTO  # noqa: E402
from src.editing import planner as PLAN  # noqa: E402
from src.editing import renderer as REND  # noqa: E402
from src.editing import selector as SEL  # noqa: E402
from src.editing import timeline as TL  # noqa: E402
from src.editing import transitions as TR  # noqa: E402
from src.editing import validation as VAL  # noqa: E402

PROJ = paths.PROJECTS / "acestep_postpunk_95eb493b_p4economy"
PRIV_DIR = paths.REPORTS / "p6_evidence" / "private" / "acestep_review"


def _extract_frame_pil(video_path: Path, timestamp_s: float, w: int = 320, h: int = 180) -> Image.Image:
    cmd = [
        "ffmpeg", "-v", "error", "-ss", f"{max(0.0, timestamp_s):.4f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    raw = subprocess.check_output(cmd, env=TL.ffmpeg_env(), timeout=20)
    if len(raw) < w * h * 3:
        return Image.new("RGB", (w, h), (0, 0, 0))
    return Image.frombytes("RGB", (w, h), raw[: w * h * 3])


def _make_full_video_review_boards(video_path: Path, plan: dict, out_dir: Path, prefix: str = "standard"):
    """Extract start / mid / end frame of EVERY SINGLE SHOT in the rendered film into high-clarity review sheets."""
    out_dir.mkdir(parents=True, exist_ok=True)
    shots = plan["shots"]
    tw, th = 320, 180
    rows_per_sheet = 6
    saved = []
    for sheet_idx in range(0, len(shots), rows_per_sheet):
        chunk = shots[sheet_idx: sheet_idx + rows_per_sheet]
        canvas = Image.new("RGB", (tw * 3, th * len(chunk)), (18, 20, 26))
        for r, sh in enumerate(chunk):
            s0, s1 = float(sh["start"]), float(sh["end"])
            dur = max(0.05, s1 - s0)
            times = [s0 + min(0.08, dur * 0.1), s0 + dur * 0.5, max(s0, s1 - min(0.10, dur * 0.1))]
            tags = ["START", "MID", "END"]
            for c, (t, tag) in enumerate(zip(times, tags)):
                im = _extract_frame_pil(video_path, t, tw, th)
                dr = ImageDraw.Draw(im)
                dr.rectangle([0, 0, tw, 20], fill=(0, 0, 0))
                dr.text((4, 3), f"{sh['id']} {sh['clip_id']} {tag} t={t:.2f}s (src {sh.get('source_in_frame')}-{sh.get('source_out_frame')})", fill=(255, 255, 255))
                canvas.paste(im, (c * tw, r * th))
        p = out_dir / f"{prefix}_shots_{sheet_idx + 1:02d}_{sheet_idx + len(chunk):02d}.jpg"
        canvas.save(p, format="JPEG", quality=88)
        saved.append(str(p))
    return saved


def _make_clip_focus_strip(video_path: Path, shot: dict, out_path: Path):
    """5-point inspection strip of one specific shot in the rendered video."""
    tw, th = 384, 216
    s0, s1 = float(shot["start"]), float(shot["end"])
    dur = max(0.05, s1 - s0)
    canvas = Image.new("RGB", (tw * 5, th), (15, 15, 18))
    for i, frac in enumerate((0.02, 0.25, 0.50, 0.75, 0.96)):
        t = s0 + dur * frac
        im = _extract_frame_pil(video_path, t, tw, th)
        dr = ImageDraw.Draw(im)
        dr.rectangle([0, 0, tw, 22], fill=(0, 0, 0))
        dr.text((6, 4), f"{shot['id']} {shot['clip_id']} {int(frac * 100)}% t={t:.2f}s", fill=(255, 255, 255))
        canvas.paste(im, (i * tw, 0))
    canvas.save(out_path, format="JPEG", quality=90)


def main():
    print("=== Loading ACE-Step project bundle ===", flush=True)
    bundle = VAL.load_project_bundle(PROJ, probe_clips=True)
    print(f"Audio: {bundle.audio_path.name}, dur={bundle.audio_probe['audio']['duration']}s, codec={bundle.audio_probe['audio']['codec']}", flush=True)
    print(f"P3 shots: {len(bundle.editing_plan['shots'])}, clips probed: {len(bundle.clip_probes)}", flush=True)

    # 1. Verify strict gating: final export WITHOUT allow_draft MUST be blocked because clips are unaccepted!
    blocked_res = AUTO.auto_create_music_video(
        PROJ, PROJ / "SHOULD_NOT_CREATE.mp4", mode="script", allow_draft=False,
    )
    assert blocked_res["status"] == "blocked", f"Expected blocked final export, got {blocked_res['status']}"
    print(f"[PASS] Final export without allow_draft blocked cleanly: {len(blocked_res['validation']['draft_only_issues'])} unaccepted clip issues.", flush=True)

    # 2. First export 30 s excerpt (§14)
    print("\n=== Step 14a: 30s Excerpt Export ===", flush=True)
    res_30s = AUTO.auto_create_music_video(
        PROJ, PROJ / "ACE_STEP_P6_EXCERPT_30S.mp4",
        mode="script", intensity=0.5, codec="h264", prefer_hw=True, quality="standard",
        fit_mode="crop", audio_mode="aac", subtitles_enabled=True, show_lyrics=False,
        range_seconds=(0.0, 30.0), allow_draft=True,
    )
    print("30s excerpt:", res_30s["status"], res_30s["render"]["render_seconds"], "s,",
          res_30s["render"]["average_fps"], "FPS, sync=", res_30s["render"]["sync_verification"]["pass"], flush=True)

    # 3. Full video in 3 intensities (§14): STANDARD (script default), DYNAMIC, CALM
    variants = [
        ("STANDARD", "ACE_STEP_P6_STANDARD.mp4", "script", 0.50),
        ("DYNAMIC", "ACE_STEP_P6_DYNAMIC.mp4", "dynamic", 0.75),
        ("CALM", "ACE_STEP_P6_CALM.mp4", "calm", 0.25),
    ]
    variant_summaries = {}
    standard_plan = None
    standard_sel = None

    for tag, fname, mode, inten in variants:
        print(f"\n=== Step 14b: Full Music Video [{tag}] (mode={mode}, intensity={inten}) ===", flush=True)
        out_p = PROJ / fname
        res = AUTO.auto_create_music_video(
            PROJ, out_p, mode=mode, intensity=inten,
            codec="h264", prefer_hw=True, quality="standard",
            width=1280, height=720, fps=24, fit_mode="crop",
            audio_mode="aac", subtitles_enabled=True, show_lyrics=False,
            allow_draft=True,
        )
        pl = res["plan"]
        rd = res["render"]
        if tag == "STANDARD":
            standard_plan = pl
            standard_sel = res["selection_report"]
        variant_summaries[tag] = {
            "file": fname,
            "mode": mode,
            "intensity": inten,
            "status": res["status"],
            "draft_export": res["draft_export"],
            "shots": len(pl["shots"]),
            "unique_clips_used": len({s["clip_id"] for s in pl["shots"]}),
            "statistics": pl["statistics"],
            "conflicts": pl["conflicts"],
            "timeline_errors": pl["timeline_errors"],
            "subtitles_count": rd["subtitles_count"],
            "render_seconds": rd["render_seconds"],
            "prep_seconds": rd["prep_seconds"],
            "average_fps": rd["average_fps"],
            "output_size_mb": rd["output_size_mb"],
            "sync_verification": rd["sync_verification"],
            "audio_plan": rd["audio_plan"],
        }
        print(
            f"  [{tag}] status={res['status']} shots={len(pl['shots'])} "
            f"mean_shot={pl['statistics']['shot_seconds']['mean']}s conflicts={len(pl['conflicts'])} "
            f"render={rd['render_seconds']}s ({rd['average_fps']} FPS) size={rd['output_size_mb']}MB "
            f"sync={rd['sync_verification']['pass']}",
            flush=True,
        )

    # Save CLIP_002, CLIP_004, CLIP_008, CLIP_017 detailed selector telemetry
    focus_clips = {}
    for cid in ("CLIP_002", "CLIP_004", "CLIP_008", "CLIP_017"):
        shs = [s for s in standard_plan["shots"] if s["clip_id"] == cid]
        focus_clips[cid] = {
            "clip_analysis": standard_sel["per_clip"].get(cid),
            "shots": [
                {
                    "shot_id": s["id"],
                    "start": s["start"], "end": s["end"], "duration": s["duration"],
                    "source_in_frame": s["source_in_frame"], "source_out_frame": s["source_out_frame"],
                    "segment_selection": s.get("segment_selection"),
                    "text_overlay": s.get("text_overlay"),
                }
                for s in shs
            ],
        }

    # Generate full-film visual review boards (ALL 24 shots start/mid/end + focus strips) in private folder
    print("\n=== Generating full-video visual review sheets (private) ===", flush=True)
    sheets = _make_full_video_review_boards(PROJ / "ACE_STEP_P6_STANDARD.mp4", standard_plan, PRIV_DIR, prefix="standard")
    for cid in ("CLIP_002", "CLIP_004", "CLIP_008", "CLIP_017"):
        sh = next((s for s in standard_plan["shots"] if s["clip_id"] == cid), None)
        if sh:
            _make_clip_focus_strip(PROJ / "ACE_STEP_P6_STANDARD.mp4", sh, PRIV_DIR / f"focus_{cid}.jpg")
    print(f"Saved {len(sheets)} review sheets + 4 focus strips to {PRIV_DIR}", flush=True)

    # 4. Encoder Benchmark (§15): H.264 / H.265 / AV1 (NVENC cuts & transitions) + CPU fallback + MKV lossless audio
    print("\n=== Step 15: Export Encoder Benchmark (full 84s, 2016 frames @ 24 FPS) ===", flush=True)
    plan_cuts = copy.deepcopy(standard_plan)
    plan_trans = copy.deepcopy(standard_plan)
    plan_trans["shots"] = TR.apply_script_transitions(
        plan_trans["shots"], scenes=plan_trans.get("scenes"),
        crossfade_on_scene_change=True, fade_in_frames=12, fade_out_frames=18,
        scene_transition_type="crossfade", scene_transition_frames=12,
    )
    # Also add a few internal crossfades so transitions benchmark exercises real xfade work
    for idx in (2, 7, 13, 19):
        if idx < len(plan_trans["shots"]):
            plan_trans["shots"][idx]["transition_in"] = {"type": "crossfade", "duration_frames": 12}

    bench_cases = [
        ("h264_nvenc_cuts", "h264", True, "mp4", "aac", plan_cuts, False),
        ("h264_nvenc_transitions", "h264", True, "mp4", "aac", plan_trans, True),
        ("hevc_nvenc_cuts", "h265", True, "mp4", "aac", plan_cuts, False),
        ("hevc_nvenc_transitions", "h265", True, "mp4", "aac", plan_trans, True),
        ("av1_nvenc_cuts", "av1", True, "mp4", "aac", plan_cuts, False),
        ("av1_nvenc_transitions", "av1", True, "mp4", "aac", plan_trans, True),
        ("libx264_cpu_cuts", "h264", False, "mp4", "aac", plan_cuts, False),
        ("libx265_cpu_cuts", "h265", False, "mp4", "aac", plan_cuts, False),
        ("mkv_h264_nvenc_flac_copy", "h264", True, "mkv", "copy", plan_cuts, False),
    ]

    bench_dir = paths.ensure_inside(paths.TEMP / "p6_bench_outputs", "wyniki benchmarku P6")
    bench_dir.mkdir(parents=True, exist_ok=True)
    bench_results = []

    for name, codec, hw, cont, amode, pl, has_tr in bench_cases:
        out_f = (PROJ / "ACE_STEP_P6_STANDARD_LOSSLESS_AUDIO.mkv") if name == "mkv_h264_nvenc_flac_copy" else (bench_dir / f"{name}.{cont}")
        r = REND.render_video(
            pl, bundle, output_path=out_f, codec=codec, prefer_hw=hw, quality="standard",
            width=1280, height=720, fps=24, fit_mode="crop", audio_mode=amode,
        )
        tel = r["telemetry"]
        rec = {
            "case": name,
            "codec": codec,
            "encoder": r["encoder"]["actual_encoder"],
            "backend": r["encoder"]["backend"],
            "container": cont,
            "with_transitions": has_tr,
            "audio_recompressed": r["audio_plan"]["recompressed"],
            "audio_codec": r["sync_verification"]["audio_codec"],
            "prep_seconds": r["prep_seconds"],
            "render_seconds": r["render_seconds"],
            "total_seconds": r["total_seconds"],
            "average_fps": r["average_fps"],
            "output_size_mb": r["output_size_mb"],
            "output_size_bytes": r["output_size_bytes"],
            "vram_peak_mib": round(tel["vram_peak_bytes"] / 2**20, 1) if tel.get("vram_peak_bytes") else None,
            "ram_peak_gib": round(tel["ram_peak_bytes"] / 2**30, 2) if tel.get("ram_peak_bytes") else None,
            "ffmpeg_rss_peak_mib": round(tel["ffmpeg_rss_peak_bytes"] / 2**20, 1) if tel.get("ffmpeg_rss_peak_bytes") else None,
            "cpu_mean_pct": tel.get("cpu_mean_pct"),
            "gpu_util_mean_pct": tel.get("gpu_util_mean_pct"),
            "power_mean_w": tel.get("power_mean_w"),
            "power_peak_w": tel.get("power_peak_w"),
            "energy_joules": tel.get("energy_joules"),
            "energy_wh": tel.get("energy_wh"),
            "video_frames": r["sync_verification"]["video_frames"],
            "video_duration_s": r["sync_verification"]["video_duration_s"],
            "audio_duration_s": r["sync_verification"]["audio_duration_s"],
            "video_minus_audio_s": r["sync_verification"]["video_minus_audio_s"],
            "sync_pass": r["sync_verification"]["pass"],
            "transition_issues_count": len(r["transition_issues"]),
        }
        bench_results.append(rec)
        print(
            f"  {name:26s}: {rec['encoder']:11s} render={rec['render_seconds']:5.2f}s ({rec['average_fps']:6.1f} FPS) "
            f"prep={rec['prep_seconds']:.3f}s size={rec['output_size_mb']:5.2f}MB "
            f"RSS={rec['ffmpeg_rss_peak_mib']}MiB VRAM={rec['vram_peak_mib']}MiB "
            f"P={rec['power_mean_w']}W E={rec['energy_joules']}J sync={rec['sync_pass']}",
            flush=True,
        )
        # Clean temporary benchmark files (keep the project's MKV and 3 MP4s)
        if out_f.parent == bench_dir:
            out_f.unlink(missing_ok=True)

    # Write sanitized JSON reports (no private paths or lyrics!)
    b_out = paths.REPORTS / "p6_evidence" / "benchmark" / "p6_export_benchmark.json"
    b_out.write_text(json.dumps({
        "project_id": PROJ.name,
        "duration_s": 84.0,
        "frames": 2016,
        "resolution": "1280x720",
        "fps": "24/1",
        "encoders_available": REND.detect_encoders(),
        "results": bench_results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    s_out = paths.REPORTS / "p6_evidence" / "acestep_p6_summary.json"
    s_out.write_text(json.dumps({
        "project_id": PROJ.name,
        "audio_duration_s": bundle.audio_probe["audio"]["duration"],
        "audio_codec": bundle.audio_probe["audio"]["codec"],
        "audio_sample_rate": bundle.audio_probe["audio"]["sample_rate"],
        "final_export_blocked_without_acceptance": True,
        "unaccepted_clips_count": len(blocked_res["validation"]["draft_only_issues"]),
        "excerpt_30s": {
            "status": res_30s["status"],
            "render_seconds": res_30s["render"]["render_seconds"],
            "average_fps": res_30s["render"]["average_fps"],
            "output_size_mb": res_30s["render"]["output_size_mb"],
            "sync_verification": res_30s["render"]["sync_verification"],
        },
        "variants": variant_summaries,
        "focus_clips": focus_clips,
        "review_sheets_count": len(sheets),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nDONE! Saved benchmark -> {b_out} and summary -> {s_out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
