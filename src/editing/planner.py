"""Automatic rhythmic editing planner & final_editing_plan.json builder (P6 §2, §4).

Builds strictly on top of the existing deterministic P3 ``editing_plan.json`` —
NEVER replaces it with a new LLM scenario and NEVER triggers image/video
regeneration.

Supported editing modes (§4):
  * ``script``   — „Zgodnie ze scenariuszem” (default: exact P3 shot timing)
  * ``calm``     — „Spokojny” (longer, contemplative shots; respects clip max length)
  * ``standard`` — „Standardowy” (balanced musical phrasing)
  * ``dynamic``  — „Dynamiczny” (tighter cuts on downbeats/strong accents, never every beat)
  * ``custom``   — „Własny” (user min/max/target shot lengths + intensity slider)

Intensity slider (``0.0`` .. ``1.0``, default ``0.5``):
  Scales target shot duration continuously: 0.0 -> 1.5x slower, 0.5 -> 1.0x, 1.0 -> 0.6x faster,
  while respecting song calm profile (never speeds up a calm narrative purely because of BPM)
  and preserving ALL manually edited and locked shots.
"""
import copy
import math
from datetime import datetime, timezone
from fractions import Fraction

from src.director import pacing as P3_PACING
from src.director import planner as P3_PLANNER
from src.editing import sync_verify as SV
from src.editing import timeline as TL

EDIT_MODES = {
    "script": "Zgodnie ze scenariuszem",
    "calm": "Spokojny",
    "standard": "Standardowy",
    "dynamic": "Dynamiczny",
    "custom": "Własny",
}

MODE_BASE_LIMITS = {
    "calm": (3.2, 8.0),
    "standard": (2.2, 5.0),
    "dynamic": (1.2, 3.2),
}


def intensity_scale(intensity: float) -> float:
    """Map slider [0.0 .. 1.0] to shot-length multiplier [1.50 .. 0.60] (0.5 -> 1.0)."""
    x = max(0.0, min(1.0, float(intensity)))
    if x <= 0.5:
        return 1.5 - x * 1.0  # 0.0 -> 1.5, 0.5 -> 1.0
    return 1.0 - (x - 0.5) * 0.8  # 0.5 -> 1.0, 1.0 -> 0.6


def _build_p1_p2_ctx(bundle) -> dict:
    """Assemble the exact context dict expected by P3 planner/pacing from analysis + lyrics."""
    an = bundle.analysis or {}
    audio = an.get("audio") or {}
    dur = (
        float((bundle.audio_probe or {}).get("audio", {}).get("duration") or 0)
        or float(audio.get("duration_seconds") or 0)
    )
    def _as_str(v):
        if isinstance(v, str):
            return v
        if isinstance(v, dict):
            return str(v.get("en") or v.get("text") or v.get("value") or "")
        return str(v or "")

    segs = []
    for s in ((an.get("segments_detailed") or {}).get("items") or []):
        mf = (s.get("music_flamingo") or {}).get("answers_en") or {}
        segs.append({
            "id": s.get("id"),
            "start": float(s.get("start") or 0),
            "end": float(s.get("end") or 0),
            "type": s.get("type"),
            "energy": s.get("energy_mean_relative"),
            "silent": bool(s.get("silent")),
            "mood_en": _as_str(mf.get("mood")),
        })

    def _items(v):
        if isinstance(v, list):
            return list(v)
        if isinstance(v, dict):
            return list(v.get("items") or [])
        return []

    # Strong accents
    accents = _items(an.get("strong_accents"))
    if not accents:
        accents = [
            c for c in _items(an.get("cut_candidates"))
            if isinstance(c, dict) and c.get("kind") == "strong_accent"
        ]

    # Rhythm unreliable regions from P1 + P2
    unreliable = list(((bundle.lyrics_alignment or {}).get("rhythm_unreliable_regions")) or [])
    rv = an.get("rhythm_verification") or {}
    for m in rv.get("possible_missed_detections") or []:
        t0 = m.get("after_beat_at")
        gap = m.get("gap_seconds")
        if t0 is not None and gap:
            unreliable.append({"start": float(t0), "end": float(t0) + float(gap)})

    # Lyrics lines with tiers (respecting global_offset_seconds ONCE)
    lines = []
    la = bundle.lyrics_alignment or {}
    g_off = float(la.get("global_offset_seconds") or 0.0)
    for ln in la.get("lines") or []:
        st = ln.get("start")
        en = ln.get("end")
        status = ln.get("status")
        tier = "anchor" if status in ("aligned", "manual") else ("approximate" if status == "uncertain" else "meaning_only")
        lines.append({
            "id": ln.get("id"),
            "text": ln.get("text") or ln.get("original_text") or "",
            "start": (float(st) + g_off) if st is not None else None,
            "end": (float(en) + g_off) if en is not None else None,
            "tier": tier,
            "status": status,
        })

    mf_track = (an.get("music_flamingo") or {}).get("answers_en") or {}
    tempo = an.get("tempo") or {}
    bpm_raw = (an.get("analysis_facts") or {}).get("bpm_median_interval")
    if bpm_raw is None:
        for k in ("bpm", "median_bpm", "value"):
            cand = tempo.get(k) if isinstance(tempo, dict) else None
            if isinstance(cand, (int, float)):
                bpm_raw = float(cand)
                break
            if isinstance(cand, dict) and isinstance(cand.get("value"), (int, float)):
                bpm_raw = float(cand["value"])
                break
    return {
        "duration": dur,
        "facts": {
            "bpm": float(bpm_raw) if isinstance(bpm_raw, (int, float)) else None,
            "mood_en": _as_str(mf_track.get("mood") or an.get("mood")),
            "genre_en": _as_str(mf_track.get("genre") or an.get("genre")),
        },
        "segments": segs,
        "beats": _items(an.get("beats")),
        "downbeats": _items(an.get("downbeats")),
        "strong_accents": accents,
        "cut_candidates": _items(an.get("cut_candidates")),
        "energy_curve": an.get("energy_curve") or {},
        "rhythm_unreliable_regions": unreliable,
        "lines": lines,
    }


