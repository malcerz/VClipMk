"""Derive a target-FPS / target-resolution render plan from a P6 ``final_editing_plan.json``.

Every shot becomes one *processed segment*: the exact output frames the shot needs at the target FPS
(plus the transition handle frames), already upscaled to the output geometry. For every output frame we
compute the exact fractional source-frame position, so non-integer FPS ratios (24->30, 24->60, 16->24)
use correct timestep positions instead of a blind 2x multiplier. Source positions are always taken from
the shot's own clip: interpolation never crosses a cut, because neighbouring shots are separate jobs.
"""
from __future__ import annotations

import copy
import hashlib
import json
from fractions import Fraction

from src.editing import timeline as TL
from src.editing import transitions as TR
from src.postprocess import geometry as GEO

STATIC_MODELS = ("procedural",)


def _scale(frames: int, ratio: Fraction) -> int:
    return int(round(Fraction(int(frames)) * ratio))


def is_static_clip(bundle, clip_id: str | None, shot: dict | None = None) -> bool:
    """Procedural boards / intentionally static shots: no AI interpolation (frames are duplicated exactly)."""
    if shot and ((shot.get("segment_selection") or {}).get("intent") or {}).get("intentional_static"):
        return True
    va = bundle.video_assets or {}
    c = (va.get("clips") or {}).get(clip_id) or {}
    v = (va.get("videos") or {}).get(c.get("chosen")) or {}
    if v.get("procedural"):
        return True
    m = str(v.get("model") or v.get("kind") or v.get("workflow") or "").lower()
    return any(k in m for k in STATIC_MODELS)


