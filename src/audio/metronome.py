"""Sample-accurate monitoring tracks (music + clicks) rendered as PCM.

Clicks are placed at round(t * sr) in the same FFmpeg-decoded timeline the
player plays, so no GUI timer is involved in click timing.
"""
import hashlib
import json
import shutil
import wave
from pathlib import Path

import numpy as np
from src.process_utils import silent_run

ROOT = Path(__file__).resolve().parents[2]
MODES = {
    "original": "Oryginalna muzyka",
    "beats": "Muzyka + beaty",
    "downbeats": "Muzyka + początki taktów",
    "accents": "Muzyka + silne akcenty",
    "metronome": "Sam metronom",
}
RENDER_VERSION = 1


def decode_stereo(path, sr=44100):
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("FFmpeg nie jest dostępny w PATH.")
    q = silent_run([ff, "-v", "error", "-i", str(path), "-f", "f32le", "-acodec", "pcm_f32le",
                    "-ac", "2", "-ar", str(sr), "pipe:1"], capture_output=True, check=True, log_module="ffmpeg")
    return np.frombuffer(q.stdout, dtype="<f4").reshape(-1, 2).copy()


def click(sr, freq, length=0.03, decay=140.0, gain=1.0):
    t = np.arange(int(length * sr)) / sr
    return (gain * np.exp(-t * decay) * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def click_track(n, sr, events):
    """events: list of (time_seconds, kind). Returns mono float32 of length n
    and the integer sample positions used."""
    y = np.zeros(n, dtype=np.float32)
    sounds = {"beat": click(sr, 1500, gain=.55), "downbeat": click(sr, 2600, gain=.9),
              "accent": click(sr, 900, length=.04, decay=90, gain=.8)}
    positions = []
    for t, kind in events:
        p = int(round(t * sr))
        if p < 0 or p >= n:
            continue
        s = sounds[kind]
        e = min(n, p + len(s))
        y[p:e] += s[:e - p]
        positions.append(p)
    return y, positions


def events_for(mode, beats, downbeats, accents):
    if mode == "beats":
        return [(t, "beat") for t in beats]
    if mode == "downbeats":
        return [(t, "downbeat") for t in downbeats]
    if mode == "accents":
        return [(t, "accent") for t in accents]
    if mode == "metronome":
        down = set(round(t, 3) for t in downbeats)
        return [(t, "downbeat" if round(t, 3) in down else "beat") for t in beats] + \
               [(t, "downbeat") for t in downbeats if all(abs(t - b) > .03 for b in beats)]
    return []


def render(path, sha, mode, beats, downbeats, accents, sr=44100, music=None, out_dir=None):
    """Render (or reuse) the monitoring WAV for ``mode``. Returns dict with the
    WAV path and click sample positions."""
    if mode == "original":
        return {"path": str(path), "mode": mode, "positions": []}
    events = events_for(mode, beats, downbeats, accents)
    sig = hashlib.sha256(json.dumps([RENDER_VERSION, mode, sr, [round(t, 4) for t, _ in events]]).encode()).hexdigest()[:12]
    folder = Path(out_dir or ROOT / "cache" / "playback" / sha)
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{mode}-{sig}.wav"
    if music is None:
        music = decode_stereo(path, sr)
    clicks, positions = click_track(len(music), sr, events)
    if not out.exists():
        if mode == "metronome":
            mix = np.repeat(clicks[:, None], 2, axis=1)
        else:
            mix = music * 0.7 + clicks[:, None] * 0.8
        peak = float(np.max(np.abs(mix))) if len(mix) else 1.0
        if peak > 0.99:
            mix = mix * (0.99 / peak)
        pcm = (np.clip(mix, -1, 1) * 32767).astype("<i2")
        tmp = out.with_suffix(".tmp")
        with wave.open(str(tmp), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(pcm.tobytes())
        tmp.replace(out)
    return {"path": str(out), "mode": mode, "positions": positions, "sample_rate": sr, "events": len(events)}
