"""Intelligent clip fragment selection (P6 §5).

Analyzes every frame of a generated video clip using OpenCV (luminance, contrast,
CIE Lab color delta vs frame 0 and vs running median, frame-to-frame difference,
frozen-frame runs, Farneback optical flow magnitude, sudden scene-cut spikes)
combined with existing P5 VideoQC results (DINOv2 drift, SFace identity drift).

Key rules (§5):
  * Distinguish INTENTIONAL fade-to-black / darkening / static shots from
    unintended defects based on screenplay + clip prompt.
  * Avoid character deformation, unintended scene cuts, frozen frames (unless
    intentionally static), abrupt color shifts (unless prompt calls for light
    shift), accidental blackouts, and unnecessarily repeating identical ranges
    when the same clip serves multiple shots.
  * If a defective region lies OUTSIDE the chosen ``[source_in, source_out)``
    window, report it as ``defect_outside_used_range`` and DO NOT demand
    automatic regeneration of the whole clip.
"""
import re
from pathlib import Path

import numpy as np

from src.editing import sync_verify as SV
from src.editing import timeline as TL

INTENTIONAL_BLACKOUT_RE = re.compile(
    r"\b(fade\s+to\s+black|fading\s+into\s+darkness|fade\s+into\s+darkness|"
    r"merging\s+with\s+the\s+darkness|nothing\s+but\s+the\s+black|black\s+hole\s+remains|"
    r"black\s+ink\s+expands|black\s+void|swallowed\s+by\s+the\s+darkening|"
    r"turning\s+into\s+darkness|pitch\s+black|black\s+screen|hold\s+on\s+black|"
    r"darken\s+completely|consumed\s+by\s+darkness)\b",
    re.I,
)
INTENTIONAL_STATIC_RE = re.compile(
    r"\b(remains\s+static|camera\s+remains\s+static|completely\s+still|static\s+frame|"
    r"still\s+image|subtle|slight|gentle|minimal|micro-movement|barely\s+moving|"
    r"locked-off|calm|motionless)\b",
    re.I,
)
INTENTIONAL_COLOR_SHIFT_RE = re.compile(
    r"\b(light\s+shifts|lighting\s+shifts|color\s+shifts|shifts\s+from\s+\w+\s+to\s+\w+|"
    r"warm\s+yellow\s+to\s+cool|towards\s+evening|sunset|sunrise|neon\s+flicker|glow)\b",
    re.I,
)
DYNAMIC_MOTION_RE = re.compile(
    r"\b(walk|walks|walking|run|running|dolly|pan|tracking|orbit|turn|turns|turning|"
    r"wind|rain|driving|dynamic|fast|zoom|push-in|pull-out|gesture|raises|flips|draws|expands)\b",
    re.I,
)


def detect_clip_intent(clip_neutral: dict | None, scene: dict | None = None, procedural: bool = False) -> dict:
    """Infer intentional fade-to-black, intentional staticness, and intentional light shift
    from clip prompt, camera_movement, and scene description."""
    cn = clip_neutral or {}
    sc = scene or {}
    text = " ".join(
        str(x or "")
        for x in (
            cn.get("motion_prompt_en"),
            cn.get("keyframe_prompt_en"),
            cn.get("description_pl"),
            sc.get("action_pl"),
            sc.get("title_pl"),
        )
    )
    cam = str(cn.get("camera_movement") or "").lower().strip()
    intent_black = bool(INTENTIONAL_BLACKOUT_RE.search(text)) or procedural
    wants_dyn = bool(DYNAMIC_MOTION_RE.search(text)) or cam not in ("", "static", "none")
    intent_static = procedural or (bool(INTENTIONAL_STATIC_RE.search(text)) and not wants_dyn) or (cam == "static" and not wants_dyn)
    intent_color_shift = bool(INTENTIONAL_COLOR_SHIFT_RE.search(text))
    return {
        "intentional_fade_to_black": intent_black,
        "intentional_static": intent_static,
        "intentional_color_shift": intent_color_shift,
        "wants_motion": wants_dyn,
    }


