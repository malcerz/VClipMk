"""Edit-point candidates for a future music video. Detection only: no
editing decision or quality judgement is implied."""
import numpy as np

KINDS = ("beat", "downbeat", "strong_accent", "segment_boundary", "dynamic_change", "character_change")


def _segment_id(t, segments):
    for s in segments:
        if s["start"] <= t < s["end"]:
            return s["id"]
    return segments[-1]["id"] if segments and t >= segments[-1]["start"] else None


def _peaks(curve, times, min_distance_s, threshold):
    if len(curve) < 3:
        return []
    from scipy.signal import find_peaks
    step = float(times[1] - times[0]) if len(times) > 1 else 1.0
    idx, _ = find_peaks(curve, height=threshold, distance=max(1, int(min_distance_s / step)))
    return [(float(times[i]), float(curve[i])) for i in idx]


def _smooth(x, n):
    if n <= 1 or len(x) < n:
        return x
    k = np.ones(n) / n
    return np.convolve(x, k, mode="same")


def build(dsp, beat, segments, mel_features=None):
    t = np.asarray(dsp.get("time_axis") or [], dtype=float)
    rms = np.asarray(dsp.get("rms") or [], dtype=float)
    onset = np.asarray(dsp.get("onset_strength") or [], dtype=float)
    fps = 1.0 / float(t[1] - t[0]) if len(t) > 1 else 43.07
    onset_ref = float(np.percentile(onset, 99)) if len(onset) else 1.0
    items = []

    def add(time, kind, strength, source):
        items.append({"time": round(float(time), 3), "kind": kind,
                      "relative_strength": round(float(np.clip(strength, 0, 1)), 3),
                      "source": source, "segment_id": _segment_id(time, segments)})

    def onset_at(x):
        if not len(onset):
            return 0.0
        i = int(round(x * fps))
        lo, hi = max(0, i - 2), min(len(onset), i + 3)
        return float(onset[lo:hi].max()) / onset_ref if hi > lo else 0.0

    for b in (beat or {}).get("beats") or []:
        add(b, "beat", onset_at(b), "Beat This! (siła: obwiednia onset Librosa)")
    for d in (beat or {}).get("downbeats") or []:
        add(d, "downbeat", max(.5, onset_at(d)), "Beat This! (siła: obwiednia onset Librosa, min. 0,5)")
    for a in dsp.get("strong_accents") or []:
        s = a["strength"] / onset_ref
        if s >= .45:
            add(a["time"], "strong_accent", s, "Librosa onset peak")
    for s in segments[1:]:
        add(s["start"], "segment_boundary", 1.0, s.get("type_source", "SongFormer"))
    if len(rms) > 10:
        db = 20 * np.log10(np.maximum(_smooth(rms, int(fps * .5)), 1e-6))
        lag = int(fps * 1.0)
        diff = np.zeros_like(db)
        diff[lag:] = db[lag:] - db[:-lag]
        mag = np.abs(diff)
        for time, val in _peaks(mag, t, 2.0, 6.0):
            i = int(round(time * fps))
            add(time - 0.5, "dynamic_change", min(1.0, val / 18.0),
                f"Librosa RMS: zmiana {'+' if diff[min(i, len(diff)-1)] > 0 else '−'}{val:.1f} dB/1 s")
    if mel_features is not None and len(mel_features) > 0:
        # Spectral novelty (character change): cosine distance between the
        # mean log-mel spectra of the 2 s before and after each frame.
        X = np.asarray(mel_features, dtype=float)  # (bands, frames)
        X = X - X.mean(axis=1, keepdims=True)
        w = int(fps * 2)
        nov = np.zeros(X.shape[1])
        cs = np.cumsum(np.pad(X, ((0, 0), (1, 0))), axis=1)
        for i in range(w, X.shape[1] - w):
            a = (cs[:, i] - cs[:, i - w]) / w
            b = (cs[:, i + w] - cs[:, i]) / w
            nov[i] = 1 - float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
        if nov.max() > 0:
            thr = float(np.percentile(nov[nov > 0], 97))
            peaks = _peaks(nov, t[:len(nov)], 4.0, thr)
            top = max((v for _, v in peaks), default=1.0)
            for time, val in peaks:
                add(time, "character_change", val / top, "Librosa: nowość widma mel (okna 2 s)")
    items.sort(key=lambda c: (c["time"], KINDS.index(c["kind"])))
    counts = {k: sum(1 for c in items if c["kind"] == k) for k in KINDS}
    return {"items": items, "counts": counts, "schema": ["time", "kind", "relative_strength", "source", "segment_id"],
            "description": "Kandydaci na punkty cięcia przyszłego teledysku. Wykrycie zdarzenia muzycznego, nie decyzja montażowa."}
