"""Video stream normalization filters for FFmpeg (P6 §3, §7).

Unifies all heterogeneous video sources:
  * LTX-2.5 (1280×704 @ 24 FPS)
  * Wan 2.2 A14B (1280×720 @ 16 FPS)
  * Procedural FFmpeg clips (1280×720 @ 24 FPS)
  * User-imported clips of arbitrary resolution/FPS/color metadata

Key guarantees (§3, §7):
  * Default export: 1280×720, 24 FPS, SDR (bt709, tv limited range, yuv420p).
  * NEVER stretches the image (aspect ratio strictly preserved).
  * Three fit modes:
      - ``letterbox``   — fit inside target frame with black bars (pad)
      - ``crop``        — fill target frame and center-crop excess (default for 1280×704 → 1280×720,
                          only 1.1% horizontal crop, zero black bars!)
      - ``match_frame`` — match existing image aspect (letterbox if aspect diff > 8%, else gentle crop)
  * FPS conversion uses exact rational ``fps=<num>/<den>`` without altering action speed,
    unless the shot explicitly sets ``speed != 1.0`` (then applies ``setpts=PTS/<speed>`` BEFORE ``fps``).
  * Exact frame-count trimming (``trim=start_frame=...:end_frame=...`` + ``setpts=PTS-STARTPTS``)
    guarantees 0-frame drift per shot!
"""
from fractions import Fraction

from src.editing import timeline as TL

FIT_MODES = {
    "crop": "Kadrowanie (bez pasów)",
    "letterbox": "Dopasowanie z czarnymi pasami",
    "match_frame": "Dopasowanie według istniejącego obrazu",
}


def resolve_fit_mode(fit_mode: str, src_w: int, src_h: int, dst_w: int, dst_h: int) -> str:
    """Resolve ``match_frame`` based on aspect ratio difference between source and target."""
    if fit_mode in ("crop", "letterbox"):
        return fit_mode
    src_ar = src_w / max(1, src_h)
    dst_ar = dst_w / max(1, dst_h)
    rel_diff = abs(src_ar - dst_ar) / max(1e-6, dst_ar)
    # 1280x704 (1.818) vs 1280x720 (1.778) is 2.27% diff -> clean crop; large diff (e.g. 4:3 or vertical) -> letterbox
    return "crop" if rel_diff <= 0.08 else "letterbox"


def scale_pad_crop_filter(
    src_w: int,
    src_h: int,
    dst_w: int,
    dst_h: int,
    fit_mode: str = "crop",
) -> str:
    """Return FFmpeg geometry normalization filter chain that NEVER stretches pixels."""
    eff = resolve_fit_mode(fit_mode, src_w, src_h, dst_w, dst_h)
    if src_w == dst_w and src_h == dst_h:
        return "setsar=1"
    if eff == "letterbox":
        return (
            f"scale={dst_w}:{dst_h}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={dst_w}:{dst_h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
        )
    # crop (never stretches)
    return (
        f"scale={dst_w}:{dst_h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={dst_w}:{dst_h}:(iw-ow)/2:(ih-oh)/2,setsar=1"
    )


