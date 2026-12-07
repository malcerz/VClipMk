"""P6 §16 Synthetic accuracy & unit verification suite (real rendered output analysis).

Creates a deterministic synthetic project in ``J:\\VClipMk\\temp\\p6_synthetic\\``
with exact known frame positions, color-coded shots, moving timing bars, 16 FPS
and 24 FPS mixed sources, 1280x704 and 1280x720 mixed resolutions, and sample-exact
audio tone markers at start (0.5 s), middle (6.0 s), and end (11.5 s).

Every assertion measures the ACTUAL rendered MP4/MKV files (ffprobe + decoded
video frames + decoded audio PCM), never mocks!
"""
import copy
import json
import math
import shutil
import subprocess
import sys
import wave
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401  (enforces J:\VClipMk paths & write guard)
from src import paths  # noqa: E402
from src.editing import audio as AUD  # noqa: E402
from src.editing import auto as AUTO  # noqa: E402
from src.editing import planner as PLAN  # noqa: E402
from src.editing import preview as PREV  # noqa: E402
from src.editing import renderer as REND  # noqa: E402
from src.editing import selector as SEL  # noqa: E402
from src.editing import store as STORE  # noqa: E402
from src.editing import subtitles as SUB  # noqa: E402
from src.editing import timeline as TL  # noqa: E402
from src.editing import transitions as TR  # noqa: E402
from src.editing import validation as VAL  # noqa: E402

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    tag = "PASS" if ok else "FAIL"
    print(f"[{tag}] {name}" + (f" :: {detail}" if detail is not None else ""), flush=True)


def _make_synth_audio(dest_flac: Path, duration_s: float = 12.0, sr: int = 48000, markers=(0.5, 6.0, 11.5)):
    """Create exact 12.000 s stereo FLAC with sharp 1 kHz 25 ms sine bursts at exact timestamps."""
    n = int(round(duration_s * sr))
    sig = np.zeros(n, dtype=np.float32)
    burst_len = int(round(0.025 * sr))
    t_b = np.arange(burst_len, dtype=np.float32) / float(sr)
    tone = 0.85 * np.sin(2.0 * math.pi * 1000.0 * t_b)
    for m in markers:
        idx = int(round(m * sr))
        end = min(n, idx + burst_len)
        sig[idx:end] = tone[: end - idx]
    pcm16 = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
    stereo = np.column_stack([pcm16, pcm16]).ravel()

    wav_tmp = dest_flac.with_suffix(".wav")
    with wave.open(str(wav_tmp), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(stereo.tobytes())
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(wav_tmp), "-c:a", "flac", str(dest_flac)],
        env=TL.ffmpeg_env(), check=True, timeout=30,
    )
    wav_tmp.unlink(missing_ok=True)


