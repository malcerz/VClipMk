"""Audio helpers shared by the lyrics worker (separate venv) and the GUI.

Decoding always goes through FFmpeg, like P1, so every timestamp refers to
the start of the original file as FFmpeg decodes it (the same timeline as
P1 beats and the GUI player)."""
import subprocess

import numpy as np

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def decode(path, sr=16000, channels=1):
    from src.process_utils import silent_run
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-f", "f32le", "-acodec", "pcm_f32le",
           "-ac", str(channels), "-ar", str(sr), "-"]
    out = silent_run(cmd, capture_output=True, check=True, log_module="lyrics").stdout
    y = np.frombuffer(out, dtype=np.float32)
    return y.reshape(-1, channels).T.copy() if channels > 1 else y.copy()


def rms_envelope(y, sr, hop_s=0.05):
    hop = max(1, int(sr * hop_s))
    n = len(y) // hop
    if n == 0:
        return np.zeros(0), hop_s
    frames = y[: n * hop].reshape(n, hop)
    return np.sqrt((frames ** 2).mean(axis=1) + 1e-12), hop_s


def vocal_activity(vocals_mono, sr, min_instrumental=3.0):
    """Regions with (almost) no separated vocal energy. Thresholds are
    relative to the track's own vocal level (p90), so they are heuristic."""
    env, hop = rms_envelope(vocals_mono, sr)
    if len(env) == 0:
        return {"envelope_hop_seconds": hop, "instrumental_regions": [], "active_ratio": 0.0, "threshold_rms": None}
    p90 = float(np.percentile(env, 90))
    thr = max(1e-4, 0.08 * p90)
    active = env > thr
    # smooth: fill gaps shorter than 0.4 s
    gap = int(0.4 / hop)
    idx = np.flatnonzero(active)
    for a, b in zip(idx[:-1], idx[1:]):
        if 1 < b - a <= gap:
            active[a:b] = True
    regions, start = [], None
    for i, v in enumerate(np.append(active, True)):
        if not v and start is None:
            start = i
        elif v and start is not None:
            if (i - start) * hop >= min_instrumental:
                regions.append({"start": round(start * hop, 3), "end": round(min(i, len(env)) * hop, 3)})
            start = None
    return {"envelope_hop_seconds": hop, "threshold_rms": thr, "vocal_p90_rms": p90,
            "active_ratio": round(float(active.mean()), 3), "instrumental_regions": regions,
            "envelope": env.astype(np.float32)}


def voice_character(vocals_mono, sr, start, end):
    """Heuristic descriptors of the vocal in [start, end): shouted (high
    spectral flatness + high level), spoken (weak harmonicity), level. Not a
    classifier; values are reported with the thresholds used."""
    a, b = int(start * sr), int(end * sr)
    seg = vocals_mono[a:b]
    if len(seg) < sr * 0.2:
        return None
    n = 1024
    frames = np.lib.stride_tricks.sliding_window_view(seg, n)[:: n // 2]
    if len(frames) == 0:
        return None
    spec = np.abs(np.fft.rfft(frames * np.hanning(n), axis=1)) + 1e-9
    flat = np.exp(np.log(spec).mean(axis=1)) / spec.mean(axis=1)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    loud = rms > np.percentile(rms, 50)
    flat_loud = float(np.median(flat[loud])) if loud.any() else float(np.median(flat))
    # harmonicity: normalised autocorrelation peak in the 80-500 Hz pitch range
    lag_lo, lag_hi = int(sr / 500), int(sr / 80)
    harm = []
    for f in frames[loud][:200]:
        f = f - f.mean()
        ac = np.correlate(f, f, mode="full")[n - 1:]
        if ac[0] <= 0:
            continue
        harm.append(float(ac[lag_lo:lag_hi].max() / ac[0]))
    h = float(np.median(harm)) if harm else 0.0
    return {"spectral_flatness_loud": round(flat_loud, 4), "harmonicity": round(h, 3),
            "rms": round(float(rms.mean()), 5),
            "shouted_heuristic": bool(flat_loud > 0.08 and h < 0.55),
            "spoken_heuristic": bool(h < 0.35),
            "thresholds": {"shouted": "flatness > 0.08 and harmonicity < 0.55", "spoken": "harmonicity < 0.35"}}