def _clip_max_output_frames(bundle, clip_id: str, target_fps: Fraction, speed: float = 1.0) -> int:
    """Maximum output frames that an existing clip can provide without repeating/freezing."""
    probe = bundle.clip_probes.get(clip_id)
    if probe and probe.get("video"):
        v = probe["video"]
        src_frames = int(v["num_frames"])
        src_fps = TL.parse_rational(v["fps_rational"])
        spd = Fraction(str(max(0.1, float(speed)))).limit_denominator(10000)
        return max(1, math.floor(Fraction(src_frames, 1) * (target_fps / src_fps) / spd))
    # Fallback to P3 planned clip duration if probe missing
    for c in bundle.editing_plan.get("clips") or []:
        if c.get("id") == clip_id:
            return int(c.get("duration_frames") or round(float(c.get("duration_seconds") or 5.0) * float(target_fps)))
    return round(5.0 * float(target_fps))


def _scene_clip_pool(bundle, scene_id: str, scenes_by_id: dict) -> list[str]:
    """Existing generated clips belonging to a scene (resolving reuse chains)."""
    ep_clips = bundle.editing_plan.get("clips") or []
    by_scene: dict[str, list[str]] = {}
    for c in ep_clips:
        by_scene.setdefault(c["scene_id"], []).append(c["id"])

    # Resolve reuse chain
    sid = scene_id
    seen = set()
    while sid and sid not in by_scene and sid not in seen:
        seen.add(sid)
        sc = scenes_by_id.get(sid) or {}
        sid = sc.get("reuse_clips_from_scene")
    pool = list(by_scene.get(sid) or [])
    if not pool:
        # Fallback: clips originally used by shots in this scene
        pool = list(dict.fromkeys(
            s["clip_id"] for s in (bundle.editing_plan.get("shots") or [])
            if s.get("scene_id") == scene_id and s.get("clip_id")
        ))
    if not pool:
        pool = [c["id"] for c in ep_clips]
    return pool


def _band_kinds(bundle) -> dict | None:
    """1.0.3: {clip_id: shot_kind} when the P3 plan has band performance clips (None = story only, unchanged)."""
    kinds = {c["id"]: c.get("shot_kind") or "narrative" for c in bundle.editing_plan.get("clips") or [] if c.get("id")}
    return kinds if any(k != "narrative" for k in kinds.values()) else None


def _kind_overlap(base_shots, kinds, f0, f1) -> dict:
    """Frames of [f0, f1) covered by each kind in the base (P3) plan."""
    out: dict[str, int] = {}
    for b in base_shots:
        lo, hi = max(int(f0), int(b["start_frame"])), min(int(f1), int(b["end_frame"]))
        if hi > lo:
            k = b.get("shot_kind") or kinds.get(b.get("clip_id")) or "narrative"
            out[k] = out.get(k, 0) + hi - lo
    return out


def _is_planned_vocal_clip(bundle, cid: str) -> bool:
    """Clip planned in P3 as a singing / Lip-Sync take bound to its song position."""
    for c in bundle.editing_plan.get("clips") or []:
        if c.get("id") == cid:
            return bool(c.get("lipsync_required")) or (
                c.get("vocal_mode") in ("singing", "spoken", "whispered") and bool(c.get("audio_binding")))
    return False


