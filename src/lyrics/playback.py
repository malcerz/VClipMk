"""PCM16 playback copies of the separated stems for the GUI player.

The stems have exactly the sample count of the decoded original, so the
playback position stays valid when switching between original / vocals /
instruments / metronome. Only a peak scale-down is applied (no time change);
the original audio file is never modified."""
import hashlib
import wave
from pathlib import Path

import numpy as np

from src.audio.metronome import decode_stereo

ROOT = Path(__file__).resolve().parents[2]
MODES = {"original": "Oryginalna muzyka", "vocals": "Sam wokal", "instruments": "Same instrumenty",
         "metronome": "Muzyka z metronomem"}


def render_stem(stem_path, sha, kind, sr=44100):
    stem_path = Path(stem_path)
    sig = hashlib.sha256(f"{stem_path}|{stem_path.stat().st_size}|{sr}".encode()).hexdigest()[:12]
    folder = ROOT / "cache" / "playback" / sha
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{kind}-{sig}.wav"
    if not out.exists():
        y = decode_stereo(stem_path, sr)
        peak = float(np.max(np.abs(y))) if len(y) else 1.0
        if peak > 0.99:
            y = y * (0.99 / peak)
        pcm = (np.clip(y, -1, 1) * 32767).astype("<i2")
        tmp = out.with_suffix(".tmp")
        with wave.open(str(tmp), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(pcm.tobytes())
        tmp.replace(out)
    return {"path": str(out), "mode": kind}


def envelope(path, sr=4000, hop_s=0.02):
    """Peak envelope for waveform display (FFmpeg decode, mono)."""
    from src.lyrics.audio import decode
    y = decode(path, sr=sr)
    hop = max(1, int(sr * hop_s))
    n = len(y) // hop
    if n == 0:
        return np.zeros(0), np.zeros(0)
    env = np.abs(y[: n * hop]).reshape(n, hop).max(axis=1)
    return np.arange(n) * hop_s, env