def _rgb_to_lab_mean(bgr_small: np.ndarray) -> np.ndarray:
    """Fast CIE Lab mean of a downscaled BGR frame (pure NumPy, matches P4/P5 _rgb2lab)."""
    rgb = bgr_small[:, :, ::-1].astype(np.float32) / 255.0
    rgb = np.where(rgb > 0.04045, ((rgb + 0.055) / 1.055) ** 2.4, rgb / 12.92)
    M = np.array(
        [[0.4124564, 0.3575761, 0.1804375],
         [0.2126729, 0.7151522, 0.0721750],
         [0.0193339, 0.1191920, 0.9503041]],
        dtype=np.float32,
    )
    xyz = rgb.reshape(-1, 3) @ M.T
    xyz[:, 0] /= 0.95047
    xyz[:, 2] /= 1.08883
    f = np.where(xyz > 0.008856, np.cbrt(np.maximum(xyz, 0.0)), 7.787 * xyz + 16.0 / 116.0)
    L = 116.0 * f[:, 1] - 16.0
    a = 500.0 * (f[:, 0] - f[:, 1])
    b = 200.0 * (f[:, 1] - f[:, 2])
    return np.array([float(L.mean()), float(a.mean()), float(b.mean())], dtype=np.float32)


def analyze_clip_frames(
    video_path: str | Path,
    qc_meta: dict | None = None,
    intent: dict | None = None,
    procedural: bool = False,
) -> dict:
    """Compute per-frame quality telemetry for intelligent window selection.

    Uses OpenCV if available (standard in ``environments/comfyui``; falls back to
    FFmpeg raw gray/rgb pipe in ``.venv310`` if cv2 is absent).
    """
    intent = intent or {
        "intentional_fade_to_black": procedural,
        "intentional_static": procedural,
        "intentional_color_shift": False,
        "wants_motion": not procedural,
    }
    frames_bgr = _decode_small_frames(video_path, width=160, height=90)
    n = len(frames_bgr)
    if n == 0:
        return {"num_frames": 0, "error": "Brak klatek", "per_frame_penalty": [], "defects": []}

    grays = [0.114 * f[:, :, 0].astype(np.float32) + 0.587 * f[:, :, 1].astype(np.float32) + 0.299 * f[:, :, 2].astype(np.float32) for f in frames_bgr]
    lums = np.array([float(g.mean()) for g in grays], dtype=np.float32)
    stds = np.array([float(g.std()) for g in grays], dtype=np.float32)
    labs = np.array([_rgb_to_lab_mean(f) for f in frames_bgr], dtype=np.float32)
    lab0 = labs[0]
    de_from_start = np.linalg.norm(labs - lab0[None, :], axis=1)
    lab_med = np.median(labs, axis=0)
    de_from_med = np.linalg.norm(labs - lab_med[None, :], axis=1)

    diffs = np.zeros(n, dtype=np.float32)
    for i in range(1, n):
        diffs[i] = float(np.mean(np.abs(grays[i] - grays[i - 1])))

    # Optical flow magnitude sampled (if cv2 available, else gradient-based motion proxy)
    flow_mag = np.zeros(n, dtype=np.float32)
    try:
        import cv2
        step = max(1, n // 30)
        for i in range(0, n - step, step):
            fl = cv2.calcOpticalFlowFarneback(
                grays[i].astype(np.uint8), grays[i + step].astype(np.uint8),
                None, 0.5, 2, 11, 2, 5, 1.1, 0,
            )
            m = float(np.sqrt(fl[..., 0] ** 2 + fl[..., 1] ** 2).mean()) / float(step)
            flow_mag[i: min(n, i + step)] = m
        if n > step:
            flow_mag[n - step:] = flow_mag[max(0, n - step - 1)]
    except Exception:
        # Lightweight proxy from frame diffs when cv2 is not installed in .venv310
        flow_mag[:] = diffs / 8.0

    # Classify per-frame defects
    med_diff = float(np.median(diffs[1:])) if n > 1 else 0.0
    penalties = np.zeros(n, dtype=np.float32)
    defects: list[dict] = []

    # 1. Blackout / near-blank frames (lum < 14 and std < 6)
    black_mask = (lums < 14.0) & (stds < 6.0)
    if not procedural and black_mask.any():
        runs = _mask_runs(black_mask)
        for a, b in runs:
            if intent.get("intentional_fade_to_black"):
                # Keep the active fade progression, strongly penalize excessive solid-black hold (> 10 frames)
                # so the selected window captures the actual visual darkening rather than static black tail.
                if b - a > 10:
                    penalties[a + 10: b] += 3.5
                else:
                    penalties[a: b] += 0.4
                defects.append({
                    "kind": "intentional_blackout_tail", "start_frame": a, "end_frame": b,
                    "intentional": True,
                    "detail_pl": f"Zamierzone wygaszenie do czerni (kl. {a}–{b - 1}) zgodne ze scenariuszem/promptem.",
                })
            else:
                penalties[a: b] += 6.0
                defects.append({
                    "kind": "unintended_blackout", "start_frame": a, "end_frame": b,
                    "intentional": False,
                    "detail_pl": f"Niezamierzone wygaszenie do czerni (kl. {a}–{b - 1}).",
                })

    # 2. Sudden scene-cut spikes (frame-to-frame jump far above clip median)
    cut_thresh = max(22.0, med_diff * 5.0)
    cut_frames = [int(i) for i in range(1, n) if diffs[i] > cut_thresh]
    for cf in cut_frames:
        penalties[max(0, cf - 2): min(n, cf + 3)] += 5.0
        defects.append({
            "kind": "sudden_scene_cut", "start_frame": cf, "end_frame": cf + 1,
            "intentional": False,
            "detail_pl": f"Nagła zmiana kadru/cięcia w kl. {cf} (diff={diffs[cf]:.1f}).",
        })

    # 3. Frozen frame runs (consecutive diffs < 0.45)
    frozen_mask = diffs < 0.45
    frozen_mask[0] = False
    if not procedural and not intent.get("intentional_static"):
        for a, b in _mask_runs(frozen_mask):
            if b - a >= 10:
                if intent.get("intentional_fade_to_black") and black_mask[a:b].mean() > 0.7:
                    continue
                penalties[a: b] += 2.5
                defects.append({
                    "kind": "frozen_frames", "start_frame": a, "end_frame": b,
                    "intentional": False,
                    "detail_pl": f"Zamrożony obraz przez {b - a} kl. (kl. {a}–{b - 1}).",
                })

    # 4. Abrupt color shift / chromaticity anomaly (a, b channels only — NOT luminance fade!)
    # Using chromaticity ΔC = sqrt((a - a_med)^2 + (b - b_med)^2) prevents intentional
    # bright-to-dark fades from falsely flagging the clean bright opening frames as color errors.
    chroma_from_med = np.linalg.norm(labs[:, 1:3] - lab_med[None, 1:3], axis=1)
    chroma_thresh = 16.0 if intent.get("intentional_color_shift") else 14.0
    anom_mask = (chroma_from_med > chroma_thresh) & (~black_mask)
    if not procedural and anom_mask.any():
        for a, b in _mask_runs(anom_mask):
            if b - a >= 4:
                w = 1.2 if intent.get("intentional_color_shift") else 3.0
                penalties[a: b] += w
                defects.append({
                    "kind": "color_shift_anomaly", "start_frame": a, "end_frame": b,
                    "intentional": bool(intent.get("intentional_color_shift")),
                    "max_chroma_delta": round(float(chroma_from_med[a:b].max()), 2),
                    "detail_pl": (
                        f"Przejściowa zmiana kolorystyki kl. {a}–{b - 1} "
                        f"(maks. ΔC od mediany {float(chroma_from_med[a:b].max()):.1f})."
                    ),
                })

    # 5. Incorporate P5 VideoQC sampled DINO & SFace drift (at 0%, 25%, 50%, 75%, 100%)
    checks = (qc_meta or {}).get("checks") or {}
    ad = checks.get("appearance_drift") or {}
    sample_frames = ad.get("sample_frames") or []
    dino_vs_first = ad.get("dino_vs_first") or []
    if len(sample_frames) >= 2 and len(dino_vs_first) == len(sample_frames) - 1:
        for idx_pos, sim in enumerate(dino_vs_first):
            sf_a = int(sample_frames[idx_pos])
            sf_b = min(n, int(sample_frames[idx_pos + 1]) + 1)
            if sim < 0.50:
                if intent.get("intentional_fade_to_black") and black_mask.any():
                    # Darkening towards intentional fade-to-black naturally lowers DINO vs frame 0
                    # Penalize only the very tail if fully dark, not the opening progression
                    continue
                penalties[sf_a: sf_b] += (0.55 - sim) * 6.0
                defects.append({
                    "kind": "visual_drift_dino", "start_frame": sf_a, "end_frame": sf_b,
                    "intentional": False, "dino_sim": round(float(sim), 4),
                    "detail_pl": f"Dryf wizualny DINO={sim:.2f} w strefie kl. {sf_a}–{sf_b - 1}.",
                })

    fc = checks.get("face_consistency") or {}
    sface_cos = fc.get("sface_cosines") or []
    if sface_cos and len(sample_frames) >= len(sface_cos):
        for idx_pos, sim in enumerate(sface_cos):
            if sim < 0.25:
                sf_center = int(sample_frames[idx_pos])
                half = max(6, n // 8)
                a, b = max(0, sf_center - half), min(n, sf_center + half)
                penalties[a: b] += (0.30 - sim) * 8.0
                defects.append({
                    "kind": "face_identity_drift", "start_frame": a, "end_frame": b,
                    "intentional": False, "sface_sim": round(float(sim), 4),
                    "detail_pl": f"Dryf tożsamości twarzy SFace={sim:.2f} w okolicy kl. {sf_center}.",
                })

    return {
        "num_frames": n,
        "intent": intent,
        "mean_luminance": round(float(lums.mean()), 2),
        "min_luminance": round(float(lums.min()), 2),
        "max_delta_e_start": round(float(de_from_start.max()), 2),
        "max_delta_e_med": round(float(de_from_med.max()), 2),
        "mean_optical_flow": round(float(flow_mag.mean()), 4),
        "per_frame_penalty": [round(float(x), 3) for x in penalties],
        "defects": defects,
    }


def _mask_runs(mask: np.ndarray) -> list[tuple[int, int]]:
    runs = []
    start = None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(mask)))
    return runs