def lipsync_coverage(bundle, base_shots: list[dict], shots: list[dict], fps) -> dict:
    """Planned (P3) vs actually placed seconds of singing / Lip-Sync shots, per clip."""
    fps_f = float(TL.parse_rational(fps))
    planned: dict[str, int] = {}
    used: dict[str, int] = {}
    for b in base_shots:
        if b.get("clip_id") and _is_planned_vocal_clip(bundle, b["clip_id"]):
            planned[b["clip_id"]] = planned.get(b["clip_id"], 0) + int(b["end_frame"]) - int(b["start_frame"])
    for s in shots:
        if s.get("clip_id") in planned:
            used[s["clip_id"]] = used.get(s["clip_id"], 0) + int(s["end_frame"]) - int(s["start_frame"])
    missing = sorted(c for c in planned if not used.get(c))
    return {
        "planned_seconds": round(sum(planned.values()) / fps_f, 3),
        "used_seconds": round(sum(used.values()) / fps_f, 3),
        "planned_clips": len(planned),
        "used_clips": sum(1 for c in planned if used.get(c)),
        "missing_clips": missing,
        "per_clip": {c: {"planned_s": round(planned[c] / fps_f, 3), "used_s": round(used.get(c, 0) / fps_f, 3)}
                     for c in sorted(planned)},
    }


def _kind_at(base_shots, f0, f1):
    """Base (P3) shot that covers the middle of [f0, f1) — its kind decides the new shot's kind."""
    mid = (int(f0) + int(f1)) // 2
    for b in base_shots:
        if int(b["start_frame"]) <= mid < int(b["end_frame"]):
            return b
    return None


def _rebase_p3_shots_to_fps(p3_shots: list[dict], src_fps: Fraction, dst_fps: Fraction, total_frames: int,
                            start_frame: int = 0) -> list[dict]:
    """Convert P3 editing_plan shots to exact integer frames at ``dst_fps`` with zero gaps.

    The timeline is absolute song time: an excerpt (e.g. 20-30 s) keeps frames ``start_frame``..``total_frames``
    so the original audio, lyrics, beats and subtitles need no offset."""
    out = []
    if not p3_shots:
        return out
    for idx, sh in enumerate(p3_shots):
        s = copy.deepcopy(sh)
        if src_fps == dst_fps:
            sf = int(s["start_frame"])
            ef = int(s["end_frame"])
        else:
            sf = round(Fraction(int(s["start_frame"]), 1) * dst_fps / src_fps)
            ef = round(Fraction(int(s["end_frame"]), 1) * dst_fps / src_fps)
        if idx == 0:
            sf = start_frame
        if idx == len(p3_shots) - 1:
            ef = total_frames
        s["start_frame"] = sf
        s["end_frame"] = max(sf + 1, ef)
        out.append(s)
    # Enforce exact continuity
    for a, b in zip(out, out[1:]):
        b["start_frame"] = a["end_frame"]
    out[-1]["end_frame"] = total_frames
    for s in out:
        sf, ef = s["start_frame"], s["end_frame"]
        s["duration_frames"] = ef - sf
        s["start"] = TL.frame_to_float(sf, dst_fps, 4)
        s["end"] = TL.frame_to_float(ef, dst_fps, 4)
        s["duration"] = TL.frame_to_float(ef - sf, dst_fps, 4)
        s["timecode_in"] = TL.format_timecode(sf, dst_fps)
        s["timecode_out"] = TL.format_timecode(ef, dst_fps)
    return out