def derive(plan: dict, bundle, width: int, height: int, fps, fit_mode: str | None = None) -> dict:
    """Return ``{"plan": derived_plan, "segments": [...], "issues": [...]}``.

    Segment fields: ``seg_id, shot_id, clip_id, src_path, src_w, src_h, src_fps, positions`` (one float source
    position per output frame, already clamped to the clip), ``static``, ``geometry`` and ``clamped_frames``.
    """
    p_fps = TL.parse_rational((plan.get("video") or {}).get("fps_rational") or 24)
    t_fps = TL.parse_rational(fps)
    ratio = t_fps / p_fps
    fit = fit_mode or (plan.get("video") or {}).get("fit_mode") or "crop"
    resolved, tr_issues = TR.validate_and_resolve_transitions(plan["shots"], bundle.clip_probes, p_fps, auto_clamp=True)

    # 1. quantise shot boundaries on the target grid (cuts move by <= half a target frame)
    starts = [_scale(s["start_frame"], ratio) for s in resolved]
    ends = starts[1:] + [_scale(resolved[-1]["end_frame"], ratio)]
    # 2. transitions: scale duration, then split handles (sum preserved exactly)
    h_before = [0] * len(resolved)
    h_after = [0] * len(resolved)
    tins = []
    for i, s in enumerate(resolved):
        tin = dict(s.get("transition_in") or {"type": "cut", "duration_frames": 0})
        if TR.is_xfade(tin.get("type")) and int(tin.get("duration_frames") or 0) > 0 and i > 0:
            T = max(2, _scale(tin["duration_frames"], ratio))
            ha = _scale(tin.get("handle_a_frames", 0), ratio)
            ha = max(0, min(ha, T))
            hb = T - ha
            h_after[i - 1] += ha
            h_before[i] += hb
            tin = {"type": tin["type"], "duration_frames": T}
        elif tin.get("type") == "fade_in" and int(tin.get("duration_frames") or 0) > 0:
            tin = {"type": "fade_in", "duration_frames": max(1, _scale(tin["duration_frames"], ratio))}
        else:
            tin = {"type": tin.get("type") if not TR.is_xfade(tin.get("type")) else "cut", "duration_frames": 0}
            if tin["type"] not in ("cut", "fade_in"):
                tin = {"type": "cut", "duration_frames": 0}
        tins.append(tin)

    segments, shots_out, issues = [], [], list(tr_issues)
    for i, s in enumerate(resolved):
        cid = s.get("clip_id")
        probe = bundle.clip_probes.get(cid) or {}
        v = probe.get("video") or {}
        if not v:
            raise FileNotFoundError(f"Brak lub uszkodzony klip {cid} dla ujęcia {s['id']}")
        src_fps = TL.parse_rational(v.get("fps_rational") or s.get("source_fps") or p_fps)
        src_total = int(v.get("num_frames") or 0)
        speed = Fraction(str(max(0.1, min(4.0, float(s.get("speed") or 1.0))))).limit_denominator(10000)
        dur = ends[i] - starts[i]
        n_out = h_before[i] + dur + h_after[i]
        src_in = Fraction(int(s.get("source_in_frame", 0)))
        step = src_fps * speed / t_fps  # source frames per output frame
        positions, clamped = [], 0
        for j in range(n_out):
            p = src_in + (j - h_before[i]) * step
            if p < 0:
                p, clamped = Fraction(0), clamped + 1
            elif p > src_total - 1:
                p, clamped = Fraction(src_total - 1), clamped + 1
            positions.append(float(p))
        if clamped:
            issues.append({"kind": "source_clamped", "shot_id": s["id"], "frames": clamped,
                           "message_pl": f"{s['id']}: {clamped} kl. poza zakresem klipu {cid} — powtórzono skrajną klatkę."})
        geo = GEO.compute(int(v["width"]), int(v["height"]), width, height, fit)
        static = is_static_clip(bundle, cid, s)
        seg_id = f"{cid}@{s['id']}"
        segments.append({
            "seg_id": seg_id, "shot_id": s["id"], "clip_id": cid,
            "src_path": str(bundle.clip_paths.get(cid)), "src_w": int(v["width"]), "src_h": int(v["height"]),
            "src_fps": TL.fps_to_str(src_fps), "src_frames": src_total, "positions": positions,
            "static": static, "geometry": geo.as_dict(), "clamped_frames": clamped,
            "needs_interpolation": (not static) and any(abs(x - round(x)) > 1e-6 for x in positions),
        })
        ns = copy.deepcopy(s)
        ns.update({
            "clip_id": seg_id, "orig_clip_id": cid,
            "start_frame": starts[i], "end_frame": ends[i], "duration_frames": dur,
            "source_in_frame": h_before[i], "source_out_frame": h_before[i] + dur,
            "source_fps": TL.fps_to_str(t_fps), "speed": 1.0,
            "transition_in": tins[i], "transition_out": {"type": "cut", "duration_frames": 0},
            "start": TL.frame_to_float(starts[i], t_fps, 4), "end": TL.frame_to_float(ends[i], t_fps, 4),
            "duration": TL.frame_to_float(dur, t_fps, 4),
        })
        tout = s.get("transition_out") or {}
        if tout.get("type") == "fade_out" and int(tout.get("duration_frames") or 0) > 0:
            ns["transition_out"] = {"type": "fade_out", "duration_frames": max(1, _scale(tout["duration_frames"], ratio))}
        for k in ("render_handle_before", "render_handle_after", "render_source_in", "render_source_out"):
            ns.pop(k, None)
        shots_out.append(ns)

    dp = copy.deepcopy(plan)
    dp["shots"] = shots_out
    dp["video"] = {**(plan.get("video") or {}), "width": int(width), "height": int(height),
                   "fps_rational": TL.fps_to_str(t_fps), "fps": float(t_fps),
                   "timebase": f"{t_fps.denominator}/{t_fps.numerator}", "fit_mode": "crop"}
    ed = dict(dp.get("editing") or {})
    if ed.get("range_frames"):
        ed["range_frames"] = [_scale(ed["range_frames"][0], ratio), _scale(ed["range_frames"][1], ratio)]
    dp["editing"] = ed
    dp["postprocess_source_fps"] = TL.fps_to_str(p_fps)
    return {"plan": dp, "segments": segments, "issues": issues}


def segment_cache_key(seg: dict, src_sha: str, settings: dict, versions: dict) -> str:
    """Cache identity: source clip hash + frame positions + model/version + geometry + FPS + parameters.
    Subtitles, colour grading and transitions are NOT part of the key (they are applied after the cache)."""
    payload = {
        "src_sha": src_sha, "positions": [round(x, 5) for x in seg["positions"]], "static": seg["static"],
        "geometry": seg["geometry"], "scaling": seg.get("scaling"), "settings": settings, "versions": versions, "format": 3,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]
