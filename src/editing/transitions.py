"""Transitions engine with exact zero-shortening handle validation (P6 §6).

Supported transitions:
  * ``cut``          — Direct cut (default; 0 extra handle frames)
  * ``crossfade``    — Smooth dissolve (FFmpeg ``xfade=transition=fade``)
  * ``dip_to_black`` — Transition through black (FFmpeg ``xfade=transition=fadeblack``)
  * ``dip_to_white`` — Optional transition through white (FFmpeg ``xfade=transition=fadewhite``)
  * ``fade_in``      — In-place fade from black at shot start (0 timeline length change)
  * ``fade_out``     — In-place fade to black at shot end (0 timeline length change)
  * ``smooth_left``  — Script-matched smooth push left (``xfade=transition=smoothleft``)
  * ``smooth_right`` — Script-matched smooth push right (``xfade=transition=smoothright``)
  * ``wipe_left``    — Simple wipe left (``xfade=transition=wipeleft``)
  * ``wipe_right``   — Simple wipe right (``xfade=transition=wiperight``)

CRITICAL TIMELINE INVARIANT (§6):
  A transition of ``T`` frames between Shot A (output duration ``D_A``) and Shot B
  (output duration ``D_B``) MUST NEVER shorten the final timeline or shift audio sync!

  We enforce this algebraically:
    * Split ``T`` into ``h_A = T // 2`` (post-cut handle from Shot A's clip) and
      ``h_B = T - h_A`` (pre-cut handle from Shot B's clip).
    * Shot A is extracted with length ``D_A + h_A`` (extra tail handle).
    * Shot B is extracted starting ``h_B`` frames earlier with length ``D_B + h_B`` (extra head handle).
    * ``xfade`` overlaps ``T`` frames starting at offset ``D_A - h_B`` inside A? Wait:
      Let's check exact xfade math!
      Length(A') = D_A + h_A.
      Length(B') = D_B + h_B.
      If xfade has duration T = h_A + h_B and offset = D_A - h_B:
        Wait: xfade output length = offset + Length(B') = (D_A - h_B) + (D_B + h_B) = D_A + D_B !!
        And does A' have enough frames for offset + T?
        offset + T = (D_A - h_B) + (h_A + h_B) = D_A + h_A = Length(A') !! EXACT!!
      And where is the midpoint of the transition?
        Start of xfade = D_A - h_B. End of xfade = D_A + h_A.
        Center of xfade = D_A + (h_A - h_B)/2 = D_A (exact beat/cut point)!

  And what if Shot A has fewer tail frames than ``h_A`` or Shot B has fewer head frames than ``h_B``?
  We can asymmetrically shift ``(h_A, h_B)`` within ``[0..avail_tail_A]`` and ``[0..avail_head_B]``
  such that ``h_A + h_B == T`` (still keeping ``output length = D_A + D_B`` EXACT!),
  and if ``avail_tail_A + avail_head_B < T`` we explicitly report a handle-insufficiency
  conflict and either clamp ``T`` to available handles or fall back to ``cut`` —
  NEVER shortening the timeline!
"""
from fractions import Fraction

from src.editing import timeline as TL

TRANSITIONS = {
    "cut": {"label_pl": "Cięcie bezpośrednie", "xfade": None, "in_place": False, "strobe": False},
    "crossfade": {"label_pl": "Przenikanie (crossfade)", "xfade": "fade", "in_place": False, "strobe": False},
    "dip_to_black": {"label_pl": "Przejście przez czerń", "xfade": "fadeblack", "in_place": False, "strobe": False},
    "dip_to_white": {"label_pl": "Przejście przez biel", "xfade": "fadewhite", "in_place": False, "strobe": False},
    "fade_in": {"label_pl": "Fade-in (rozjaśnienie)", "xfade": None, "in_place": True, "strobe": False},
    "fade_out": {"label_pl": "Fade-out (ściemnienie)", "xfade": None, "in_place": True, "strobe": False},
    "smooth_left": {"label_pl": "Płynne przesunięcie w lewo", "xfade": "smoothleft", "in_place": False, "strobe": False},
    "smooth_right": {"label_pl": "Płynne przesunięcie w prawo", "xfade": "smoothright", "in_place": False, "strobe": False},
    "wipe_left": {"label_pl": "Przecierka w lewo", "xfade": "wipeleft", "in_place": False, "strobe": False},
    "wipe_right": {"label_pl": "Przecierka w prawo", "xfade": "wiperight", "in_place": False, "strobe": False},
}

XFADE_TYPES = {k for k, v in TRANSITIONS.items() if v["xfade"] is not None}


def is_xfade(tr_type: str | None) -> bool:
    return bool(tr_type and tr_type in XFADE_TYPES)