def build_editing_plan(
    bundle,
    mode: str = "script",
    intensity: float = 0.5,
    target_fps=24,
    custom_min_s: float | None = None,
    custom_max_s: float | None = None,
    custom_target_s: float | None = None,
    existing_shots: list[dict] | None = None,
) -> dict:
    """Compute a complete, frame-exact editing plan using ONLY existing clips.

    * ``mode == 'script'`` preserves the deterministic P3 editing_plan shot boundaries
      (extending the final shot by <= 1 frame only if needed to match exact audio duration).
    * Other modes (``calm``, ``standard``, ``dynamic``, ``custom``) recompute cuts per
      unlocked scene interval using P1/P2 musical candidates and DP, preserving any
      ``locked`` or manually pinned shots, and mapping every shot to existing scene clips.
    * Detects & reports conflicts if existing clips are too short for the requested mode
      (e.g., calm mode wanting 7 s shots when existing clips are 5 s) with actionable
      suggestions — NEVER triggering regeneration automatically.
    """
    if mode not in EDIT_MODES:
        raise ValueError(f"Nieznany tryb montażu: {mode}")

    fps = TL.parse_rational(target_fps)
    p3_fps = TL.parse_rational(bundle.editing_plan.get("fps") or 24)
    ctx = _build_p1_p2_ctx(bundle)
    audio_dur = ctx["duration"]
    p3_range = bundle.editing_plan.get("range_frames") or [0, TL.audio_duration_to_total_frames(audio_dur, p3_fps)]
    p3_dur = float(Fraction(int(p3_range[1]) - int(p3_range[0]), 1) / p3_fps)

    # Master clock is audio duration (if P3 was full song); if P3 was a 30s excerpt, keep excerpt unless full audio
    is_excerpt = (audio_dur - p3_dur) > 2.0
    # Timeline = absolute song time. A P3 excerpt (e.g. 20-30 s) keeps its absolute frames
    # [start_frame, total_frames); a full song runs [0, audio frames).
    if is_excerpt:
        start_frame = round(Fraction(int(p3_range[0]), 1) * fps / p3_fps)
        total_frames = round(Fraction(int(p3_range[1]), 1) * fps / p3_fps)
    else:
        start_frame = 0
        total_frames = TL.audio_duration_to_total_frames(audio_dur, fps)
    t_start = float(TL.frame_to_time(start_frame, fps))
    t_end = float(TL.frame_to_time(total_frames, fps))

    song_prof = P3_PACING.song_profile(ctx)
    scale = intensity_scale(intensity)
    conflicts: list[dict] = []
    notes: list[str] = []

    # Merge storyboard metadata (locked flags, descriptions, shot_type, camera_movement)
    sb_by_id = {sh.get("shot_id") or sh.get("id"): sh for sh in (bundle.storyboard.get("shots") or [])}
    scenes = copy.deepcopy(bundle.editing_plan.get("scenes") or [])
    scenes_by_id = {sc["id"]: sc for sc in scenes}

    # Rebase scene frame bounds to target_fps & total_frames
    if scenes:
        for i, sc in enumerate(scenes):
            sc["start_frame"] = start_frame if i == 0 else round(Fraction(int(sc["start_frame"]), 1) * fps / p3_fps)
            sc["end_frame"] = total_frames if i == len(scenes) - 1 else round(Fraction(int(sc["end_frame"]), 1) * fps / p3_fps)
        for a, b in zip(scenes, scenes[1:]):
            b["start_frame"] = a["end_frame"]

    # Baseline shots (either current edited state or P3 editing_plan)
    p3_shots = _rebase_p3_shots_to_fps(
        bundle.editing_plan.get("shots") or [], p3_fps, fps, total_frames, start_frame
    )
    base_shots = copy.deepcopy(existing_shots) if existing_shots else copy.deepcopy(p3_shots)
    for s in base_shots:
        sb = sb_by_id.get(s.get("id")) or {}
        s.setdefault("locked", bool(sb.get("locked")))
        s.setdefault("manual", bool(sb.get("manual")))
        s.setdefault("shot_type", sb.get("shot_type"))
        s.setdefault("camera_movement", sb.get("camera_movement"))
        s.setdefault("description_pl", sb.get("description_pl"))
        s.setdefault("speed", 1.0)
        s.setdefault("transition_in", {"type": "cut", "duration_frames": 0})
        s.setdefault("transition_out", {"type": "cut", "duration_frames": 0})
        s.setdefault("color", {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0, "gamma": 1.0})

    if mode == "script" and abs(float(intensity) - 0.5) < 1e-4:
        shots = base_shots
        notes.append("Tryb „Zgodnie ze scenariuszem”: zachowano deterministyczny plan ujęć z P3.")
    else:
        # Build P1+P2 musical candidates across [t_start, t_end]
        cands, dropped_unrel = P3_PLANNER.build_candidates(ctx, t_start, t_end, float(fps))
        if dropped_unrel:
            notes.append(f"Pominięto {dropped_unrel} beatów w regionach niepewnego rytmu.")

        # Preserve locked shots as fixed intervals; replan only unlocked spans inside each scene
        locked_shots = [s for s in base_shots if s.get("locked")]
        if locked_shots:
            notes.append(f"Zachowano {len(locked_shots)} zablokowanych ujęć bez zmian.")
        # 1.0.14: planned vocal / Lip-Sync shots are fixed anchors of the timeline. Re-cutting for another
        # intensity used to keep a synced take only when a new cut happened to fall inside it — otherwise the
        # vocal shot silently became an instrumental cutaway (CLIP_003/005/018 disappeared from the export).
        vocal_anchors = []
        # anchors come from the P3 plan itself (an older edited state may already have lost them)
        for b in p3_shots:
            if b.get("locked") or not b.get("audio_locked") or not b.get("clip_id"):
                continue
            if any(int(ls["start_frame"]) < int(b["end_frame"]) and int(b["start_frame"]) < int(ls["end_frame"])
                   for ls in locked_shots):
                continue  # a user-locked shot wins over the planned vocal take
            if _is_planned_vocal_clip(bundle, b["clip_id"]):
                a = copy.deepcopy(b)
                a["vocal_anchor"] = True
                vocal_anchors.append(a)
        if vocal_anchors:
            notes.append(f"Zachowano {len(vocal_anchors)} zaplanowanych ujęć wokalnych / Lip-Sync w ich miejscu audio "
                         "(nie są zastępowane przebitkami przy zmianie intensywności).")
        fixed_shots = locked_shots + vocal_anchors

        # Determine requested shot duration limits for this mode & intensity
        new_shots: list[dict] = []
        kinds = _band_kinds(bundle)  # 1.0.3: story / concert / studio pools (None = no band shots)
        from src.lyrics import vocal_timeline as VT
        vtl = getattr(bundle, "vocal_timeline", None)
        clips_meta: dict[str, dict] = {}
        for c in (bundle.editing_plan.get("clips") or []):
            if c.get("id"):
                clips_meta[c["id"]] = dict(c)
        for cid, n in (bundle.clip_neutral_by_id or {}).items():
            clips_meta[cid] = {**clips_meta.get(cid, {}), **n}

        def _is_vocal_clip(cid: str) -> bool:
            cm = clips_meta.get(cid) or {}
            return VT._infer_clip_vocal_mode(cm) in ("singing", "spoken", "whispered")

        kind_use: dict[str, int] = {}
        kind_debt: dict[str, float] = {}  # error diffusion: re-planned cuts keep the P3 screen-time share per kind
        if kinds:
            notes.append("Ujęcia zespołu: rodzaj ujęcia (fabuła / koncert / studio) zachowany z planu P3; "
                         "ujęcia wokalne i zsynchronizowane z utworem pozostają wyłącznie w swoim miejscu audio.")
        for sc in scenes:
            sid = sc["id"]
            s0, s1 = int(sc["start_frame"]), int(sc["end_frame"])
            if s1 <= s0:
                continue
            pool = _scene_clip_pool(bundle, sid, scenes_by_id)
            pool_max_f = max((_clip_max_output_frames(bundle, cid, fps) for cid in pool), default=round(5.0 * float(fps)))
            pool_max_s = float(TL.frame_to_time(pool_max_f, fps))

            # Desired lo/hi before clip-length clamp
            if mode == "custom":
                req_lo = float(custom_min_s or 1.5) * scale
                req_hi = float(custom_max_s or 5.0) * scale
                req_target = float(custom_target_s) * scale if custom_target_s else None
            elif mode == "script":
                sc_pace = sc.get("pace") if sc.get("pace") in MODE_BASE_LIMITS else "standard"
                base_lo, base_hi = MODE_BASE_LIMITS[sc_pace]
                req_lo, req_hi = base_lo * scale, base_hi * scale
                req_target = None
            else:
                base_lo, base_hi = MODE_BASE_LIMITS[mode]
                req_lo, req_hi = base_lo * scale, base_hi * scale
                req_target = None

            # Never automatically speed up a calm narrative purely because of high BPM (§4)
            if song_prof.get("calm") and mode == "standard" and float(intensity) <= 0.6:
                req_lo = max(req_lo, 2.5)
                req_hi = max(req_hi, 4.5)
                notes.append("Utwór o spokojnym charakterze: zachowano spokojniejszy rytm cięć mimo BPM.")

            # Never cut on every beat: enforce safe floor >= 0.85 s (even in dynamic/high intensity)
            req_lo = max(0.85, req_lo)
            req_hi = max(req_lo + 0.4, req_hi)

            # Check if requested calm/custom shot length exceeds existing clip length!
            if req_hi > pool_max_s + 0.15:
                conflicts.append({
                    "kind": "clip_shorter_than_mode_max",
                    "scene_id": sid,
                    "requested_max_seconds": round(req_hi, 2),
                    "available_clip_seconds": round(pool_max_s, 2),
                    "clips": pool,
                    "message_pl": (
                        f"Scena {sid}: tryb „{EDIT_MODES[mode]}” (intensywność {intensity:.2f}) "
                        f"oczekuje ujęć do {req_hi:.1f} s, ale istniejące klipy ({', '.join(pool)}) "
                        f"mają maksymalnie {pool_max_s:.2f} s."
                    ),
                    "suggestions_pl": [
                        f"ograniczono długość ujęć w scenie {sid} do dostępnych {pool_max_s:.2f} s bez regeneracji klipów",
                        "albo dodaj płynne przejście crossfade między sąsiednimi klipami sceny",
                        "albo delikatnie zwolnij odtwarzanie wybranego ujęcia (np. 0,85x)",
                        "albo wygeneruj dłuższy klip (6–8 s) w zakładce Wideo (P5)",
                    ],
                })
            # Check if dynamic mode requests more rapid cuts than distinct clips can avoid heavy reuse
            sc_dur_s = float(TL.frame_to_time(s1 - s0, fps))
            hi = min(req_hi, pool_max_s)
            lo = min(req_lo, hi)
            bias = P3_PLANNER.DENSITY_BIAS.get(sc.get("cut_density") or "medium", 0.5)
            if mode == "calm":
                bias = 0.80
            elif mode == "dynamic":
                bias = 0.25
            target = min(max(req_target if req_target else lo + (hi - lo) * bias, lo), hi)

            # Partition [s0, s1) around locked shots inside this scene
            sc_locked = []
            for ls in fixed_shots:
                if int(ls["start_frame"]) >= s0 and int(ls["end_frame"]) <= s1:
                    sc_locked.append(ls)
                elif ls.get("vocal_anchor") and int(ls["start_frame"]) < s1 and s0 < int(ls["end_frame"]):
                    # 1.0.20: a Lip-Sync anchor crossing a scene boundary is kept on both sides of it (the part in
                    # this scene); it used to be dropped and its song range re-cut with cutaways.
                    part = copy.deepcopy(ls)
                    part["start_frame"] = max(int(ls["start_frame"]), s0)
                    part["end_frame"] = min(int(ls["end_frame"]), s1)
                    part["scene_id"] = sid
                    if part["end_frame"] > part["start_frame"]:
                        sc_locked.append(part)
            sc_locked.sort(key=lambda x: int(x["start_frame"]))
            gaps = []
            cur = s0
            for ls in sc_locked:
                if int(ls["start_frame"]) > cur:
                    gaps.append(("free", cur, int(ls["start_frame"]), None))
                gaps.append(("locked", int(ls["start_frame"]), int(ls["end_frame"]), ls))
                cur = int(ls["end_frame"])
            if cur < s1:
                gaps.append(("free", cur, s1, None))

            # Segment each free gap via deterministic DP on P1/P2 cut candidates
            scene_raw_shots = []
            for kind, g0, g1, locked_obj in gaps:
                if kind == "locked":
                    scene_raw_shots.append(copy.deepcopy(locked_obj))
                    continue
                if g1 - g0 <= hi * float(fps) + 1e-6 and (g1 - g0) < lo * float(fps) * 1.8:
                    path = [
                        {"frame": g0, "strength": 0.0, "kinds": {"scene_boundary"}},
                        {"frame": g1, "strength": 0.0, "kinds": {"scene_boundary"}},
                    ]
                else:
                    path = P3_PLANNER._dp_scene(cands, g0, g1, lo, hi, target, float(fps), sub_penalty=1.5)
                    if path is None:
                        path = P3_PLANNER._even_split(g0, g1, hi, float(fps))
                for a, b in zip(path, path[1:]):
                    scene_raw_shots.append({
                        "scene_id": sid,
                        "start_frame": int(a["frame"]),
                        "end_frame": int(b["frame"]),
                        "cut_kinds": sorted(a["kinds"]),
                        "cut_strength": round(float(a.get("strength") or 0.0), 3),
                        "pace": mode if mode in MODE_BASE_LIMITS else (sc.get("pace") or "standard"),
                        "locked": False,
                        "manual": False,
                        "speed": 1.0,
                        "transition_in": {"type": "cut", "duration_frames": 0},
                        "transition_out": {"type": "cut", "duration_frames": 0},
                        "color": {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0, "gamma": 1.0},
                    })

            # Assign existing clips from scene pool cleanly (alternating, avoiding immediate repeats)
            use_counts = {cid: 0 for cid in pool}
            prev_cid = None
            reused_in_scene = 0
            for sh in scene_raw_shots:
                if (sh.get("locked") or sh.get("vocal_anchor")) and sh.get("clip_id"):
                    prev_cid = sh["clip_id"]
                    if prev_cid in use_counts:
                        use_counts[prev_cid] += 1
                    continue
                dur_f = int(sh["end_frame"]) - int(sh["start_frame"])
                spool = pool
                if kinds:
                    b = _kind_at(base_shots, sh["start_frame"], sh["end_frame"]) or {}
                    ov = _kind_overlap(base_shots, kinds, sh["start_frame"], sh["end_frame"])
                    for k_, v_ in ov.items():
                        kind_debt[k_] = kind_debt.get(k_, 0.0) + v_
                    kind = max(set(ov) | set(kind_debt), key=lambda k_: (kind_debt.get(k_, 0.0), ov.get(k_, 0)))
                    kind_debt[kind] = kind_debt.get(kind, 0.0) - dur_f
                    sh["shot_kind"] = kind
                    if (b.get("shot_kind") or kinds.get(b.get("clip_id")) or "narrative") != kind:
                        b = {}  # the synced take is not shown here
                    # an audio-synced / vocal-bound take stays strictly at its own song position and only when vocal_timeline agrees
                    if b.get("audio_locked") and b.get("clip_id") and int(b["start_frame"]) <= int(sh["start_frame"]) and int(sh["end_frame"]) <= int(b["end_frame"]):
                        sh_t0 = float(TL.frame_to_time(int(sh["start_frame"]), fps))
                        sh_t1 = float(TL.frame_to_time(int(sh["end_frame"]), fps))
                        vocal_ok = True
                        if vtl and _is_vocal_clip(b["clip_id"]):
                            vq = VT.query_interval(vtl, sh_t0, sh_t1)
                            vocal_ok = bool(vq.get("allow_singing_lips"))
                        off = float(TL.frame_to_time(int(sh["start_frame"]) - int(b["start_frame"]), fps))
                        src_in = float(b.get("source_in") or 0.0) + off
                        clip_f = _clip_max_output_frames(bundle, b["clip_id"], fps)
                        if vocal_ok and round(src_in * float(fps)) + dur_f <= clip_f:
                            sh.update(clip_id=b["clip_id"], audio_locked=True, source_in=round(src_in, 4),
                                      reuses_material=False)
                            probe = bundle.clip_probes.get(b["clip_id"]) or {}
                            src_fps = TL.parse_rational((probe.get("video") or {}).get("fps_rational") or fps)
                            sin = round(src_in * float(src_fps))
                            sout = sin + TL.map_source_frames_for_output(dur_f, fps, src_fps, speed=1.0)
                            sh.update(source_in_frame=sin, source_out_frame=sout, source_fps=TL.fps_to_str(src_fps),
                                      source_out=TL.frame_to_float(sout, src_fps, 4))
                            kind_use[b["clip_id"]] = kind_use.get(b["clip_id"], 0) + 1
                            prev_cid = b["clip_id"]
                            continue
                    if kind == "narrative":
                        spool = [c for c in pool if kinds.get(c, "narrative") == "narrative"] or [c for c, k in kinds.items() if k == "narrative"] or pool
                    else:
                        same = [c for c, k in kinds.items() if k == kind]
                        # 1.0.6: NEVER reuse vocal-bound (singing/spoken/whispered) clips at arbitrary positions
                        same_nv = [c for c in same if not _is_vocal_clip(c)]
                        any_nv = [c for c, k in kinds.items() if k != "narrative" and not _is_vocal_clip(c)]
                        spool = same_nv or any_nv or [c for c, k in kinds.items() if k == "narrative"] or pool
                eligible = [cid for cid in spool if _clip_max_output_frames(bundle, cid, fps) >= dur_f]
                if not eligible:
                    eligible = sorted(spool, key=lambda c: _clip_max_output_frames(bundle, c, fps), reverse=True)
                non_prev = [c for c in eligible if c != prev_cid] or eligible
                chosen = min(non_prev, key=lambda c: (use_counts.get(c, 0) + kind_use.get(c, 0),
                                                      spool.index(c) if c in spool else 0))
                use_counts[chosen] = use_counts.get(chosen, 0) + 1
                if kinds:
                    kind_use[chosen] = kind_use.get(chosen, 0) + 1
                sh["clip_id"] = chosen
                sh["reuses_material"] = use_counts[chosen] > 1 or bool(sc.get("reuse_clips_from_scene"))
                if sh["reuses_material"]:
                    reused_in_scene += 1
                cn = bundle.clip_neutral_by_id.get(chosen) or {}
                sh.setdefault("shot_type", cn.get("shot_type"))
                sh.setdefault("camera_movement", cn.get("camera_movement"))
                sh.setdefault("description_pl", cn.get("description_pl"))
                prev_cid = chosen

            # Report conflict if dynamic mode causes high clip reuse (> 50% of shots in a scene reuse same clips)
            if mode == "dynamic" and len(scene_raw_shots) > len(pool) * 2:
                conflicts.append({
                    "kind": "insufficient_unique_clips_for_dynamic",
                    "scene_id": sid,
                    "shots_count": len(scene_raw_shots),
                    "unique_clips": len(pool),
                    "message_pl": (
                        f"Scena {sid}: tryb Dynamiczny tworzy {len(scene_raw_shots)} ujęć przy {len(pool)} "
                        f"unikalnych klipach ({', '.join(pool)}) — wymaga wielokrotnego użycia różnych fragmentów tych samych klipów."
                    ),
                    "suggestions_pl": [
                        "użyto różnych niepokrywających się fragmentów istniejących klipów (bez regeneracji)",
                        "albo zmniejsz suwak intensywności montażu",
                        "albo dogeneruj dodatkowe ujęcia w P3/P5, jeśli potrzebujesz większej różnorodności",
                    ],
                })

            new_shots.extend(scene_raw_shots)

        shots = new_shots

    # 1.0.20: LTX A2V / Lip-Sync takes are fixed anchors on the song axis. Whatever the mode or intensity, the
    # shots that show them keep source_in = (shot start - take audio start) at speed 1.0; a head or tail the take
    # does not cover goes to the neighbouring cutaway (the cut moves, the picture never slides against the vocal).
    a2v_anchors = SV.anchors_from_assets(getattr(bundle, "video_assets", None))
    if a2v_anchors:
        shots, fit_notes = SV.fit_anchors(shots, a2v_anchors, bundle.clip_probes, fps)
        shots = SV.lock_anchors(shots, a2v_anchors, bundle.clip_probes, fps)
        notes.extend(fit_notes)
        n_a = sum(1 for s in shots if s.get("clip_id") in a2v_anchors)
        if n_a:
            notes.append(f"Lip-Sync: {n_a} ujęć A2V zakotwiczonych w czasie utworu (prędkość 1,0, bez przesunięcia).")

    # Final numbering, exact times, timecodes, lyrics mapping, and text_overlay attachment
    for idx, s in enumerate(shots, 1):
        sf, ef = int(s["start_frame"]), int(s["end_frame"])
        s["id"] = f"SHOT_{idx:03d}"
        s["duration_frames"] = ef - sf
        s["start"] = TL.frame_to_float(sf, fps, 4)
        s["end"] = TL.frame_to_float(ef, fps, 4)
        s["duration"] = TL.frame_to_float(ef - sf, fps, 4)
        s["timecode_in"] = TL.format_timecode(sf, fps)
        s["timecode_out"] = TL.format_timecode(ef, fps)
        cid = s.get("clip_id")
        if cid and cid in bundle.text_overlays_by_clip and "text_overlay" not in s:
            s["text_overlay"] = list(bundle.text_overlays_by_clip[cid])

        # Default source range if not yet selected by selector.py
        if "source_in_frame" not in s or "source_out_frame" not in s:
            probe = bundle.clip_probes.get(cid) if cid else None
            src_fps = TL.parse_rational((probe or {}).get("video", {}).get("fps_rational") or fps)
            req_src = TL.map_source_frames_for_output(ef - sf, fps, src_fps, speed=float(s.get("speed") or 1.0))
            max_src = int((probe or {}).get("video", {}).get("num_frames") or req_src)
            s["source_in_frame"] = 0
            s["source_out_frame"] = min(max_src, req_src)
            s["source_fps"] = TL.fps_to_str(src_fps)
            s["source_in"] = TL.frame_to_float(0, src_fps, 4)
            s["source_out"] = TL.frame_to_float(s["source_out_frame"], src_fps, 4)

    stats = P3_PLANNER.cut_statistics(shots, float(fps))
    tl_errors = TL.verify_timeline(
        shots, fps, [start_frame, total_frames],
        audio_duration_s=None if is_excerpt else audio_dur,
        clip_probes=None,
    )
    # 1.0.6: frame-level vocal synchronization compliance check
    from src.lyrics import vocal_timeline as VT
    all_clips_meta: dict[str, dict] = {}
    for c in (bundle.editing_plan.get("clips") or []):
        if c.get("id"):
            all_clips_meta[c["id"]] = dict(c)
    for cid, n in (bundle.clip_neutral_by_id or {}).items():
        all_clips_meta[cid] = {**all_clips_meta.get(cid, {}), **n}
    vtl = getattr(bundle, "vocal_timeline", None)
    vocal_issues = VT.check_frame_compliance(vtl, shots, all_clips_meta, fps=float(fps)) if vtl else []
    ls_cov = lipsync_coverage(bundle, p3_shots, shots, fps)
    if ls_cov["missing_clips"]:
        conflicts.append({
            "kind": "vocal_shots_dropped",
            "clips": ls_cov["missing_clips"],
            "message_pl": "Zaplanowane ujęcia wokalne nie trafiły na oś czasu: " + ", ".join(ls_cov["missing_clips"]),
        })
    for vi in vocal_issues:
        conflicts.append(vi)

    return {
        "format": "vclipmk.editing.final_plan",
        "format_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "project_id": bundle.project_dir.name,
        "director_version": bundle.director_version,
        "vocal_compliance": {"checked": bool(vtl), "issues_count": len(vocal_issues), "issues": vocal_issues,
                             "lipsync_coverage": ls_cov},
        "audio": {
            "path": str(bundle.audio_path) if bundle.audio_path else None,
            "duration_seconds": round(audio_dur, 6),
            "codec": ((bundle.audio_probe or {}).get("audio") or {}).get("codec"),
            "sample_rate": ((bundle.audio_probe or {}).get("audio") or {}).get("sample_rate"),
            "channels": ((bundle.audio_probe or {}).get("audio") or {}).get("channels"),
            "mode": "aac_compatible",
            "normalize": False,
        },
        "video": {
            "width": 1280,
            "height": 720,
            "fps_rational": TL.fps_to_str(fps),
            "fps": round(float(fps), 6),
            "timebase": f"1/{fps.numerator}" if fps.denominator == 1 else f"{fps.denominator}/{fps.numerator}",
            "pix_fmt": "yuv420p",
            "color_space": "bt709",
            "color_range": "tv",
            "fit_mode": "crop",
        },
        "editing": {
            "mode": mode,
            "mode_label_pl": EDIT_MODES[mode],
            "intensity": round(float(intensity), 3),
            "intensity_scale": round(scale, 3),
            "song_profile": song_prof,
            "is_excerpt": is_excerpt,
            "range_frames": [start_frame, total_frames],
            "range_seconds": [round(t_start, 4), round(t_end, 4)],
        },
        "color_grading": {
            "enabled": False,
            "auto_harmonize": False,
            "preserve_scene_palette": True,
            "global": {"brightness": 0.0, "contrast": 1.0, "saturation": 1.0, "gamma": 1.0},
        },
        "subtitles": {
            "enabled": True,
            "show_text_overlay": True,
            "show_lyrics": False,
            "title": "",
            "opening_credits": "",
            "closing_credits": "",
            "style": {
                "font_name": "Segoe UI",
                "font_size": 44,
                "color": "#FFFFFF",
                "opacity": 1.0,
                "outline_color": "#000000",
                "outline_width": 2.5,
                "position": "bottom",
                "animation": "fade",
            },
            "custom_entries": [],
        },
        "scenes": scenes,
        "shots": shots,
        "statistics": stats,
        "conflicts": conflicts,
        "timeline_errors": tl_errors,
        "notes": sorted(set(notes)),
    }