def _decode_small_frames(video_path: str | Path, width: int = 160, height: int = 90) -> list[np.ndarray]:
    """Decode all video frames downscaled to width x height BGR (OpenCV first, FFmpeg fallback)."""
    try:
        import cv2
        cap = cv2.VideoCapture(str(video_path))
        if cap.isOpened():
            out = []
            while True:
                ok, fr = cap.read()
                if not ok:
                    break
                out.append(cv2.resize(fr, (width, height), interpolation=cv2.INTER_AREA))
            cap.release()
            if out:
                return out
    except Exception:
        pass

    from src.process_utils import silent_check_output
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(video_path),
        "-vf", f"scale={width}:{height}:flags=area",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
    ]
    raw = silent_check_output(cmd, env=TL.ffmpeg_env(), timeout=60, log_module="selector")
    frame_bytes = width * height * 3
    n = len(raw) // frame_bytes
    if n <= 0:
        return []
    arr = np.frombuffer(raw[: n * frame_bytes], dtype=np.uint8).reshape(n, height, width, 3)
    return [arr[i].copy() for i in range(n)]


def select_best_window(
    analysis: dict,
    req_frames: int,
    used_ranges: list[tuple[int, int]] | None = None,
    handle_before: int = 0,
    handle_after: int = 0,
    prefer_start: int | None = None,
) -> dict:
    """Pick the cleanest ``[in_frame, out_frame)`` of exact length ``req_frames``
    inside a clip, respecting transition handles and penalizing overlap with
    previously used ranges of the same clip.
    """
    n = int(analysis.get("num_frames") or 0)
    pen = np.array(analysis.get("per_frame_penalty") or [0.0] * n, dtype=np.float64)
    used_ranges = used_ranges or []

    if n <= 0 or req_frames <= 0:
        return {"source_in_frame": 0, "source_out_frame": 0, "score": 0.0, "overlap_ratio": 0.0,
                "active_defects": [], "outside_defects": list(analysis.get("defects") or []),
                "requires_regeneration": False}

    # Ensure handles fit if possible
    min_in = min(handle_before, max(0, n - req_frames))
    max_in = max(min_in, n - req_frames - handle_after)
    if max_in < min_in:
        min_in = 0
        max_in = max(0, n - req_frames)

    if req_frames >= n:
        best_in, best_out = 0, n
    else:
        # Prefix sums for O(1) window penalty
        csum = np.concatenate([[0.0], np.cumsum(pen)])
        best_cost = float("inf")
        best_in = min_in

        for s in range(min_in, max_in + 1):
            e = s + req_frames
            # Average per-frame defect penalty across window (and handles with lower weight)
            h_s = max(0, s - handle_before)
            h_e = min(n, e + handle_after)
            core_pen = float(csum[e] - csum[s]) / float(req_frames)
            handle_pen = float((csum[h_e] - csum[h_s]) - (csum[e] - csum[s])) / float(max(1, (h_e - h_s) - req_frames)) if (h_e - h_s) > req_frames else 0.0

            # Overlap penalty against previously used ranges of the same clip (avoid repeating identical fragment)
            max_ov = 0.0
            for ua, ub in used_ranges:
                ov = max(0, min(e, ub) - max(s, ua))
                max_ov = max(max_ov, ov / float(req_frames))
            overlap_pen = 2.0 * max_ov

            # Mild preference for natural continuity / earlier start when quality is tied
            if prefer_start is not None:
                pos_bias = 0.05 * abs(s - prefer_start) / float(max(1, n))
            else:
                pos_bias = 0.08 * (s / float(max(1, n)))

            cost = core_pen + 0.35 * handle_pen + overlap_pen + pos_bias
            if cost < best_cost - 1e-9:
                best_cost = cost
                best_in = s

        best_out = best_in + req_frames

    # Classify defects as inside vs outside the chosen [best_in, best_out) window
    active_defects = []
    outside_defects = []
    for d in analysis.get("defects") or []:
        da, db = int(d["start_frame"]), int(d["end_frame"])
        ov = max(0, min(best_out, db) - max(best_in, da))
        if ov > 0:
            active_defects.append({**d, "overlap_frames": ov})
        else:
            outside_defects.append(d)

    # Calculate final overlap ratio with previously used ranges
    ov_ratio = 0.0
    for ua, ub in used_ranges:
        ov_ratio = max(ov_ratio, max(0, min(best_out, ub) - max(best_in, ua)) / float(max(1, best_out - best_in)))

    severe_active = [d for d in active_defects if not d.get("intentional") and d["kind"] in ("unintended_blackout", "sudden_scene_cut", "face_identity_drift")]
    win_pen = float(pen[best_in:best_out].mean()) if best_out > best_in else 0.0

    return {
        "source_in_frame": int(best_in),
        "source_out_frame": int(best_out),
        "window_penalty": round(win_pen, 3),
        "overlap_ratio": round(ov_ratio, 3),
        "active_defects": active_defects,
        "outside_defects": outside_defects,
        "defect_outside_used_range": bool(outside_defects) and not bool(severe_active),
        "suggest_regeneration_optional": bool(severe_active),
        "requires_regeneration": False,  # NEVER forced automatically (§5)
    }