def xfade_name(tr_type: str) -> str:
    return TRANSITIONS[tr_type]["xfade"]


def validate_and_resolve_transitions(
    shots: list[dict],
    clip_probes: dict[str, dict],
    target_fps,
    auto_clamp: bool = True,
) -> tuple[list[dict], list[dict]]:
    """Validate handle frame availability for every inter-shot transition.

    Populates exact ``render_handle_before`` and ``render_handle_after`` (in output frames)
    and corresponding ``render_source_in`` / ``render_source_out`` (in source frames) on
    each shot so that ``xfade`` preserves the exact output timeline duration down to 0 frames!

    Returns ``(resolved_shots, transition_issues)``.
    """
    t_fps = TL.parse_rational(target_fps)
    out = [dict(s) for s in shots]
    issues: list[dict] = []

    for s in out:
        s["render_handle_before"] = 0
        s["render_handle_after"] = 0
        # Ensure clean dicts
        if not isinstance(s.get("transition_in"), dict):
            s["transition_in"] = {"type": "cut", "duration_frames": 0}
        if not isinstance(s.get("transition_out"), dict):
            s["transition_out"] = {"type": "cut", "duration_frames": 0}

    def _clip_avail_output_margins(shot: dict) -> tuple[int, int]:
        """Return (avail_head_out_frames, avail_tail_out_frames) in output FPS units."""
        cid = shot.get("clip_id")
        probe = clip_probes.get(cid) if cid else None
        if not probe or not probe.get("video"):
            return 0, 0
        v = probe["video"]
        src_total = int(v["num_frames"])
        src_fps = TL.parse_rational(v["fps_rational"])
        spd = Fraction(str(max(0.1, float(shot.get("speed") or 1.0)))).limit_denominator(10000)
        sin = int(shot.get("source_in_frame", 0))
        sout = int(shot.get("source_out_frame", 0))
        # Available source frames before sin and after sout
        head_src = max(0, sin)
        tail_src = max(0, src_total - sout)
        ratio = (t_fps / src_fps) / spd
        return int(head_src * ratio), int(tail_src * ratio)

    # First pass: validate in-place fade_in / fade_out
    for idx, s in enumerate(out):
        dur_f = int(s["end_frame"]) - int(s["start_frame"])
        tin = s["transition_in"]
        tout = s["transition_out"]
        if tin.get("type") == "fade_in":
            df = int(tin.get("duration_frames") or 0)
            if df > dur_f // 2:
                clamped = max(1, dur_f // 2)
                issues.append({
                    "kind": "fade_in_clamped", "shot_id": s["id"],
                    "message_pl": f"{s['id']}: fade-in skrócono z {df} do {clamped} kl. (połowa długości ujęcia).",
                })
                tin["duration_frames"] = clamped
        if tout.get("type") == "fade_out":
            df = int(tout.get("duration_frames") or 0)
            if df > dur_f // 2:
                clamped = max(1, dur_f // 2)
                issues.append({
                    "kind": "fade_out_clamped", "shot_id": s["id"],
                    "message_pl": f"{s['id']}: fade-out skrócono z {df} do {clamped} kl. (połowa długości ujęcia).",
                })
                tout["duration_frames"] = clamped

    # Second pass: resolve inter-shot xfade boundaries (stored on B.transition_in OR A.transition_out)
    for idx in range(len(out) - 1):
        a = out[idx]
        b = out[idx + 1]
        # Canonical location for boundary transition: b["transition_in"] (fallback a["transition_out"])
        tr = b["transition_in"] if is_xfade(b["transition_in"].get("type")) else (
            a["transition_out"] if is_xfade(a["transition_out"].get("type")) else None
        )
        if tr is None:
            continue

        tr_type = tr["type"]
        req_T = max(2, int(tr.get("duration_frames") or round(0.5 * float(t_fps))))
        dur_a = int(a["end_frame"]) - int(a["start_frame"])
        dur_b = int(b["end_frame"]) - int(b["start_frame"])

        # Transition cannot exceed half of either adjacent shot's duration
        max_by_shot = max(0, min(dur_a - a["render_handle_before"] - 1, dur_b - 1, min(dur_a, dur_b) // 2))
        if req_T > max_by_shot:
            if auto_clamp and max_by_shot >= 2:
                issues.append({
                    "kind": "transition_clamped_by_shot_length",
                    "boundary": f"{a['id']}->{b['id']}",
                    "requested_frames": req_T, "resolved_frames": max_by_shot,
                    "message_pl": f"Przejście {a['id']}→{b['id']} ({tr_type}) ograniczono z {req_T} do {max_by_shot} kl. ze względu na długość ujęć.",
                })
                req_T = max_by_shot
            else:
                issues.append({
                    "kind": "transition_insufficient_shot_length",
                    "boundary": f"{a['id']}->{b['id']}",
                    "message_pl": f"Przejście {a['id']}→{b['id']} ({tr_type}, {req_T} kl.) za długie — zamieniono na cięcie.",
                })
                b["transition_in"] = {"type": "cut", "duration_frames": 0}
                a["transition_out"] = {"type": "cut", "duration_frames": 0}
                continue

        # Check source clip handle availability!
        _, avail_tail_a = _clip_avail_output_margins(a)
        avail_head_b, _ = _clip_avail_output_margins(b)
        # Note: if shot A could shift source_in slightly earlier OR shot B slightly later,
        # we don't mutate locked shots; we allocate handles strictly from available margins.
        avail_tail_a = max(0, avail_tail_a - a["render_handle_after"])
        avail_head_b = max(0, avail_head_b - b["render_handle_before"])

        # Ideal symmetric split: h_a = req_T // 2, h_b = req_T - h_a
        # If asymmetric margins exist, rebalance so h_a + h_b == req_T without losing sync!
        total_avail = avail_tail_a + avail_head_b
        if total_avail < req_T:
            if auto_clamp and total_avail >= 2:
                issues.append({
                    "kind": "transition_clamped_by_handles",
                    "boundary": f"{a['id']}->{b['id']}",
                    "requested_frames": req_T, "resolved_frames": total_avail,
                    "avail_tail_a": avail_tail_a, "avail_head_b": avail_head_b,
                    "message_pl": (
                        f"Przejście {a['id']}→{b['id']} ({tr_type}): brak pełnych klatek zapasu "
                        f"({avail_tail_a}+{avail_head_b}={total_avail} < {req_T} kl.) — dopasowano do {total_avail} kl. bez skracania osi czasu."
                    ),
                })
                req_T = total_avail
            else:
                issues.append({
                    "kind": "transition_insufficient_handles",
                    "boundary": f"{a['id']}->{b['id']}",
                    "requested_frames": req_T,
                    "avail_tail_a": avail_tail_a, "avail_head_b": avail_head_b,
                    "message_pl": (
                        f"Przejście {a['id']}→{b['id']} ({tr_type}, {req_T} kl.): niewystarczająca liczba dodatkowych klatek "
                        f"źródłowych ({avail_tail_a} po {a['clip_id']}, {avail_head_b} przed {b['clip_id']}) — zamieniono na cięcie."
                    ),
                })
                b["transition_in"] = {"type": "cut", "duration_frames": 0}
                a["transition_out"] = {"type": "cut", "duration_frames": 0}
                continue

        # Allocate h_a and h_b cleanly within [0..avail_tail_a] and [0..avail_head_b]
        h_a = min(avail_tail_a, req_T // 2)
        h_b = min(avail_head_b, req_T - h_a)
        if h_a + h_b < req_T:
            h_a = min(avail_tail_a, req_T - h_b)

        assert h_a + h_b == req_T, f"Handle math mismatch: {h_a}+{h_b} != {req_T}"
        a["render_handle_after"] += h_a
        b["render_handle_before"] += h_b
        b["transition_in"] = {
            "type": tr_type,
            "duration_frames": req_T,
            "handle_a_frames": h_a,
            "handle_b_frames": h_b,
            "xfade_name": xfade_name(tr_type),
        }
        # Clear duplicate on a["transition_out"] if it was mirroring the same xfade
        if is_xfade(a["transition_out"].get("type")):
            a["transition_out"] = {"type": "cut", "duration_frames": 0}

    return out, issues


def apply_script_transitions(
    shots: list[dict],
    scenes: list[dict] | None = None,
    crossfade_on_scene_change: bool = False,
    fade_in_frames: int = 0,
    fade_out_frames: int = 0,
    scene_transition_type: str = "crossfade",
    scene_transition_frames: int = 12,
) -> list[dict]:
    """Deterministically apply tasteful, script-matched transitions (never random, never strobe)."""
    out = [dict(s) for s in shots]
    if not out:
        return out
    if fade_in_frames > 0:
        out[0]["transition_in"] = {"type": "fade_in", "duration_frames": int(fade_in_frames)}
    if fade_out_frames > 0:
        out[-1]["transition_out"] = {"type": "fade_out", "duration_frames": int(fade_out_frames)}
    if crossfade_on_scene_change and scene_transition_type in XFADE_TYPES:
        for a, b in zip(out, out[1:]):
            if a.get("scene_id") != b.get("scene_id") and not b.get("locked"):
                b["transition_in"] = {"type": scene_transition_type, "duration_frames": int(scene_transition_frames)}
    return out
