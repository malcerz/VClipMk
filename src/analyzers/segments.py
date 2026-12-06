"""Per-segment measured characteristics (DSP + beat tracker).

Everything here is computed from audio analysis results; nothing is inferred
from segment names. Music Flamingo answers are merged in later and kept
under a separate key.
"""
import numpy as np

MIN_INFERENCE_SECONDS = 10.0   # shorter segments get symmetric context
SILENT_RELATIVE_RMS = 0.05     # mean RMS below 5 % of the track's p95 RMS


def inference_window(start, end, duration, min_seconds=MIN_INFERENCE_SECONDS):
    """Audio range sent to Music Flamingo for a segment. Short segments are
    padded symmetrically (clamped to the track) and the padding is recorded."""
    length = end - start
    if length >= min_seconds:
        a, b = max(0.0, start), min(duration, end)
    else:
        target = min(min_seconds, duration)
        pad = (target - length) / 2
        a, b = start - pad, end + pad
        if a < 0:
            b, a = b - a, 0.0
        if b > duration:
            a, b = max(0.0, a - (b - duration)), duration
    return {"start": round(float(a), 3), "end": round(float(b), 3),
            "segment_start": round(float(start), 3), "segment_end": round(float(end), 3),
            "context_before_seconds": round(float(max(0.0, start - a)), 3),
            "context_after_seconds": round(float(max(0.0, b - end)), 3),
            "context_added": bool(a < start - 1e-6 or b > end + 1e-6)}


def _db(x):
    return 20 * np.log10(np.maximum(x, 1e-6))


def _meter(beats, downbeats):
    if len(beats) < 3 or len(downbeats) < 2:
        return None, "insufficient_downbeats"
    idx = np.array([int(np.argmin(np.abs(beats - d))) for d in downbeats])
    spacing = np.diff(idx)
    spacing = spacing[(spacing >= 2) & (spacing <= 7)]
    if len(spacing) < 1:
        return None, "ambiguous"
    vals, counts = np.unique(spacing, return_counts=True)
    i = int(np.argmax(counts))
    share = counts[i] / len(spacing)
    if share >= .7:
        return int(vals[i]), f"beats_per_bar_from_downbeats ({share:.0%} zgodnych taktów)"
    return None, f"ambiguous ({share:.0%} zgodnych taktów)"


def segment_stats(segments, dsp, beat, duration):
    """Measured per-segment values. ``segments`` are SongFormer sections (or
    manual corrections)."""
    t = np.asarray(dsp.get("time_axis") or [], dtype=float)
    rms = np.asarray(dsp.get("rms") or [], dtype=float)
    onset = np.asarray(dsp.get("onset_strength") or [], dtype=float)
    beats = np.asarray((beat or {}).get("beats") or [], dtype=float)
    downs = np.asarray((beat or {}).get("downbeats") or [], dtype=float)
    accents = (dsp.get("strong_accents") or [])
    ref = float(np.percentile(rms, 95)) if len(rms) else 1.0
    onset_ref = float(np.percentile(onset, 99)) if len(onset) else 1.0
    out = []
    for i, s in enumerate(segments):
        a, b = round(float(s["start"]), 3), round(float(s["end"]), 3)  # same bounds as stored and as GUI edits
        sid = f"S{i + 1:02d}"
        m = (t >= a) & (t < b)
        seg_rms = rms[m[:len(rms)]] if len(rms) else np.array([])
        sb = beats[(beats >= a) & (beats < b)]
        sd = downs[(downs >= a) & (downs < b)]
        ibi = np.diff(sb)
        local_bpm = float(60 / np.median(ibi)) if len(ibi) >= 2 else None
        meter, meter_status = _meter(sb, sd)
        if len(seg_rms):
            mean_e, max_e = float(np.mean(seg_rms)), float(np.max(seg_rms))
            db = _db(seg_rms)
            dyn = float(np.percentile(db, 95) - np.percentile(db, 5))
            half = len(seg_rms) // 2
            first, second = (float(np.mean(seg_rms[:half])), float(np.mean(seg_rms[half:]))) if half else (mean_e, mean_e)
            change_db = float(_db(np.array([second]))[0] - _db(np.array([first]))[0])
        else:
            mean_e = max_e = dyn = change_db = 0.0
        if change_db > 2:
            trend = "rising"
        elif change_db < -2:
            trend = "falling"
        else:
            trend = "stable"
        seg_acc = sorted([x for x in accents if a <= x["time"] < b], key=lambda x: -x["strength"])[:8]
        silent = bool(mean_e < SILENT_RELATIVE_RMS * ref)
        out.append({
            "id": sid, "index": i + 1, "start": round(a, 3), "end": round(b, 3), "duration": round(b - a, 3),
            "type": s.get("label", "unknown"), "type_source": s.get("source", "SongFormer"),
            "local_bpm": round(local_bpm, 2) if local_bpm else None,
            "local_bpm_source": "Beat This! (mediana odstępów w segmencie)" if local_bpm else None,
            "meter": meter, "meter_status": meter_status,
            "beat_count": int(len(sb)), "bar_count": int(len(sd)),
            "energy_mean_rms": round(mean_e, 5), "energy_max_rms": round(max_e, 5),
            "energy_mean_relative": round(mean_e / ref, 3) if ref else None,
            "energy_max_relative": round(max_e / ref, 3) if ref else None,
            "dynamics_range_db": round(dyn, 2),
            "intensity_change_db": round(change_db, 2), "intensity_trend": trend,
            "strong_accents": [{"time": round(x["time"], 3), "relative_strength": round(min(1.0, x["strength"] / onset_ref), 3)}
                               for x in seg_acc],
            "silent": silent,
            "inference_window": inference_window(a, b, duration),
        })
    return out
