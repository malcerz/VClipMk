"""Procedural 2D / FFmpeg video generation & ffprobe inspection (P5 §10, §12).

Clips that do not require AI video synthesis (black screen, solid colour,
title/text card, intentionally static image, or simple 2D Ken Burns camera zoom
/ pan over a still image) are rendered with FFmpeg in seconds without touching
GPU VRAM. Users can always override with ``force_ai=True``.
"""
import json
import os
import re
import subprocess
from fractions import Fraction
from pathlib import Path

from src import paths

STATIC_MOTION_HINTS = (
    "no movement", "no motion", "completely still", "still image", "static frame",
    "black screen", "solid black", "fade to black", "hold on black", "title card",
    "blank screen", "frozen frame", "motionless",
)
SIMPLE_2D_CAMERA = {
    "push_in": "zoom_in",
    "slow_push_in": "zoom_in",
    "dolly_in": "zoom_in",
    "zoom_in": "zoom_in",
    "pull_out": "zoom_out",
    "slow_pull_out": "zoom_out",
    "dolly_out": "zoom_out",
    "zoom_out": "zoom_out",
    "pan_left": "pan_left",
    "pan_right": "pan_right",
}
SUBJECT_MOTION_RE = re.compile(
    r"\b(walk|walks|walking|run|runs|turn|turns|turning|head|blink|blinks|breathe|breathes|hair|"
    r"hand|hands|arm|arms|speak|speaks|sing|sings|lips|mouth|smile|cry|tears|wind|rain|fog|smoke|"
    r"leaves|water|waves|flicker|flame|fire|bird|car|traffic|crowd|dance|sway|step|steps|look|looks|"
    r"eyes|gaze|write|writes|writing|page|pages|notebook|flip|flips|gesture|nod|nods)\b",
    re.I,
)


def classify_procedural(clip_neutral, p4_material=None, force_ai=False):
    """Decide whether a clip should be rendered procedurally (FFmpeg) or with AI.

    Returns ``(is_procedural: bool, spec: dict | None, reason_pl: str)``.
    """
    if force_ai:
        return False, None, "wymuszono generowanie AI przez użytkownika"

    # 1. Explicit procedural material from P3/P4 (black, solid_color, card, title)
    if p4_material and p4_material.get("kind") and p4_material["kind"] != "generated":
        return True, dict(p4_material), f"materiał proceduralny ({p4_material['kind']})"

    mat = clip_neutral.get("material")
    if isinstance(mat, dict) and mat.get("kind") and mat["kind"] != "generated":
        return True, dict(mat), f"materiał proceduralny ({mat['kind']})"

    kf = (clip_neutral.get("keyframe_prompt_en") or "").lower()
    mp = (clip_neutral.get("motion_prompt_en") or "").lower()
    cam = (clip_neutral.get("camera_movement") or "").lower().strip()
    chars = clip_neutral.get("character_ids") or []

    # Black screen / solid colour / title card detected from text
    if any(k in kf for k in ("black screen", "pure black", "solid black frame", "pitch black void", "total darkness, empty")):
        if not chars and "silhouette" not in kf:
            return True, {"kind": "black", "color": "#000000"}, "czarny ekran — renderowanie FFmpeg bez AI"

    if any(k in kf for k in ("title card", "solid color background", "plain background with text")):
        return True, {"kind": "card", "color": "#0b0b0d", "text": clip_neutral.get("text_overlay") or ""}, "prosta plansza / napisy — FFmpeg"

    # Static still: no character or no subject motion AND motion prompt explicitly static
    if not mp.strip() or any(h in mp for h in STATIC_MOTION_HINTS):
        if not SUBJECT_MOTION_RE.search(mp):
            return True, {"kind": "static_still"}, "statyczny obraz bez wymaganego ruchu — FFmpeg"

    # Simple 2D Ken Burns (only when NO characters & NO subject/environmental motion in prompt!)
    if not chars and cam in SIMPLE_2D_CAMERA and not SUBJECT_MOTION_RE.search(mp):
        return True, {"kind": "ken_burns", "effect": SIMPLE_2D_CAMERA[cam]}, f"prosty najazd 2D ({cam}) bez ruchu sceny — FFmpeg"

    return False, None, "wymaga animacji AI"