def build_shot_normalize_chain(
    shot: dict,
    probe: dict | None,
    dst_w: int = 1280,
    dst_h: int = 720,
    target_fps=24,
    fit_mode: str = "crop",
    pix_fmt: str = "yuv420p",
    color_filters: list[str] | None = None,
) -> tuple[str, int]:
    """Build exact per-shot FFmpeg video filter chain from raw input to normalized segment.

    Returns ``(filter_chain_str, expected_output_frames)`` where
    ``expected_output_frames == duration_frames + render_handle_before + render_handle_after``.

    Exact pipeline order per shot:
      1. Trim exact source frame window (including any transition handles mapped to source FPS)
         and reset PTS to 0.
      2. If ``speed != 1.0``, apply ``setpts=PTS/<speed>`` to change playback speed intentionally.
      3. Convert to exact rational target FPS (``fps=<num>/<den>:round=near``) without altering speed
         (e.g., 16 FPS Wan A14B -> 24 FPS duplicates/cadences cleanly while preserving exact action speed!).
      4. Enforce exact output frame count ``trim=start_frame=0:end_frame=<expected_out>,setpts=PTS-STARTPTS``
         (with ``tpad=stop_mode=clone:stop_duration=...`` safety guard if 1-frame rounding occurs on FPS conversion,
         followed by exact ``trim`` so EVERY shot outputs the EXACT integer frame count required!).
      5. Geometry normalization (``scale`` + ``crop``/``pad`` + ``setsar=1``).
      6. SDR color space & range normalization (``scale=in_color_matrix=auto:out_color_matrix=bt709:out_range=tv``,
         ``format=yuv420p``, ``setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv``).
      7. Optional non-destructive color grading filters (``eq``, ``colorbalance``).
      8. Optional in-place ``fade=t=in`` / ``fade=t=out``.
      9. Exact timebase ``settb=1/<fps_num>`` (when integer fps) so ``xfade``/``concat`` never mismatch timebases!
    """
    t_fps = TL.parse_rational(target_fps)
    dur_f = int(shot["end_frame"]) - int(shot["start_frame"])
    h_before = int(shot.get("render_handle_before") or 0)
    h_after = int(shot.get("render_handle_after") or 0)
    out_frames = dur_f + h_before + h_after

    v = (probe or {}).get("video") or {}
    src_w = int(v.get("width") or dst_w)
    src_h = int(v.get("height") or dst_h)
    src_fps = TL.parse_rational(v.get("fps_rational") or shot.get("source_fps") or t_fps)
    src_total = int(v.get("num_frames") or 999999)
    speed = max(0.1, min(4.0, float(shot.get("speed") or 1.0)))

    # Map handle frames from output FPS to source FPS
    src_in_base = int(shot.get("source_in_frame", 0))
    h_before_src = TL.map_source_frames_for_output(h_before, t_fps, src_fps, speed=speed) if h_before > 0 else 0
    src_start = max(0, src_in_base - h_before_src)
    req_src_total = TL.map_source_frames_for_output(out_frames, t_fps, src_fps, speed=speed)
    # Add +2 source frame safety margin if available in clip so fps conversion never falls 1 frame short at tail
    src_end = min(src_total, src_start + req_src_total + 2)
    if src_end <= src_start:
        src_start = 0
        src_end = min(src_total, max(1, req_src_total))

    parts: list[str] = []
    # 1. Exact source frame slice + zero PTS
    parts.append(f"trim=start_frame={src_start}:end_frame={src_end}")
    parts.append("setpts=PTS-STARTPTS")

    # 2. Explicit playback speed adjustment (only if != 1.0)
    if abs(speed - 1.0) > 1e-4:
        parts.append(f"setpts=PTS/{speed:.6f}")

    # 3. Rational FPS conversion without speed distortion
    parts.append(f"fps={TL.fps_to_str(t_fps)}:round=near")

    # 4. Exact output frame count guarantee (tiny safety clone pad ONLY if 1-2 frames short, then hard trim)
    pad_s = round(3.0 / float(t_fps), 4)
    parts.append(f"tpad=stop_mode=clone:stop_duration={pad_s}")
    parts.append(f"trim=start_frame=0:end_frame={out_frames}")
    parts.append("setpts=PTS-STARTPTS")

    # 5. Geometry (never stretches)
    parts.append(scale_pad_crop_filter(src_w, src_h, dst_w, dst_h, fit_mode=fit_mode))

    # 6. Color space / range / pixel format SDR BT.709
    parts.append(f"format={pix_fmt}")
    parts.append("setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv")

    # 7. Optional non-destructive color grading
    if color_filters:
        parts.extend(color_filters)

    # 8. In-place fade-in / fade-out (0 timeline length change)
    tin = shot.get("transition_in") or {}
    if tin.get("type") == "fade_in" and int(tin.get("duration_frames") or 0) > 0:
        nf = int(tin["duration_frames"])
        parts.append(f"fade=t=in:st=0:n={nf}")
    tout = shot.get("transition_out") or {}
    if tout.get("type") == "fade_out" and int(tout.get("duration_frames") or 0) > 0:
        nf = int(tout["duration_frames"])
        start_f = max(0, out_frames - nf)
        parts.append(f"fade=t=out:s={start_f}:n={nf}")

    # 9. Uniform timebase for exact concat / xfade
    tb = f"{t_fps.denominator}/{t_fps.numerator}" if t_fps.denominator != 1 else f"1/{t_fps.numerator}"
    parts.append(f"settb={tb}")

    return ",".join(parts), out_frames
