"""VClipMk 1.0.11: Vocal stem lookup, timeline verification, and exact fragment extraction for Lip-Sync.

Rules:
- Reuse existing Demucs ``vocals.wav`` from P2 cache (``J:\\VClipMk\\cache\\lyrics\\<sha256>\\sep-*\\vocals.wav``).
- Never trim leading/trailing silence and never change audio tempo.
- Always verify duration alignment against the original MP3.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from src import logging_hub as LH
from src import paths
from src.editing import timeline as TL
from src.lyrics.vocal_timeline import find_demucs_vocals
from src.process_utils import silent_run


def resolve_song_sha256(project_dir: str | Path) -> str | None:
    pdir = Path(project_dir)
    for rel in ("analysis.json", "lyrics/lyrics_alignment.json", "vocal_timeline.json"):
        fp = pdir / rel
        if not fp.exists():
            continue
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        sha = (d.get("audio") or {}).get("sha256") or d.get("audio_sha256")
        if sha:
            return str(sha)
    return None


def find_project_vocals(project_dir: str | Path, audio_sha256: str | None = None) -> Path | None:
    """Return cached Demucs ``vocals.wav`` for the project without re-running separation."""
    sha = audio_sha256 or resolve_song_sha256(project_dir)
    if sha:
        v = find_demucs_vocals(sha)
        if v and v.exists():
            return v
    # Also check project-local lyrics folder if present
    pdir = Path(project_dir)
    for cand in sorted((pdir / "lyrics").glob("**/vocals.wav")) if (pdir / "lyrics").exists() else []:
        if cand.exists() and cand.stat().st_size > 1024:
            return cand
    return None


def verify_vocals_alignment(vocals_wav: str | Path, original_audio: str | Path, tolerance_s: float = 0.25) -> dict:
    """Check that isolated Demucs ``vocals.wav`` matches the original MP3 duration (zero tempo/offset drift)."""
    vp = Path(vocals_wav)
    op = Path(original_audio)
    if not vp.exists():
        return {"ok": False, "reason_pl": f"Brak pliku wokalu: {vp}"}
    if not op.exists():
        return {"ok": False, "reason_pl": f"Brak oryginalnego pliku audio: {op}"}
    pv = TL.probe_media(vp, count="packets")
    po = TL.probe_media(op, count="packets")
    dv = float(pv.get("format_duration") or (pv.get("audio") or {}).get("duration") or 0.0)
    do = float(po.get("format_duration") or (po.get("audio") or {}).get("duration") or 0.0)
    delta = abs(dv - do)
    ok = dv > 0 and do > 0 and delta <= tolerance_s
    res = {
        "ok": ok,
        "vocals_duration_s": round(dv, 4),
        "original_duration_s": round(do, 4),
        "delta_s": round(delta, 4),
        "tolerance_s": tolerance_s,
        "vocals_path": str(vp),
        "original_path": str(op),
    }
    if not ok:
        res["reason_pl"] = (
            f"Niezgodna długość izolowanego wokalu ({dv:.3f}s) z oryginałem ({do:.3f}s, różnica {delta:.3f}s)."
        )
    return res


def extract_vocal_fragment(
    source_audio: str | Path,
    start_s: float,
    duration_s: float,
    out_wav: str | Path,
    *,
    offset_ms: float = 0.0,
    sr: int = 16000,
) -> Path:
    """Slice an exact mono 16 kHz PCM WAV fragment ``[start_s + offset_ms/1000, +duration_s]``.

    Never trims silence and never alters tempo. If the shifted start is < 0 or extends past EOF,
    pads with exact digital silence so the output WAV has exact duration ``duration_s``.
    """
    src = Path(source_audio)
    if not src.exists():
        raise FileNotFoundError(f"Brak źródłowego pliku audio do Lip-Sync: {src}")
    dst = paths.ensure_inside(Path(out_wav), "fragment wokalu Lip-Sync")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.05, float(duration_s))
    eff_start = float(start_s) + float(offset_ms) / 1000.0
    pad_lead = max(0.0, -eff_start)
    seek_s = max(0.0, eff_start)
    read_dur = max(0.01, dur - pad_lead)

    # Exact duration filter: optional leading silence delay + apad + atrim to exact duration
    af_parts = [f"aresample={sr}:async=0"]
    if pad_lead > 1e-4:
        delay_ms = int(round(pad_lead * 1000.0))
        af_parts.append(f"adelay={delay_ms}:all=1")
    af_parts.append(f"apad=whole_dur={dur:.6f}")
    af_parts.append(f"atrim=0:{dur:.6f}")
    af = ",".join(af_parts)

    tmp = dst.with_suffix(".tmp.wav")
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-ss", f"{seek_s:.6f}",
        "-t", f"{read_dur:.6f}",
        "-i", str(src),
        "-af", af,
        "-ac", "1", "-ar", str(sr),
        "-c:a", "pcm_s16le",
        str(tmp),
    ]
    silent_run(cmd, env=paths.child_env(), check=True, capture_output=True, log_module="lipsync.audio", log_cmd=True)
    os.replace(tmp, dst)
    LH.log("lipsync.audio", "DEBUG",
           f"Przygotowano fragment wokalu {dst.name}: start={start_s:.3f}s (offset={offset_ms:+.0f}ms), dur={dur:.3f}s")
    return dst