def probe_video(path):
    """Run ffprobe and return exact verified metadata dict (width, height, frames, rational fps, timebase, codec)."""
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        raise FileNotFoundError(f"Brak lub pusty plik wideo: {path}")
    cmd = [
        "ffprobe", "-v", "error", "-count_frames",
        "-show_entries", "format=duration,size,format_name:stream=index,codec_type,codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,time_base,nb_frames,nb_read_frames,duration",
        "-of", "json", str(p),
    ]
    from src.process_utils import silent_check_output
    out = silent_check_output(cmd, env=paths.child_env(), text=True, stderr=subprocess.PIPE, timeout=60, log_module="ffprobe")
    data = json.loads(out)
    streams = data.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not vstream:
        raise ValueError(f"Brak strumienia wideo w {path}")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    fps_rat = vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "24/1"
    if fps_rat in ("0/0", "0/1", ""):
        fps_rat = vstream.get("r_frame_rate") or "24/1"
    try:
        frac = Fraction(fps_rat)
        fps_float = round(float(frac), 4)
        fps_str = f"{frac.numerator}/{frac.denominator}"
    except Exception:
        fps_float = 0.0
        fps_str = str(fps_rat)
    nb_read = vstream.get("nb_read_frames")
    nb_hdr = vstream.get("nb_frames")
    frames = int(nb_read) if (nb_read and str(nb_read).isdigit()) else (int(nb_hdr) if (nb_hdr and str(nb_hdr).isdigit()) else 0)
    dur_raw = vstream.get("duration") or (data.get("format") or {}).get("duration")
    dur = round(float(dur_raw), 4) if dur_raw not in (None, "N/A") else (round(frames / fps_float, 4) if fps_float > 0 else 0.0)
    return {
        "width": int(vstream["width"]),
        "height": int(vstream["height"]),
        "num_frames": frames,
        "fps_rational": fps_str,
        "fps": fps_float,
        "timebase": vstream.get("time_base"),
        "duration_seconds": dur,
        "codec": vstream.get("codec_name"),
        "pix_fmt": vstream.get("pix_fmt"),
        "has_audio": has_audio,
        "size_bytes": p.stat().st_size,
        "format_name": (data.get("format") or {}).get("format_name"),
    }


def render_procedural(dest_path, spec, width=1280, height=720, fps=24, duration_seconds=5.0,
                      source_image=None, crf=18):
    """Render a procedural MP4 clip with FFmpeg atomically (temp → os.replace)."""
    dest = paths.ensure_inside(dest_path, "proceduralny klip wideo")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(f".{os.getpid()}.tmp.mp4")
    w = max(16, int(width) - (int(width) % 2))
    h = max(16, int(height) - (int(height) % 2))
    fps = int(round(fps))
    nframes = max(1, int(round(float(duration_seconds) * fps)))
    dur = nframes / float(fps)
    kind = (spec or {}).get("kind", "black")

    if kind in ("black", "solid_color", "color", "card", "title"):
        color = (spec or {}).get("color") or "#000000"
        if color.startswith("#"):
            color = "0x" + color[1:]
        vf = []
        txt = (spec or {}).get("text") or ""
        if txt:
            safe = txt.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
            vf.append(f"drawtext=text='{safe}':fontcolor=white:fontsize={max(24, h // 18)}:x=(w-text_w)/2:y=(h-text_h)/2")
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={w}x{h}:r={fps}:d={dur:.4f}",
        ]
        if vf:
            cmd += ["-vf", ",".join(vf)]
        cmd += ["-frames:v", str(nframes), "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp)]
    elif kind == "static_still" and source_image and Path(source_image).exists():
        vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-loop", "1", "-framerate", str(fps), "-i", str(source_image),
            "-vf", vf, "-frames:v", str(nframes),
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp),
        ]
    elif kind == "ken_burns" and source_image and Path(source_image).exists():
        eff = (spec or {}).get("effect", "zoom_in")
        # Render at 2x oversample before zoompan to keep subpixel motion smooth
        ow, oh = w * 2, h * 2
        if eff == "zoom_in":
            zp = f"zoompan=z='1+0.10*on/{nframes}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={nframes}:s={w}x{h}:fps={fps}"
        elif eff == "zoom_out":
            zp = f"zoompan=z='1.10-0.10*on/{nframes}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={nframes}:s={w}x{h}:fps={fps}"
        elif eff == "pan_right":
            zp = f"zoompan=z='1.08':x='(iw-iw/zoom)*on/{nframes}':y='ih/2-(ih/zoom/2)':d={nframes}:s={w}x{h}:fps={fps}"
        else:  # pan_left
            zp = f"zoompan=z='1.08':x='(iw-iw/zoom)*(1-on/{nframes})':y='ih/2-(ih/zoom/2)':d={nframes}:s={w}x{h}:fps={fps}"
        vf = f"scale={ow}:{oh}:force_original_aspect_ratio=increase,crop={ow}:{oh},{zp},setsar=1"
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source_image), "-vf", vf, "-frames:v", str(nframes),
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp),
        ]
    else:
        # Safe fallback: black frame if still image missing
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={fps}:d={dur:.4f}",
            "-frames:v", str(nframes), "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp),
        ]

    from src.process_utils import silent_run
    silent_run(cmd, check=True, env=paths.child_env(), timeout=120, capture_output=True, log_module="procedural", log_cmd=True)
    os.replace(tmp, dest)
    return probe_video(dest)