def select_segments_for_shots(
    shots: list[dict],
    bundle,
    target_fps,
    preserve_locked: bool = True,
) -> tuple[list[dict], dict]:
    """Run intelligent segment selection across all shots using existing clips.

    Preserves ``locked`` and manually trimmed shots when ``preserve_locked=True``.
    Returns ``(updated_shots, selection_report)``.
    """
    t_fps = TL.parse_rational(target_fps)
    scenes_by_id = {sc["id"]: sc for sc in (bundle.editing_plan.get("scenes") or [])}
    videos_map = (bundle.video_assets.get("videos") or {})
    clips_map = (bundle.video_assets.get("clips") or {})

    clip_analyses: dict[str, dict] = {}
    used_ranges_by_clip: dict[str, list[tuple[int, int]]] = {}
    per_shot_report: list[dict] = []
    updated: list[dict] = []

    for sh in shots:
        s = dict(sh)
        cid = s.get("clip_id")
        if not cid or cid not in bundle.clip_paths or not bundle.clip_paths[cid].exists():
            updated.append(s)
            continue

        probe = bundle.clip_probes.get(cid)
        if not probe or not probe.get("video"):
            updated.append(s)
            continue

        src_fps = TL.parse_rational(probe["video"]["fps_rational"])
        dur_f = int(s["end_frame"]) - int(s["start_frame"])
        speed = float(s.get("speed") or 1.0)
        req_src_f = TL.map_source_frames_for_output(dur_f, t_fps, src_fps, speed=speed)

        cmeta = clips_map.get(cid) or {}
        vrec = videos_map.get(cmeta.get("chosen")) if cmeta.get("chosen") else None
        is_proc = bool((vrec or {}).get("procedural"))

        if cid not in clip_analyses:
            intent = detect_clip_intent(
                bundle.clip_neutral_by_id.get(cid),
                scenes_by_id.get(s.get("scene_id")),
                procedural=is_proc,
            )
            clip_analyses[cid] = analyze_clip_frames(
                bundle.clip_paths[cid],
                qc_meta=(vrec or {}).get("qc"),
                intent=intent,
                procedural=is_proc,
            )

        an = clip_analyses[cid]

        # 1.0.3 + 1.0.6 + 1.0.13: a band take synced to the song (audio_locked, vocal-bound, or MuseTalk Lip-Sync)
        # keeps speed=1.0 and locks its source frame offset directly to the master song timeline!
        cn_meta = bundle.clip_neutral_by_id.get(cid) or {}
        ls_info = ((vrec or {}).get("lipsync") or {}) if vrec else {}
        ls_active = bool(ls_info.get("active"))
        is_vocal_locked = ls_active or bool(s.get("audio_locked")) or bool(cn_meta.get("lipsync_required")) or (
            cn_meta.get("vocal_mode") in ("singing", "spoken", "whispered") and bool(cn_meta.get("audio_binding") or cn_meta.get("audio_sync"))
        )
        a2v_anchor = SV.anchors_from_assets({"clips": {cid: cmeta}, "videos": videos_map}).get(cid)
        if a2v_anchor:
            # 1.0.20: an LTX A2V / Lip-Sync take is a fixed anchor on the song axis — even a locked or manually
            # trimmed shot cannot slide it against the vocal; never clamp silently (validate_plan blocks the export).
            s = SV.lock_anchors([s], {cid: a2v_anchor}, bundle.clip_probes, t_fps)[0]
            sin, sout = int(s["source_in_frame"]), int(s["source_out_frame"])
            if sin < 0 or sout > an["num_frames"]:
                s["lipsync_needs_resync"] = True
                s["a2v_out_of_take"] = [sin, sout, an["num_frames"]]
            else:
                s.pop("lipsync_needs_resync", None)
                s.pop("a2v_out_of_take", None)
            used_ranges_by_clip.setdefault(cid, []).append((max(0, sin), min(an["num_frames"], sout)))
            updated.append(s)
            continue
        if preserve_locked and is_vocal_locked and not (s.get("locked") or s.get("manual_trim")):
            s["speed"] = 1.0
            req_src_f = TL.map_source_frames_for_output(dur_f, t_fps, src_fps, speed=1.0)
            src_fps_f = float(src_fps[0]) / max(1.0, float(src_fps[1])) if isinstance(src_fps, (tuple, list)) else float(src_fps)
            ab_meta = cn_meta.get("audio_binding") or {}
            anchor_s = ls_info.get("audio_start_s") if ls_active and ls_info.get("audio_start_s") is not None else ab_meta.get("start_s")
            if anchor_s is not None and s.get("start") is not None:
                want = int(round((float(s["start"]) - float(anchor_s)) * src_fps_f))
            else:
                want = int(round(float(s.get("source_in") or 0.0) * src_fps_f))
            sin = max(0, min(want, max(0, an["num_frames"] - req_src_f)))
            sout = min(an["num_frames"], sin + req_src_f)
            s["source_in_frame"], s["source_out_frame"] = sin, sout
            s["source_fps"] = TL.fps_to_str(src_fps)
            s["source_in"] = TL.frame_to_float(sin, src_fps, 4)
            s["source_out"] = TL.frame_to_float(sout, src_fps, 4)
            s["audio_locked"] = True
            s["audio_sync_offset_frames"] = sin - want  # 0 = frame-exact lock to song audio
            if sin != want:
                s["lipsync_needs_resync"] = True
            used_ranges_by_clip.setdefault(cid, []).append((sin, sout))
            updated.append(s)
            continue

        # Preserve locked or manually trimmed shots
        if preserve_locked and (s.get("locked") or s.get("manual_trim")):
            sin = int(s.get("source_in_frame", 0))
            sout = min(an["num_frames"], sin + req_src_f)
            s["source_in_frame"] = sin
            s["source_out_frame"] = sout
            s["source_fps"] = TL.fps_to_str(src_fps)
            s["source_in"] = TL.frame_to_float(sin, src_fps, 4)
            s["source_out"] = TL.frame_to_float(sout, src_fps, 4)
            used_ranges_by_clip.setdefault(cid, []).append((sin, sout))
            updated.append(s)
            continue

        tr_in = int((s.get("transition_in") or {}).get("handle_frames") or 0)
        tr_out = int((s.get("transition_out") or {}).get("handle_frames") or 0)

        sel = select_best_window(
            an,
            req_frames=req_src_f,
            used_ranges=used_ranges_by_clip.get(cid, []),
            handle_before=tr_in,
            handle_after=tr_out,
        )
        sin, sout = sel["source_in_frame"], sel["source_out_frame"]
        used_ranges_by_clip.setdefault(cid, []).append((sin, sout))

        s["source_in_frame"] = sin
        s["source_out_frame"] = sout
        s["source_fps"] = TL.fps_to_str(src_fps)
        s["source_in"] = TL.frame_to_float(sin, src_fps, 4)
        s["source_out"] = TL.frame_to_float(sout, src_fps, 4)
        s["segment_selection"] = {
            "window_penalty": sel["window_penalty"],
            "overlap_ratio": sel["overlap_ratio"],
            "active_defects": sel["active_defects"],
            "outside_defects": sel["outside_defects"],
            "defect_outside_used_range": sel["defect_outside_used_range"],
            "suggest_regeneration_optional": sel["suggest_regeneration_optional"],
            "intent": an["intent"],
        }
        updated.append(s)
        per_shot_report.append({
            "shot_id": s["id"],
            "clip_id": cid,
            "source_in_frame": sin,
            "source_out_frame": sout,
            "clip_total_frames": an["num_frames"],
            "window_penalty": sel["window_penalty"],
            "active_defects_count": len(sel["active_defects"]),
            "outside_defects_count": len(sel["outside_defects"]),
            "defect_outside_used_range": sel["defect_outside_used_range"],
            "suggest_regeneration_optional": sel["suggest_regeneration_optional"],
        })

    report = {
        "clips_analyzed": len(clip_analyses),
        "per_clip": {
            cid: {
                "num_frames": a["num_frames"],
                "intent": a["intent"],
                "mean_luminance": a["mean_luminance"],
                "min_luminance": a["min_luminance"],
                "max_delta_e_start": a["max_delta_e_start"],
                "max_delta_e_med": a["max_delta_e_med"],
                "mean_optical_flow": a["mean_optical_flow"],
                "defects": a["defects"],
            }
            for cid, a in clip_analyses.items()
        },
        "per_shot": per_shot_report,
    }
    return updated, report