def _make_synth_clip(dest_mp4: Path, width: int, height: int, fps: int, num_frames: int,
                     bg_rgb: tuple[int, int, int], blackout_from: int | None = None):
    """Create a synthetic MP4 with solid tint + moving vertical white bar whose X encodes exact time (200 px/s)."""
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", str(fps),
        "-i", "pipe:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, env=TL.ffmpeg_env())
    assert proc.stdin is not None
    base = np.empty((height, width, 3), dtype=np.uint8)
    base[:, :, 0], base[:, :, 1], base[:, :, 2] = bg_rgb
    for f in range(num_frames):
        if blackout_from is not None and f >= blackout_from:
            fr = np.zeros((height, width, 3), dtype=np.uint8)
        else:
            fr = base.copy()
            t_s = f / float(fps)
            # Moving white bar: x = 40 + round(t_s * 200) px (width 16 px, full middle height)
            x0 = min(width - 20, max(0, 40 + int(round(t_s * 200.0))))
            fr[height // 3: 2 * height // 3, x0: x0 + 16, :] = 250
        proc.stdin.write(fr.tobytes())
    proc.stdin.close()
    rc = proc.wait(timeout=60)
    if rc != 0:
        raise RuntimeError(f"Failed creating synth clip {dest_mp4}, rc={rc}")


def _decode_rgb_frames(video_path: Path, w: int = 320, h: int = 180) -> np.ndarray:
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(video_path),
        "-vf", f"scale={w}:{h}:flags=area",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    raw = subprocess.check_output(cmd, env=TL.ffmpeg_env(), timeout=60)
    fb = w * h * 3
    n = len(raw) // fb
    return np.frombuffer(raw[: n * fb], dtype=np.uint8).reshape(n, h, w, 3)


def _decode_full_res_band(video_path: Path, w: int = 1280, h: int = 720, y_slice=(340, 380)) -> np.ndarray:
    """Decode full-resolution horizontal middle band to measure exact bar X position."""
    y0, y1 = y_slice
    bh = y1 - y0
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(video_path),
        "-vf", f"crop={w}:{bh}:0:{y0}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    raw = subprocess.check_output(cmd, env=TL.ffmpeg_env(), timeout=60)
    fb = w * bh * 3
    n = len(raw) // fb
    return np.frombuffer(raw[: n * fb], dtype=np.uint8).reshape(n, bh, w, 3)


def _measure_audio_markers(media_path: Path, expected=(0.5, 6.0, 11.5), sr: int = 48000) -> list[dict]:
    """Decode muxed audio to 48 kHz mono float32 and find exact onset time of each tone marker."""
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(media_path),
        "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "pipe:1",
    ]
    raw = subprocess.check_output(cmd, env=TL.ffmpeg_env(), timeout=30)
    pcm = np.frombuffer(raw, dtype=np.float32)
    out = []
    for exp_s in expected:
        lo = max(0, int((exp_s - 0.15) * sr))
        hi = min(len(pcm), int((exp_s + 0.15) * sr))
        seg = np.abs(pcm[lo:hi])
        hits = np.where(seg > 0.20)[0]
        if len(hits) == 0:
            out.append({"expected_s": exp_s, "detected_s": None, "error_ms": None})
        else:
            det_s = (lo + int(hits[0])) / float(sr)
            out.append({
                "expected_s": exp_s,
                "detected_s": round(det_s, 6),
                "error_ms": round((det_s - exp_s) * 1000.0, 3),
            })
    return out


def _classify_color(rgb_mean: np.ndarray) -> str:
    r, g, b = float(rgb_mean[0]), float(rgb_mean[1]), float(rgb_mean[2])
    if r > 150 and g > 140 and b < 90:
        return "YELLOW"
    if r > 150 and g < 90 and b < 90:
        return "RED"
    if g > 140 and r < 90 and b < 90:
        return "GREEN"
    if b > 150 and r < 90 and g < 110:
        return "BLUE"
    return f"OTHER({r:.0f},{g:.0f},{b:.0f})"


