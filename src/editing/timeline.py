"""Exact rational timeline math, FFmpeg environment isolation, and ffprobe inspection (P6 §3).

The original audio file is the master clock. All timeline positions, shot
boundaries, transition handles, and FPS conversions use exact integer frame
indices and ``fractions.Fraction`` timebases so floating-point rounding drift
never accumulates across a full music video.
"""
import json
import math
import subprocess
from fractions import Fraction
from pathlib import Path

from src import paths

FONTCONFIG_CONF = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>C:/Windows/Fonts</dir>
  <cachedir>{cachedir}</cachedir>
</fontconfig>
"""


def ensure_fontconfig() -> tuple[Path, Path]:
    """Ensure FFmpeg/libass fontconfig cache stays strictly inside J:\\VClipMk\\cache\\fontconfig."""
    fc_dir = paths.ensure_inside(paths.CACHE / "fontconfig", "cache fontconfig")
    fc_dir.mkdir(parents=True, exist_ok=True)
    fc_file = fc_dir / "fonts.conf"
    if not fc_file.exists():
        fc_file.write_text(FONTCONFIG_CONF.format(cachedir=fc_dir.as_posix()), encoding="utf-8")
    return fc_dir, fc_file


def ffmpeg_env(extra: dict | None = None) -> dict[str, str]:
    """Verified child environment for FFmpeg/ffprobe with fontconfig and temp redirected to J:."""
    fc_dir, fc_file = ensure_fontconfig()
    merged = {
        "FONTCONFIG_FILE": str(fc_file),
        "FONTCONFIG_PATH": str(fc_dir),
    }
    if extra:
        merged.update(extra)
    return paths.child_env(merged)


def parse_rational(val, default: Fraction = Fraction(24, 1)) -> Fraction:
    """Parse rational string like '24/1', '24000/1001', or number into exact Fraction."""
    if isinstance(val, Fraction):
        return val if val > 0 else default
    if val is None or val in ("", "0/0", "0/1", "N/A"):
        return default
    try:
        if isinstance(val, str) and "/" in val:
            num, den = val.split("/", 1)
            n, d = int(num.strip()), int(den.strip())
            if n > 0 and d > 0:
                return Fraction(n, d)
            return default
        f = Fraction(str(val)).limit_denominator(100000)
        return f if f > 0 else default
    except Exception:
        return default


def fps_to_str(fps: Fraction | int | float) -> str:
    fr = parse_rational(fps)
    return f"{fr.numerator}/{fr.denominator}"


def time_to_frame(seconds: float | Fraction, fps: Fraction | int | float, mode: str = "round") -> int:
    """Convert seconds to integer frame index using exact rational arithmetic."""
    fr = parse_rational(fps)
    t = seconds if isinstance(seconds, Fraction) else Fraction(str(seconds)).limit_denominator(1_000_000)
    exact = t * fr
    if mode == "floor":
        return math.floor(exact)
    if mode == "ceil":
        return math.ceil(exact)
    return round(exact)


def frame_to_time(frame: int, fps: Fraction | int | float) -> Fraction:
    """Convert integer frame index to exact rational seconds."""
    return Fraction(int(frame), 1) / parse_rational(fps)


def frame_to_float(frame: int, fps: Fraction | int | float, ndigits: int = 6) -> float:
    return round(float(frame_to_time(frame, fps)), ndigits)


def format_timecode(frame: int, fps: Fraction | int | float) -> str:
    """Format integer frame as HH:MM:SS:FF."""
    fr = parse_rational(fps)
    fps_int = max(1, round(float(fr)))
    f = max(0, int(frame))
    ff = f % fps_int
    tot_s = f // fps_int
    ss = tot_s % 60
    mm = (tot_s // 60) % 60
    hh = tot_s // 3600
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def audio_duration_to_total_frames(audio_duration_s: float | Fraction, fps: Fraction | int | float) -> int:
    """Total output video frames matching audio duration within <= 1 frame without cutting audio end.

    Uses ceil when fractional remainder > 0.001 frames so the visual timeline never
    truncates the tail of the original music track, while remaining within 1 frame.
    """
    fr = parse_rational(fps)
    dur = audio_duration_s if isinstance(audio_duration_s, Fraction) else Fraction(str(audio_duration_s)).limit_denominator(1_000_000)
    exact = dur * fr
    floored = math.floor(exact)
    if exact - floored > Fraction(1, 1000):
        return floored + 1
    return max(1, floored)


def map_source_frames_for_output(
    output_frames: int,
    target_fps: Fraction | int | float,
    source_fps: Fraction | int | float,
    speed: float = 1.0,
) -> int:
    """Exact number of source-clip frames needed to cover ``output_frames`` at ``target_fps``
    without altering action speed (unless ``speed != 1.0``).

    Example: 72 output frames at 24 FPS (3.0 s) from a 16 FPS Wan A14B clip at 1.0x speed
    requires ``ceil(72 * (16/24)) = 48`` source frames.
    """
    t_fps = parse_rational(target_fps)
    s_fps = parse_rational(source_fps)
    spd = Fraction(str(max(0.1, float(speed)))).limit_denominator(10000)
    exact_src = Fraction(int(output_frames), 1) * (s_fps / t_fps) * spd
    return max(1, math.ceil(exact_src))


def source_time_span(source_in_frame: int, source_out_frame: int, source_fps: Fraction | int | float) -> tuple[Fraction, Fraction]:
    """Exact (start_seconds, end_seconds) in source clip timebase."""
    s_fps = parse_rational(source_fps)
    return Fraction(int(source_in_frame), 1) / s_fps, Fraction(int(source_out_frame), 1) / s_fps


def probe_media(path: str | Path, read_packets: bool = False, count: str = "frames") -> dict:
    """Inspect a video or audio file via ffprobe with exact frame count, PTS, FPS, timebase,
    and distinction between last frame PTS and full stream duration.

    ``count="packets"`` counts demuxed packets instead of decoding every frame (one packet == one frame for
    the P7 lossless intermediates); decoding a 4K60 4:4:4 intermediate can take minutes.
    """
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        raise FileNotFoundError(f"Brak lub pusty plik multimedialny: {path}")

    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries",
        "format=filename,format_name,duration,size,bit_rate:"
        "stream=index,codec_type,codec_name,profile,width,height,sample_aspect_ratio,"
        "display_aspect_ratio,pix_fmt,color_space,color_transfer,color_primaries,color_range,"
        "r_frame_rate,avg_frame_rate,time_base,start_time,start_pts,duration,duration_ts,"
        "nb_frames,nb_read_frames,nb_read_packets,sample_rate,channels,channel_layout,bit_rate",
        "-count_packets" if count == "packets" else "-count_frames",
        "-of", "json",
        str(p),
    ]
    # large files (4K / 60 fps exports) need more than a minute to decode for an exact frame count
    timeout = max(300, int(p.stat().st_size / 2 ** 20 / 4))
    from src.process_utils import silent_check_output
    out = silent_check_output(cmd, env=ffmpeg_env(), text=True, stderr=subprocess.PIPE, timeout=timeout, log_module="ffprobe")
    data = json.loads(out)
    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    result: dict = {
        "path": str(p),
        "size_bytes": p.stat().st_size,
        "format_name": fmt.get("format_name"),
        "format_duration": float(fmt["duration"]) if fmt.get("duration") not in (None, "N/A") else None,
        "has_video": vstream is not None,
        "has_audio": astream is not None,
        "video": None,
        "audio": None,
    }

    if vstream is not None:
        r_fps = parse_rational(vstream.get("r_frame_rate"), Fraction(24, 1))
        avg_fps = parse_rational(vstream.get("avg_frame_rate"), r_fps)
        fps = avg_fps if avg_fps > 0 else r_fps
        nb_read = vstream.get("nb_read_packets") if count == "packets" else vstream.get("nb_read_frames")
        nb_hdr = vstream.get("nb_frames")
        num_frames = int(nb_read) if (nb_read and str(nb_read).isdigit()) else (
            int(nb_hdr) if (nb_hdr and str(nb_hdr).isdigit()) else 0
        )
        tb = parse_rational(vstream.get("time_base"), Fraction(1, 1000))
        start_time = float(vstream["start_time"]) if vstream.get("start_time") not in (None, "N/A") else 0.0
        stream_dur = (
            float(vstream["duration"])
            if vstream.get("duration") not in (None, "N/A")
            else (result["format_duration"] if result["format_duration"] is not None else float(Fraction(num_frames, 1) / fps))
        )
        # Difference between last frame PTS and full stream duration:
        # Frame 0 starts at PTS 0, frame N-1 starts at (N-1)/fps, and occupies [ (N-1)/fps, N/fps ).
        last_frame_pts = float(Fraction(max(0, num_frames - 1), 1) / fps) if num_frames > 0 else 0.0
        frame_duration = float(Fraction(1, 1) / fps)
        nominal_stream_dur = float(Fraction(num_frames, 1) / fps) if num_frames > 0 else stream_dur

        last_pkt_pts = None
        last_pkt_dur = None
        if read_packets and num_frames > 0:
            pcmd = [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "packet=pts_time,duration_time",
                "-of", "json", str(p),
            ]
            pout = silent_check_output(pcmd, env=ffmpeg_env(), text=True, stderr=subprocess.PIPE, timeout=60, log_module="ffprobe")
            pkts = json.loads(pout).get("packets") or []
            if pkts:
                pts_vals = [float(pk["pts_time"]) for pk in pkts if pk.get("pts_time") not in (None, "N/A")]
                if pts_vals:
                    last_pkt_pts = max(pts_vals)
                durs = [float(pk["duration_time"]) for pk in pkts if pk.get("duration_time") not in (None, "N/A")]
                if durs:
                    last_pkt_dur = durs[-1]

        result["video"] = {
            "codec": vstream.get("codec_name"),
            "profile": vstream.get("profile"),
            "width": int(vstream["width"]),
            "height": int(vstream["height"]),
            "sar": vstream.get("sample_aspect_ratio") or "1:1",
            "dar": vstream.get("display_aspect_ratio") or "",
            "pix_fmt": vstream.get("pix_fmt"),
            "color_space": vstream.get("color_space") or "unknown",
            "color_transfer": vstream.get("color_transfer") or "unknown",
            "color_primaries": vstream.get("color_primaries") or "unknown",
            "color_range": vstream.get("color_range") or "unknown",
            "r_frame_rate": fps_to_str(r_fps),
            "avg_frame_rate": fps_to_str(avg_fps),
            "fps_rational": fps_to_str(fps),
            "fps": round(float(fps), 6),
            "time_base": vstream.get("time_base"),
            "time_base_rational": fps_to_str(tb),
            "start_time": round(start_time, 6),
            "num_frames": num_frames,
            "stream_duration": round(stream_dur, 6),
            "nominal_duration": round(nominal_stream_dur, 6),
            "last_frame_pts": round(last_pkt_pts if last_pkt_pts is not None else last_frame_pts, 6),
            "last_frame_duration": round(last_pkt_dur if last_pkt_dur is not None else frame_duration, 6),
            "last_frame_to_end_gap": round(stream_dur - (last_pkt_pts if last_pkt_pts is not None else last_frame_pts), 6),
        }

    if astream is not None:
        a_dur = (
            float(astream["duration"])
            if astream.get("duration") not in (None, "N/A")
            else result["format_duration"]
        )
        a_start = float(astream["start_time"]) if astream.get("start_time") not in (None, "N/A") else 0.0
        result["audio"] = {
            "codec": astream.get("codec_name"),
            "sample_rate": int(astream["sample_rate"]) if astream.get("sample_rate") else None,
            "channels": int(astream["channels"]) if astream.get("channels") else None,
            "channel_layout": astream.get("channel_layout"),
            "bit_rate": int(astream["bit_rate"]) if str(astream.get("bit_rate", "")).isdigit() else None,
            "start_time": round(a_start, 6),
            "duration": round(a_dur, 6) if a_dur is not None else None,
            "time_base": astream.get("time_base"),
        }

    return result


def verify_timeline(
    shots: list[dict],
    fps: Fraction | int | float,
    range_frames: tuple[int, int] | list[int],
    audio_duration_s: float | None = None,
    clip_probes: dict[str, dict] | None = None,
) -> list[str]:
    """Strictly verify timeline continuity, zero gaps, zero unplanned overlaps,
    source clip bounds (respecting source FPS & speed), and audio duration tolerance (<= 1 frame).
    """
    errors: list[str] = []
    fr = parse_rational(fps)
    f0, f1 = int(range_frames[0]), int(range_frames[1])
    if not shots:
        return ["Brak ujęć na osi czasu."]
    if int(shots[0]["start_frame"]) != f0:
        errors.append(f"Pierwsze ujęcie zaczyna się w klatce {shots[0]['start_frame']}, oczekiwano {f0}.")
    if int(shots[-1]["end_frame"]) != f1:
        errors.append(f"Ostatnie ujęcie kończy się w klatce {shots[-1]['end_frame']}, oczekiwano {f1}.")

    for a, b in zip(shots, shots[1:]):
        ae, bs = int(a["end_frame"]), int(b["start_frame"])
        if bs > ae:
            errors.append(f"Luka między {a['id']} a {b['id']}: klatki {ae}..{bs} ({bs - ae} kl.).")
        elif bs < ae:
            errors.append(f"Nieplanowane nakładanie między {a['id']} a {b['id']}: {bs} < {ae}.")

    for s in shots:
        sf, ef = int(s["start_frame"]), int(s["end_frame"])
        if ef <= sf:
            errors.append(f"{s['id']}: długość <= 0 klatek ({sf}..{ef}).")
        dur_f = ef - sf
        if "duration_frames" in s and int(s["duration_frames"]) != dur_f:
            errors.append(f"{s['id']}: duration_frames={s['duration_frames']} != end-start ({dur_f}).")
        if clip_probes is not None and s.get("clip_id"):
            cp = clip_probes.get(s["clip_id"])
            if cp and cp.get("video"):
                v = cp["video"]
                src_total = int(v["num_frames"])
                src_in = int(s.get("source_in_frame", 0))
                src_out = int(s.get("source_out_frame", 0))
                if src_in < 0 or src_out > src_total or src_out <= src_in:
                    errors.append(
                        f"{s['id']} ({s['clip_id']}): zakres źródła [{src_in}, {src_out}) poza klipem [0, {src_total})."
                    )

    if audio_duration_s is not None and f0 == 0:
        vid_dur = float(Fraction(f1 - f0, 1) / fr)
        one_frame = float(Fraction(1, 1) / fr)
        diff = vid_dur - float(audio_duration_s)
        if abs(diff) > one_frame + 1e-4:
            errors.append(
                f"Długość osi czasu wideo ({vid_dur:.4f} s) odbiega od audio ({audio_duration_s:.4f} s) "
                f"o {diff:+.4f} s (> tolerancja 1 klatki = {one_frame:.4f} s)."
            )
        if diff < -(one_frame + 1e-4):
            errors.append("Oś czasu wideo obcina końcówkę oryginalnego utworu audio.")

    return errors
