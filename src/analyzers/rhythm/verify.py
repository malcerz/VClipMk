"""Independent verification of beat-tracker output.

Different estimators are reported side by side and are never forced to
agree. Each disagreement is explained from the measured intervals.
"""
import numpy as np


def _bpm(x):
    return float(60.0 / x) if x and x > 0 else None


def verify(beat, dsp, duration, segments=None):
    beats = np.asarray((beat or {}).get("beats") or [], dtype=float)
    downs = np.asarray((beat or {}).get("downbeats") or [], dtype=float)
    out = {"source": "Beat This! + Librosa (weryfikacja)", "beat_count": int(len(beats)),
           "downbeat_count": int(len(downs)), "duration_seconds": duration}
    if len(beats) < 4:
        out["status"] = "insufficient_beats"
        return out
    ibi = np.diff(beats)
    med, mean = float(np.median(ibi)), float(np.mean(ibi))
    span = float(beats[-1] - beats[0])
    out["intervals"] = {
        "median_seconds": round(med, 4), "mean_seconds": round(mean, 4),
        "std_seconds": round(float(np.std(ibi)), 4), "min_seconds": round(float(ibi.min()), 4),
        "max_seconds": round(float(ibi.max()), 4),
        "p05_seconds": round(float(np.percentile(ibi, 5)), 4), "p95_seconds": round(float(np.percentile(ibi, 95)), 4),
        "resolution_note": "Beat This! zwraca czasy w siatce 20 ms (50 klatek/s); pojedynczy odstęp ma niepewność ±20 ms.",
    }
    out["bpm"] = {
        "from_median_interval": round(_bpm(med), 2),
        "from_mean_interval": round(_bpm(mean), 2),
        "from_beat_count_over_span": round(60 * (len(beats) - 1) / span, 2) if span > 0 else None,
        "from_beat_count_over_duration": round(60 * len(beats) / duration, 2) if duration else None,
        "beat_this_reported": (beat or {}).get("bpm"),
        "librosa_beat_track": dsp.get("bpm_alternative"),
    }
    # Classify intervals relative to the dominant (median) period.
    ratio = ibi / med
    half = (ratio > 0.35) & (ratio < 0.65)
    double = (ratio > 1.6) & (ratio < 2.4)
    longer = ratio >= 2.4
    regular = (ratio >= 0.8) & (ratio <= 1.25)
    out["interval_classes"] = {
        "regular_0_8_to_1_25x": int(regular.sum()), "half_period_0_35_to_0_65x": int(half.sum()),
        "double_period_1_6_to_2_4x": int(double.sum()), "longer_gaps_over_2_4x": int(longer.sum()),
        "other": int(len(ibi) - regular.sum() - half.sum() - double.sum() - longer.sum()),
    }
    # Runs of half-period intervals = double-time passages (or double detections).
    runs, i = [], 0
    while i < len(ibi):
        if half[i]:
            j = i
            while j + 1 < len(ibi) and half[j + 1]:
                j += 1
            runs.append({"start": round(float(beats[i]), 3), "end": round(float(beats[j + 1]), 3),
                         "intervals": int(j - i + 1), "bpm_in_run": round(_bpm(float(np.median(ibi[i:j + 1]))), 1)})
            i = j + 1
        else:
            i += 1
    out["double_time_runs"] = runs
    isolated = [r for r in runs if r["intervals"] <= 2]
    sustained = [r for r in runs if r["intervals"] > 2]
    gaps = [{"after_beat_at": round(float(beats[k]), 3), "gap_seconds": round(float(ibi[k]), 3),
             "estimated_missing_beats": int(round(ibi[k] / med)) - 1}
            for k in np.where(ratio >= 1.6)[0]]
    out["possible_extra_detections"] = isolated
    out["possible_missed_detections"] = gaps
    # Local tempo: 8-beat sliding window.
    local = []
    for k in range(0, len(ibi) - 7, 4):
        w = ibi[k:k + 8]
        local.append({"time": round(float(beats[k]), 3), "bpm_median_8": round(_bpm(float(np.median(w))), 1),
                      "bpm_mean_8": round(_bpm(float(np.mean(w))), 1)})
    out["local_bpm_8_beat_windows"] = local
    lm = np.array([x["bpm_median_8"] for x in local]) if local else np.array([])
    out["local_bpm_summary"] = ({"min": float(lm.min()), "max": float(lm.max()), "p10": float(np.percentile(lm, 10)),
                                 "p90": float(np.percentile(lm, 90))} if len(lm) else None)
    # Tempo octave check: the median period vs half/double alternatives scored
    # against Librosa's onset envelope autocorrelation.
    onset = np.asarray(dsp.get("onset_strength") or [], dtype=float)
    t = np.asarray(dsp.get("time_axis") or [], dtype=float)
    octave = {}
    if len(onset) > 100 and len(t) > 1:
        fps = 1.0 / float(t[1] - t[0])
        x = onset - onset.mean()
        ac = np.correlate(x, x, mode="full")[len(x) - 1:]
        ac = ac / (ac[0] + 1e-12)
        for name, period in (("half_time", med * 2), ("detected", med), ("double_time", med / 2)):
            lag = int(round(period * fps))
            octave[name] = {"bpm": round(_bpm(period), 1),
                            "onset_autocorrelation": round(float(ac[lag]), 3) if 0 < lag < len(ac) else None}
    out["tempo_octave_check"] = octave
    # Beat vs onset agreement.
    try:
        import librosa
        sr_hop = float(t[1] - t[0]) if len(t) > 1 else 512 / 22050
        on_times = librosa.onset.onset_detect(onset_envelope=onset, sr=int(round(512 / sr_hop)), hop_length=512,
                                              units="time") if len(onset) else np.array([])
    except Exception:
        on_times = np.array([])
    if len(on_times):
        d = np.array([on_times[np.argmin(np.abs(on_times - b))] - b for b in beats])
        ad = np.abs(d)
        out["onset_agreement"] = {
            "librosa_onsets": int(len(on_times)),
            "median_abs_offset_ms": round(1000 * float(np.median(ad)), 1),
            "median_signed_offset_ms": round(1000 * float(np.median(d)), 1),
            "within_30ms_share": round(float(np.mean(ad <= .03)), 3),
            "within_50ms_share": round(float(np.mean(ad <= .05)), 3),
            "within_70ms_share": round(float(np.mean(ad <= .07)), 3),
            "note": "Librosa onset (hop 512 @ 22,05 kHz = 23,2 ms) i Beat This! (20 ms) mają różną rozdzielczość; pojedyncze odchylenia ±25 ms są w granicach siatek.",
        }
    # Meter from downbeats.
    if len(downs) > 2:
        idx = np.array([int(np.argmin(np.abs(beats - d))) for d in downs])
        sp = np.diff(idx)
        vals, counts = np.unique(sp, return_counts=True)
        out["beats_per_bar_histogram"] = {str(int(v)): int(c) for v, c in zip(vals, counts)}
    # Explanation of the difference between estimators.
    notes = []
    b = out["bpm"]
    if abs(b["from_mean_interval"] - b["from_median_interval"]) > 2:
        notes.append(
            f"Średnia odstępów daje {b['from_mean_interval']:.1f} BPM, a mediana {b['from_median_interval']:.1f} BPM. "
            f"Różnicę tworzy {out['interval_classes']['half_period_0_35_to_0_65x']} odstępów o długości ok. połowy okresu "
            f"(fragmenty w podwójnym tempie lub podwójne detekcje) i {len(gaps)} dłuższych przerw. Mediana jest odporna na te odstępy, średnia nie.")
    if sustained:
        notes.append(f"{len(sustained)} ciągłych odcinków z odstępami o połowie okresu (łącznie "
                     f"{sum(r['intervals'] for r in sustained)} odstępów) wskazuje na fragmenty grane w podwójnym tempie "
                     "albo na zmianę poziomu metrycznego trackera; nie są to pojedyncze błędne detekcje.")
    if isolated:
        notes.append(f"{len(isolated)} izolowanych krótkich odstępów może oznaczać dodatkowe detekcje.")
    lib = b.get("librosa_beat_track")
    if lib:
        r = lib / b["from_median_interval"]
        rel = "zgodne" if abs(r - 1) < .04 else "w relacji double-time" if abs(r - 2) < .08 else "w relacji half-time" if abs(r - .5) < .04 else f"w stosunku {r:.2f}"
        notes.append(f"Librosa beat_track: {lib:.1f} BPM — {rel} z medianą Beat This!. Librosa używa jednego globalnego tempa z autokorelacji, bez modelu downbeatów.")
    out["explanation_pl"] = notes
    out["status"] = "verified"
    return out