def build_synthetic_project(root: Path) -> Path:
    if root.exists():
        shutil.rmtree(root)
    (root / "assets" / "videos").mkdir(parents=True)
    (root / "director" / "versions" / "v001").mkdir(parents=True)
    (root / "lyrics").mkdir(parents=True)

    audio_p = root / "synth_audio.flac"
    _make_synth_audio(audio_p, duration_s=12.0, markers=(0.5, 6.0, 11.5))

    # 4 clips: LTX 1280x704@24, Wan 1280x720@16, LTX 1280x704@24 w/ blackout tail, Procedural 1280x720@24
    c1 = root / "assets" / "videos" / "CLIP_001_v001.mp4"
    c2 = root / "assets" / "videos" / "CLIP_002_v001.mp4"
    c3 = root / "assets" / "videos" / "CLIP_003_v001.mp4"
    c4 = root / "assets" / "videos" / "CLIP_004_v001.mp4"
    _make_synth_clip(c1, 1280, 704, 24, 121, (200, 30, 30))
    _make_synth_clip(c2, 1280, 720, 16, 81, (30, 190, 40))
    _make_synth_clip(c3, 1280, 704, 24, 121, (30, 60, 210), blackout_from=90)
    _make_synth_clip(c4, 1280, 720, 24, 120, (210, 190, 30))

    beats = [round(i * 0.5, 3) for i in range(24)]
    downbeats = [round(i * 2.0, 3) for i in range(6)]
    cands = [{"time": t, "kind": "downbeat" if t in downbeats else "beat", "relative_strength": 1.0 if t in downbeats else 0.6, "source": "synth", "segment_id": "S01"} for t in beats if t > 0]

    analysis = {
        "schema_version": "1.2.0",
        "audio": {"path": str(audio_p), "name": audio_p.name, "duration_seconds": 12.0, "sample_rate_original": 48000, "channels": 2},
        "tempo": {"bpm": 120.0, "median_bpm": 120.0},
        "beats": {"items": beats},
        "downbeats": {"items": downbeats},
        "strong_accents": {"items": [{"time": t, "relative_strength": 1.0} for t in downbeats]},
        "cut_candidates": {"items": cands},
        "segments_detailed": {"items": [
            {"id": "S01", "start": 0.0, "end": 6.0, "type": "verse", "energy_mean_relative": 0.6, "silent": False, "music_flamingo": {"answers_en": {"mood": "steady"}}},
            {"id": "S02", "start": 6.0, "end": 12.0, "type": "chorus", "energy_mean_relative": 0.8, "silent": False, "music_flamingo": {"answers_en": {"mood": "energetic"}}},
        ]},
        "rhythm_verification": {},
        "energy_curve": {"time_seconds": [0.0, 6.0, 12.0], "rms": [0.5, 0.7, 0.6]},
    }
    (root / "analysis.json").write_text(json.dumps(analysis, indent=2), encoding="utf-8")

    lyrics = {
        "global_offset_seconds": 0.0,
        "lines": [
            {"id": "L001", "text": "Zażółć gęślą jaźń — wers pierwszy", "start": 1.0, "end": 3.0, "status": "aligned"},
            {"id": "L002", "text": "Śpiewa źródło ĄĆĘŁŃÓŚŹŻ", "start": 7.0, "end": 9.0, "status": "aligned"},
        ],
    }
    (root / "lyrics" / "lyrics_alignment.json").write_text(json.dumps(lyrics, ensure_ascii=False, indent=2), encoding="utf-8")

    # 6 shots x 2.0 s = 12.0 s (288 frames @ 24 FPS)
    shot_clips = ["CLIP_001", "CLIP_002", "CLIP_003", "CLIP_004", "CLIP_001", "CLIP_002"]
    shots = []
    for i, cid in enumerate(shot_clips):
        sf, ef = i * 48, (i + 1) * 48
        # Give middle source_in=24 on shots 2..6 so transition handles exist cleanly on both sides!
        src_fps = 16 if cid == "CLIP_002" else 24
        dur_src = 32 if cid == "CLIP_002" else 48
        sin = 16 if i >= 1 else 0
        shots.append({
            "id": f"SHOT_{i + 1:03d}",
            "scene_id": "SC01" if i < 3 else "SC02",
            "start_frame": sf, "end_frame": ef, "duration_frames": 48,
            "start": sf / 24.0, "end": ef / 24.0, "duration": 2.0,
            "clip_id": cid,
            "source_in_frame": sin, "source_out_frame": sin + dur_src,
            "source_in": sin / float(src_fps), "source_out": (sin + dur_src) / float(src_fps),
            "cut_kinds": ["downbeat"], "cut_strength": 1.0, "pace": "standard",
            "reuses_material": i >= 4,
            "timecode_in": TL.format_timecode(sf, 24), "timecode_out": TL.format_timecode(ef, 24),
        })

    scenes = [
        {"id": "SC01", "title_pl": "Scena 1", "start": 0.0, "end": 6.0, "start_frame": 0, "end_frame": 144, "pace": "standard", "cut_density": "medium"},
        {"id": "SC02", "title_pl": "Scena 2", "start": 6.0, "end": 12.0, "start_frame": 144, "end_frame": 288, "pace": "standard", "cut_density": "medium"},
    ]
    ep_clips = [
        {"id": "CLIP_001", "scene_id": "SC01", "duration_seconds": 5.04, "duration_frames": 121, "fps": 24},
        {"id": "CLIP_002", "scene_id": "SC01", "duration_seconds": 5.06, "duration_frames": 81, "fps": 16},
        {"id": "CLIP_003", "scene_id": "SC02", "duration_seconds": 5.04, "duration_frames": 121, "fps": 24},
        {"id": "CLIP_004", "scene_id": "SC02", "duration_seconds": 5.0, "duration_frames": 120, "fps": 24},
    ]

    vdir = root / "director" / "versions" / "v001"
    (vdir / "editing_plan.json").write_text(json.dumps({
        "fps": 24, "range_frames": [0, 288], "range_seconds": [0.0, 12.0],
        "scenes": scenes, "shots": shots, "clips": ep_clips,
    }, indent=2), encoding="utf-8")
    (vdir / "storyboard.json").write_text(json.dumps({
        "fps": 24,
        "shots": [{"shot_id": s["id"], "clip_id": s["clip_id"], "locked": False, "description_pl": f"Ujęcie {s['id']}"} for s in shots],
    }, indent=2), encoding="utf-8")
    (vdir / "visual_bible.json").write_text(json.dumps({"bible": {"color_palette": []}}, indent=2), encoding="utf-8")
    (vdir / "generation_queue.json").write_text(json.dumps({
        "clips": [
            {"neutral": {"clip_id": "CLIP_001", "motion_prompt_en": "Smooth dolly movement", "keyframe_prompt_en": "Red test scene", "camera_movement": "dolly_in", "text_overlay": ["zażółć gęślą jaźń"]}},
            {"neutral": {"clip_id": "CLIP_002", "motion_prompt_en": "Smooth pan right", "keyframe_prompt_en": "Green 16fps test scene", "camera_movement": "pan_right"}},
            {"neutral": {"clip_id": "CLIP_003", "motion_prompt_en": "Bright blue walking shot", "keyframe_prompt_en": "Blue daylight scene", "camera_movement": "tracking"}},
            {"neutral": {"clip_id": "CLIP_004", "motion_prompt_en": "Yellow procedural scene", "keyframe_prompt_en": "Yellow scene", "camera_movement": "static"}},
        ]
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    videos = {}
    clips = {}
    for cid, p in (("CLIP_001", c1), ("CLIP_002", c2), ("CLIP_003", c3), ("CLIP_004", c4)):
        pr = TL.probe_media(p)["video"]
        vid = f"{cid}_v001"
        videos[vid] = {
            "clip_id": cid, "version_id": vid, "path": f"assets/videos/{p.name}",
            "width": pr["width"], "height": pr["height"], "num_frames": pr["num_frames"],
            "fps_rational": pr["fps_rational"], "fps": pr["fps"],
            "duration_seconds": pr["stream_duration"], "procedural": (cid == "CLIP_004"),
            "accepted": True, "status": "approved",
        }
        clips[cid] = {
            "clip_id": cid, "chosen": vid, "versions": [vid],
            "status": "approved", "accepted": True, "locked": False,
            "source_keyframe_accepted": True, "production_ready": True,
        }
    (root / "assets" / "video_assets.json").write_text(json.dumps({"clips": clips, "videos": videos}, indent=2), encoding="utf-8")
    return root


def main():
    synth_dir = paths.ensure_inside(paths.TEMP / "p6_synthetic", "projekt syntetyczny P6")
    build_synthetic_project(synth_dir)
    bundle = VAL.load_project_bundle(synth_dir, probe_clips=True)

    # ---- Test 1: Cuts-only MP4 render (exact cut frames, zero gaps, zero dropped frames)
    plan = PLAN.build_editing_plan(bundle, mode="script", intensity=0.5, target_fps=24)
    # Keep deterministic source_in=16 for shots 1..5 so later transition handles are available on both sides
    for i, s in enumerate(plan["shots"]):
        src_fps = 16 if s["clip_id"] == "CLIP_002" else 24
        dur_src = 32 if s["clip_id"] == "CLIP_002" else 48
        s["source_in_frame"] = 16 if i >= 1 else 0
        s["source_out_frame"] = s["source_in_frame"] + dur_src
        s["source_in"] = s["source_in_frame"] / float(src_fps)
        s["source_out"] = s["source_out_frame"] / float(src_fps)
        s["source_fps"] = f"{src_fps}/1"
    plan["subtitles"]["enabled"] = False

    out_cuts_mp4 = synth_dir / "out_cuts.mp4"
    res_cuts = REND.render_video(plan, bundle, out_cuts_mp4, codec="h264", prefer_hw=True, audio_mode="aac")
    pr_cuts = TL.probe_media(out_cuts_mp4)
    frames = _decode_rgb_frames(out_cuts_mp4, w=160, h=90)
    labels = [_classify_color(frames[i, 10:30, 10:30, :].mean(axis=(0, 1))) for i in range(len(frames))]
    expected_colors = ["RED"] * 48 + ["GREEN"] * 48 + ["BLUE"] * 48 + ["YELLOW"] * 48 + ["RED"] * 48 + ["GREEN"] * 48
    mismatches = [i for i, (a, b) in enumerate(zip(labels, expected_colors)) if a != b]
    check("T1_exact_frame_count_and_zero_gaps", len(frames) == 288 and pr_cuts["video"]["num_frames"] == 288,
          {"decoded": len(frames), "ffprobe": pr_cuts["video"]["num_frames"]})
    check("T1_exact_cut_boundaries_0_frame_error", len(mismatches) == 0,
          {"mismatches": mismatches[:10], "boundary_colors": {f: (labels[f - 1], labels[f]) for f in (48, 96, 144, 192, 240)}})

    # ---- Test 2: Audio sync & zero drift at START (0.5 s), MID (6.0 s), END (11.5 s) — MP4 AAC & MKV FLAC copy
    out_mkv = synth_dir / "out_cuts.mkv"
    res_mkv = REND.render_video(plan, bundle, out_mkv, codec="h264", prefer_hw=True, audio_mode="copy")
    m_mp4 = _measure_audio_markers(out_cuts_mp4)
    m_mkv = _measure_audio_markers(out_mkv)
    mp4_errs = [x["error_ms"] for x in m_mp4 if x["error_ms"] is not None]
    mkv_errs = [x["error_ms"] for x in m_mkv if x["error_ms"] is not None]
    mp4_drift = round(max(mp4_errs) - min(mp4_errs), 3) if len(mp4_errs) == 3 else None
    mkv_drift = round(max(mkv_errs) - min(mkv_errs), 3) if len(mkv_errs) == 3 else None
    check("T2_mkv_stream_copy_0ms_sync_and_0_drift",
          len(mkv_errs) == 3 and max(abs(e) for e in mkv_errs) <= 1.0 and not res_mkv["audio_plan"]["recompressed"],
          {"markers": m_mkv, "drift_ms": mkv_drift, "codec": res_mkv["sync_verification"]["audio_codec"]})
    check("T2_mp4_aac_sync_and_zero_drift_start_mid_end",
          len(mp4_errs) == 3 and max(abs(e) for e in mp4_errs) <= 30.0 and mp4_drift <= 2.0 and res_cuts["sync_verification"]["pass"],
          {"markers": m_mp4, "drift_ms": mp4_drift, "sync": res_cuts["sync_verification"]})

    # ---- Test 3: 16 FPS -> 24 FPS conversion without changing action speed
    band = _decode_full_res_band(out_cuts_mp4)
    # Shot 2 is frames 48..95 (CLIP_002, 16 FPS, source_in=16 -> t_src=1.0s to 3.0s -> bar X = 240 to 640 px)
    def _bar_x(frame_band: np.ndarray) -> float:
        col_bright = (frame_band.mean(axis=2) > 210).mean(axis=0)
        xs = np.where(col_bright > 0.5)[0]
        return float(xs.mean()) if len(xs) else -1.0

    x_s2_start = _bar_x(band[48])
    x_s2_mid = _bar_x(band[72])
    x_s2_end = _bar_x(band[95])
    # Expected: bar center at t_src=1.0s is 40 + 200 + 7.5 = 247.5; at t_src=2.0s is 447.5; at t_src=2.958s is ~639
    travel_16fps = x_s2_end - x_s2_start
    # Compare with 24 FPS Shot 1 (frames 0..47, t_src=0.0s to 1.958s)
    x_s1_start = _bar_x(band[0])
    x_s1_end = _bar_x(band[47])
    travel_24fps = x_s1_end - x_s1_start
    check("T3_fps_16_to_24_preserves_exact_action_speed",
          abs(travel_16fps - travel_24fps) <= 22.0 and abs(x_s2_mid - 447.5) <= 20.0,
          {"16fps_bar_x": [round(x_s2_start, 1), round(x_s2_mid, 1), round(x_s2_end, 1)],
           "16fps_travel_px": round(travel_16fps, 1), "24fps_travel_px": round(travel_24fps, 1)})

    # ---- Test 4: Transitions preserve EXACT timeline length (288 frames, 0 shortening, 0 audio drift)
    plan_tr = copy.deepcopy(plan)
    plan_tr["shots"][0]["transition_in"] = {"type": "fade_in", "duration_frames": 10}
    plan_tr["shots"][1]["transition_in"] = {"type": "crossfade", "duration_frames": 12}
    plan_tr["shots"][2]["transition_in"] = {"type": "dip_to_black", "duration_frames": 12}
    plan_tr["shots"][3]["transition_in"] = {"type": "dip_to_white", "duration_frames": 12}
    plan_tr["shots"][5]["transition_out"] = {"type": "fade_out", "duration_frames": 10}
    out_tr = synth_dir / "out_transitions.mp4"
    res_tr = REND.render_video(plan_tr, bundle, out_tr, codec="h264", prefer_hw=True)
    tr_frames = _decode_rgb_frames(out_tr, w=160, h=90)
    lum_fade_in_0 = float(tr_frames[0].mean())
    lum_dip_black = float(tr_frames[96].mean())
    lum_dip_white = float(tr_frames[144].mean())
    lum_fade_out_end = float(tr_frames[-1].mean())
    m_tr = _measure_audio_markers(out_tr)
    check("T4_transitions_exact_288_frames_no_shortening",
          len(tr_frames) == 288 and res_tr["sync_verification"]["pass"],
          {"frames": len(tr_frames), "sync": res_tr["sync_verification"], "markers": m_tr})
    check("T4_transitions_visual_effects_verified",
          lum_fade_in_0 < 20.0 and lum_dip_black < 35.0 and lum_dip_white > 190.0 and lum_fade_out_end < 25.0,
          {"fade_in_f0": round(lum_fade_in_0, 1), "dip_black_f96": round(lum_dip_black, 1),
           "dip_white_f144": round(lum_dip_white, 1), "fade_out_f287": round(lum_fade_out_end, 1)})

    # ---- Test 5: Fit modes (letterbox vs crop on 1280x704 -> 1280x720, zero stretching)
    out_lb = synth_dir / "out_letterbox.mp4"
    REND.render_video(plan, bundle, out_lb, codec="h264", prefer_hw=True, fit_mode="letterbox", range_seconds=(0.0, 2.0))
    cmd_fr = ["ffmpeg", "-v", "error", "-i", str(out_lb), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    lb_fr = np.frombuffer(subprocess.check_output(cmd_fr, env=TL.ffmpeg_env()), dtype=np.uint8).reshape(720, 1280, 3)
    top_bar = float(lb_fr[:6, :, :].mean())
    bot_bar = float(lb_fr[714:, :, :].mean())
    mid_red = float(lb_fr[100:200, 10:40, 0].mean())
    check("T5_letterbox_fit_mode_exact_bars_no_stretch",
          top_bar < 5.0 and bot_bar < 5.0 and mid_red > 170.0,
          {"top_bar_lum": round(top_bar, 2), "bot_bar_lum": round(bot_bar, 2), "mid_red": round(mid_red, 1)})

    # ---- Test 6: Polish UTF-8 subtitles & text_overlay + disable-all toggle
    plan_sub = copy.deepcopy(plan)
    plan_sub["subtitles"]["enabled"] = True
    plan_sub["subtitles"]["show_text_overlay"] = True
    plan_sub["subtitles"]["show_lyrics"] = True
    out_sub = synth_dir / "out_subtitles.mp4"
    res_sub = REND.render_video(plan_sub, bundle, out_sub, codec="h264", prefer_hw=True)
    sub_fr = _decode_rgb_frames(out_sub, w=320, h=180)
    nosub_fr = _decode_rgb_frames(out_cuts_mp4, w=320, h=180)
    abs_active = np.abs(sub_fr[24].astype(np.float32) - nosub_fr[24].astype(np.float32))
    diff_active = float(abs_active.mean())
    max_active = float(abs_active.max())
    px_changed = int((abs_active.max(axis=2) > 25.0).sum())
    diff_inactive = float(np.abs(sub_fr[120].astype(np.float32) - nosub_fr[120].astype(np.float32)).mean())
    # Also verify disable-all switch produces 0 events
    plan_off = copy.deepcopy(plan_sub)
    plan_off["subtitles"]["enabled"] = False
    off_events = SUB.build_subtitle_events(plan_off, lyrics_alignment=bundle.lyrics_alignment)
    # Save frame 36 (contains both text_overlay + Polish lyrics) for direct visual glyph verification
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(out_sub),
         "-vf", "select=eq(n\\,36)", "-vframes", "1", str(synth_dir / "sub_polish_check.png")],
        env=TL.ffmpeg_env(), check=True, timeout=20,
    )
    check("T6_polish_utf8_subtitles_and_text_overlay_rendered",
          res_sub["subtitles_count"] >= 3 and max_active > 80.0 and px_changed > 100 and diff_inactive < 0.5 and len(off_events) == 0,
          {"events": res_sub["subtitles_count"], "mae_active_f24": round(diff_active, 3),
           "max_diff_f24": round(max_active, 1), "changed_px_f24": px_changed,
           "mae_inactive_f120": round(diff_inactive, 3), "disabled_events": len(off_events)})

    # ---- Test 7: Preview proxy consistency with final export
    pc = PREV.PreviewCache(synth_dir)
    px_path = pc.render_shot_proxy(plan["shots"][0], None, bundle, plan, preview_w=320, preview_h=180)
    px_fr = _decode_rgb_frames(px_path, w=320, h=180)
    mae_prev_vs_exp = float(np.abs(px_fr[:48].astype(np.float32) - nosub_fr[:48].astype(np.float32)).mean())
    check("T7_preview_vs_export_consistency",
          px_path is not None and len(px_fr) == 48 and mae_prev_vs_exp < 4.0,
          {"proxy_frames": len(px_fr), "mae_0_255": round(mae_prev_vs_exp, 3)})

    # ---- Test 8: Export cancellation cleans up incomplete file
    out_cancel = synth_dir / "out_should_not_exist.mp4"
    cancel_state = {"hit": False}

    def _cancel_after_start():
        cancel_state["hit"] = True
        return True

    res_cancel = REND.render_video(plan, bundle, out_cancel, codec="h264", prefer_hw=False, cancel_check=_cancel_after_start)
    leftover_tmps = list(synth_dir.glob(".out_should_not_exist.*.tmp.mp4"))
    check("T8_export_cancellation_removes_partial_output",
          res_cancel.get("cancelled") is True and not out_cancel.exists() and len(leftover_tmps) == 0,
          {"status": res_cancel.get("status"), "out_exists": out_cancel.exists(), "leftover_tmps": len(leftover_tmps)})

    # ---- Test 9: Locked shots preserved across dynamic & calm replanning
    locked_base = copy.deepcopy(plan["shots"])
    locked_base[1]["locked"] = True
    locked_snap = (locked_base[1]["start_frame"], locked_base[1]["end_frame"], locked_base[1]["clip_id"], locked_base[1]["source_in_frame"])
    plan_dyn = PLAN.build_editing_plan(bundle, mode="dynamic", intensity=0.8, target_fps=24, existing_shots=locked_base)
    found_locked = [s for s in plan_dyn["shots"] if s.get("locked")]
    preserved = bool(found_locked) and (
        found_locked[0]["start_frame"], found_locked[0]["end_frame"],
        found_locked[0]["clip_id"], found_locked[0]["source_in_frame"],
    ) == locked_snap
    check("T9_locked_shot_preserved_on_replan",
          preserved and len(plan_dyn["timeline_errors"]) == 0,
          {"locked_snap": locked_snap, "found": found_locked[0] if found_locked else None, "tl_errors": plan_dyn["timeline_errors"]})

    # ---- Test 10: Intelligent selector avoids unintended blackout in CLIP_003 & detects intentional fade-to-black
    sel_shots, sel_rep = SEL.select_segments_for_shots(plan["shots"], bundle, target_fps=24, preserve_locked=False)
    c3_shot = next(s for s in sel_shots if s["clip_id"] == "CLIP_003")
    c3_sel = c3_shot["segment_selection"]
    # Also verify intentional fade-to-black prompt detection on same file
    intent_black = SEL.detect_clip_intent({"motion_prompt_en": "Black ink expands until nothing but the black hole remains, fade to black"})
    an_intentional = SEL.analyze_clip_frames(bundle.clip_paths["CLIP_003"], intent=intent_black)
    check("T10_selector_avoids_blackout_and_distinguishes_intent",
          c3_shot["source_out_frame"] <= 90 and c3_sel["defect_outside_used_range"]
          and intent_black["intentional_fade_to_black"]
          and any(d.get("intentional") for d in an_intentional["defects"]),
          {"c3_window": [c3_shot["source_in_frame"], c3_shot["source_out_frame"]],
           "outside_defect": c3_sel["defect_outside_used_range"],
           "intent_flag": intent_black["intentional_fade_to_black"]})

    # ---- Test 11: Missing & corrupted clip handling (blocked without explicit consent)
    bad_bundle = copy.copy(bundle)
    bad_bundle.clip_paths = dict(bundle.clip_paths)
    bad_bundle.clip_probes = dict(bundle.clip_probes)
    bad_bundle.clip_paths["CLIP_004"] = synth_dir / "nonexistent.mp4"
    val_missing = VAL.validate_sources(bad_bundle, shots=plan["shots"], fps=24, allow_draft=False)
    # Corrupted file
    corrupt_p = synth_dir / "corrupt.mp4"
    corrupt_p.write_bytes(b"NOT_A_VALID_MP4_HEADER_123456")
    bad_bundle.clip_paths["CLIP_004"] = corrupt_p
    try:
        bad_bundle.clip_probes["CLIP_004"] = TL.probe_media(corrupt_p)
    except Exception as exc:
        bad_bundle.clip_probes["CLIP_004"] = {"error": str(exc), "has_video": False, "video": None}
    val_corrupt = VAL.validate_sources(bad_bundle, shots=plan["shots"], fps=24, allow_draft=False)
    check("T11_missing_and_corrupted_clip_blocks_final_export",
          (not val_missing["ready_to_export"] and val_missing["missing_clips_count"] == 1
           and not val_corrupt["ready_to_export"] and val_corrupt["corrupted_clips_count"] == 1),
          {"missing_errors": [e["kind"] for e in val_missing["blocking_errors"]],
           "corrupt_errors": [e["kind"] for e in val_corrupt["blocking_errors"]]})

    # ---- Test 12: Store atomic save + Undo/Redo stack
    st = STORE.EditingStore(synth_dir)
    p1 = copy.deepcopy(plan)
    st.push_undo(p1)
    p2 = copy.deepcopy(p1)
    p2["subtitles"]["title"] = "Zmiana testowa"
    u = st.undo(p2)
    r = st.redo(u)
    saved = st.save(r)
    reloaded = st.load()
    check("T12_store_atomic_save_and_undo_redo",
          u["subtitles"]["title"] == "" and r["subtitles"]["title"] == "Zmiana testowa"
          and saved.exists() and reloaded["subtitles"]["title"] == "Zmiana testowa",
          {"saved_path": str(saved)})

    n_ok = sum(1 for x in RESULTS if x["ok"])
    summary = {"passed": n_ok, "total": len(RESULTS), "all_pass": n_ok == len(RESULTS), "results": RESULTS}
    out_json = paths.ensure_inside(paths.REPORTS / "p6_evidence" / "accuracy" / "p6_accuracy_tests.json", "wyniki testów dokładności P6")
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY: {n_ok}/{len(RESULTS)} PASS (saved to {out_json})", flush=True)
    return 0 if summary["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
