"""VClipMk 1.0.11: Quality Control for Lip-Sync outputs (section 10).

Never declares lip-sync valid merely because inference exited 0. Checks:
- Face detection rate & tracking stability across frames.
- Multi-face isolation (no other people animated).
- Audio-video duration alignment.
- Vocalist identity preservation (before/after face similarity).
- Blend seam / mouth region artifacts.
- Closed-mouth behavior during vocal silence intervals.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np


def _box_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    if inter <= 0:
        return 0.0
    aa = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    ab = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / float(aa + ab - inter)


def interpolate_short_gaps(
    bboxes: list[tuple[int, int, int, int] | None],
    multi_face_flags: list[bool],
    max_gap: int = 6,
) -> tuple[list[tuple[int, int, int, int] | None], list[int]]:
    """Interpolate ONLY brief undetected gaps (<= max_gap frames) between matching detections.

    Never bridges long occlusions (> max_gap frames), multi-face ambiguity, or large spatial jumps (person switch).
    """
    out = list(bboxes)
    interp_indices: list[int] = []
    n = len(out)
    i = 0
    while i < n:
        if out[i] is not None:
            i += 1
            continue
        j = i
        while j < n and out[j] is None:
            j += 1
        gap_len = j - i
        if 0 < gap_len <= max_gap and i > 0 and j < n:
            if not any(multi_face_flags[i:j]):
                b0 = out[i - 1]
                b1 = out[j]
                assert b0 is not None and b1 is not None
                iou = _box_iou(b0, b1)
                cx0, cy0 = (b0[0] + b0[2]) * 0.5, (b0[1] + b0[3]) * 0.5
                cx1, cy1 = (b1[0] + b1[2]) * 0.5, (b1[1] + b1[3]) * 0.5
                sz0 = max(16.0, float(max(b0[2] - b0[0], b0[3] - b0[1])))
                sz1 = max(16.0, float(max(b1[2] - b1[0], b1[3] - b1[1])))
                shift = math.hypot(cx1 - cx0, cy1 - cy0) / sz0
                scale_ratio = sz1 / sz0
                if (iou >= 0.25 or shift <= 0.30) and 0.7 <= scale_ratio <= 1.4:
                    for k in range(gap_len):
                        t = float(k + 1) / float(gap_len + 1)
                        out[i + k] = tuple(int(round((1.0 - t) * a + t * b)) for a, b in zip(b0, b1))
                        interp_indices.append(i + k)
        i = j
    return out, interp_indices


def evaluate_lipsync_qc(
    *,
    total_frames: int,
    detected_frames: int,
    bboxes: list[tuple[int, int, int, int] | None],
    multi_face_frames: int,
    identity_scores: list[float],
    after_identity_scores: list[float],
    seam_deltas: list[float],
    mouth_motion_active: list[float],
    mouth_motion_silent: list[float],
    video_duration_s: float,
    audio_duration_s: float,
    identity_ambiguous_frames: int = 0,
    interpolated_frames: int = 0,
    source_frame_range: list[int] | tuple[int, int] | None = None,
    frame_rms: list[float] | None = None,
    mouth_open_energy: list[float] | None = None,
    fps: float = 24.0,
) -> dict[str, Any]:
    warnings: list[str] = []
    errors: list[str] = []

    det_rate = detected_frames / max(1, total_frames)
    if det_rate < 0.65:
        errors.append(f"Niska wykrywalność twarzy wokalisty ({det_rate * 100:.0f}% klatek).")
    elif det_rate < 0.90:
        warnings.append(f"Twarz wokalisty wykryta tylko w {det_rate * 100:.0f}% klatek (część klatek bez Lip-Sync).")

    # Used-range coverage & snap-back transitions
    r0, r1 = 0, total_frames
    if source_frame_range and len(source_frame_range) >= 2:
        r0 = max(0, int(source_frame_range[0]))
        r1 = min(total_frames, max(r0 + 1, int(source_frame_range[1])))
    used_slice = bboxes[r0:r1]
    used_total = len(used_slice)
    used_missed = [r0 + idx for idx, b in enumerate(used_slice) if b is None]
    used_det_rate = (used_total - len(used_missed)) / max(1, used_total)
    snap_transitions = sum(
        1 for idx in range(r0 + 1, r1) if (bboxes[idx] is None) != (bboxes[idx - 1] is None)
    )
    if used_missed and (used_det_rate < 0.95 or snap_transitions >= 2 or source_frame_range is not None):
        warnings.append(
            f"W wykorzystanym fragmencie [{r0}..{r1}) brakuje detekcji w {len(used_missed)}/{used_total} klatek "
            f"(możliwe powroty do bazowego wyglądu ust, przeskoki={snap_transitions})."
        )

    # Tracking stability: normalized frame-to-frame center jump
    jumps = []
    prev = None
    for b in bboxes:
        if b is None:
            prev = None
            continue
        if prev is not None:
            cx0, cy0 = (prev[0] + prev[2]) * 0.5, (prev[1] + prev[3]) * 0.5
            cx1, cy1 = (b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5
            sz = max(16.0, float(max(b[2] - b[0], b[3] - b[1])))
            jumps.append(math.hypot(cx1 - cx0, cy1 - cy0) / sz)
        prev = b
    max_jump = float(max(jumps)) if jumps else 0.0
    mean_jump = float(np.mean(jumps)) if jumps else 0.0
    if max_jump > 0.35:
        warnings.append(f"Niestabilne śledzenie twarzy (maks. skok {max_jump * 100:.0f}% szerokości twarzy).")

    # Multi-face ambiguity
    if identity_ambiguous_frames > max(2, int(0.1 * total_frames)):
        warnings.append(
            f"W {identity_ambiguous_frames} klatkach z wieloma twarzami nie potwierdzono jednoznacznie tożsamości wokalisty."
        )

    # Duration / A-V sync delta
    av_delta_ms = abs(float(video_duration_s) - float(audio_duration_s)) * 1000.0
    if av_delta_ms > 120.0:
        errors.append(f"Rozbieżność długości wideo i audio ({av_delta_ms:.0f} ms).")
    elif av_delta_ms > 50.0:
        warnings.append(f"Lekka różnica długości wideo i audio ({av_delta_ms:.0f} ms).")

    # Identity preservation before vs after
    id_mean = float(np.mean(identity_scores)) if identity_scores else None
    after_id_mean = float(np.mean(after_identity_scores)) if after_identity_scores else None
    if after_id_mean is not None and after_id_mean < 0.72:
        warnings.append(f"Obniżone podobieństwo twarzy po Lip-Sync ({after_id_mean:.2f}) — sprawdź tożsamość wokalisty.")

    # Blend seam artifacts
    seam_p95 = float(np.percentile(seam_deltas, 95)) if seam_deltas else 0.0
    if seam_p95 > 28.0:
        warnings.append(f"Możliwe artefakty na krawędzi maski ust/szczęki (delta={seam_p95:.1f}).")

    # Closed mouth during vocal silence
    silent_ratio = None
    if mouth_motion_silent and mouth_motion_active:
        m_act = max(1e-4, float(np.mean(mouth_motion_active)))
        m_sil = float(np.mean(mouth_motion_silent))
        silent_ratio = round(m_sil / m_act, 3)
        if silent_ratio > 0.85 and m_sil > 4.0:
            warnings.append("Wykryto ruch ust podczas przerw wokalnych — zalecana ręczna ocena.")

    # Audio-to-lip envelope cross-correlation across lags -200..+200 ms (auxiliary diagnostic only)
    corr_0ms = None
    corr_peak = None
    best_lag_ms = None
    if frame_rms and mouth_open_energy and len(frame_rms) == len(mouth_open_energy) and len(frame_rms) >= 12:
        vr = np.asarray(frame_rms[r0:r1], dtype=np.float32)
        mo = np.asarray(mouth_open_energy[r0:r1], dtype=np.float32)
        if vr.std() > 1e-5 and mo.std() > 1e-5:
            vrn = (vr - vr.mean()) / vr.std()
            mon = (mo - mo.mean()) / mo.std()
            max_lag = min(5, max(1, len(vrn) // 4))
            lag_corrs = {}
            for lag in range(-max_lag, max_lag + 1):
                if lag < 0:
                    c_val = float(np.mean(vrn[-lag:] * mon[: len(vrn) + lag]))
                elif lag > 0:
                    c_val = float(np.mean(vrn[: len(vrn) - lag] * mon[lag:]))
                else:
                    c_val = float(np.mean(vrn * mon))
                lag_corrs[lag] = c_val
            corr_0ms = round(lag_corrs[0], 4)
            best_lag = max(lag_corrs, key=lambda k: lag_corrs[k])
            corr_peak = round(lag_corrs[best_lag], 4)
            best_lag_ms = round(best_lag * (1000.0 / max(1.0, fps)), 1)

    passed = len(errors) == 0
    needs_manual = (not passed) or len(warnings) > 0
    return {
        "pass": passed,
        "needs_manual_review": needs_manual,
        "face_detection_rate": round(det_rate, 4),
        "detected_frames": int(detected_frames),
        "total_frames": int(total_frames),
        "interpolated_frames": int(interpolated_frames),
        "used_frame_range": [r0, r1],
        "used_detection_rate": round(used_det_rate, 4),
        "used_missed_frames": len(used_missed),
        "snap_transitions": int(snap_transitions),
        "multi_face_frames": int(multi_face_frames),
        "identity_ambiguous_frames": int(identity_ambiguous_frames),
        "tracking_mean_jump": round(mean_jump, 4),
        "tracking_max_jump": round(max_jump, 4),
        "av_delta_ms": round(av_delta_ms, 2),
        "mouth_audio_corr_0ms": corr_0ms,
        "mouth_audio_peak_corr": corr_peak,
        "estimated_av_offset_ms": best_lag_ms,
        "video_duration_s": round(float(video_duration_s), 4),
        "audio_duration_s": round(float(audio_duration_s), 4),
        "identity_similarity_mean": round(id_mean, 4) if id_mean is not None else None,
        "after_identity_similarity_mean": round(after_id_mean, 4) if after_id_mean is not None else None,
        "seam_delta_p95": round(seam_p95, 2),
        "silent_mouth_motion_ratio": silent_ratio,
        "warnings_pl": warnings,
        "errors_pl": errors,
        "note_pl": "Ocena automatyczna jest pomocnicza — końcową jakość synchronizacji śpiewu weryfikuje użytkownik.",
    }


# --------------------------------------------------------------------------- 1.0.14 mouth animation verdict
LIPSYNC_STATUS_PL = {
    "inference_done": "Inferencja zakończona (animacja ust niezweryfikowana)",
    "mouth_animation_detected": "Animacja ust wykryta",
    "manual_review": "Synchronizacja wymaga ręcznej oceny",
    "sync_error": "Błąd synchronizacji",
}

# Calibrated on the 1.0.14 test project (448x832 LTX, faces 70-220 px): inner-mouth area share of the face crop.
OPEN_AREA_THR = 0.0025
MIN_MODIFIED_SHARE = 0.50
MIN_OPEN_ACTIVE_SHARE = 0.25
MIN_OPEN_H_MOTION = 0.006


def _longest_gap(bboxes: list, r0: int, r1: int) -> int:
    best = cur = 0
    for i in range(r0, min(r1, len(bboxes))):
        if bboxes[i] is None:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def evaluate_mouth_animation(
    *,
    series: dict,
    frame_rms: list[float],
    bboxes: list,
    source_frame_range: list[int] | tuple[int, int] | None = None,
    fps: float = 24.0,
) -> dict[str, Any]:
    """Verdict from REAL mouth geometry (BiSeNet inner-mouth area / opening) of the output vs the base clip.

    ``inference finished`` is never enough: a clip whose lips stay closed or static while the vocal is active,
    or whose mouth area did not actually change, is a synchronization error and must not be auto-accepted."""
    n = min(len(series.get("out_open") or []), len(frame_rms))
    r0, r1 = 0, n
    if source_frame_range and len(source_frame_range) >= 2:
        r0 = max(0, min(n, int(source_frame_range[0])))
        r1 = max(r0 + 1, min(n, int(source_frame_range[1])))
    rms = np.asarray(frame_rms[:n], dtype=np.float32)
    used = list(range(r0, r1))
    p90 = float(np.percentile(rms[r0:r1], 90)) if r1 > r0 else 0.0
    active = [i for i in used if p90 > 1e-4 and rms[i] >= 0.25 * p90]
    silent = [i for i in used if p90 > 1e-4 and rms[i] < 0.08 * p90]

    oo, bo = series.get("out_open") or [], series.get("base_open") or []
    oh = series.get("out_open_h") or []
    md, bd = series.get("mouth_diff") or [], series.get("bg_diff") or []

    def _vals(arr, idx):
        return [float(arr[i]) for i in idx if i < len(arr) and arr[i] is not None]

    modified = [i for i in used if i < len(md) and md[i] is not None and md[i] > max(3.0, 2.5 * float(bd[i] or 0.0))]
    modified_share = len(modified) / max(1, len(used))
    out_act, base_act = _vals(oo, active), _vals(bo, active)
    open_active_share = float(np.mean([v > OPEN_AREA_THR for v in out_act])) if out_act else 0.0
    base_open_active_share = float(np.mean([v > OPEN_AREA_THR for v in base_act])) if base_act else 0.0
    # frame-to-frame change of the vertical opening during consecutive active-vocal frames
    act_set = set(active)
    dh = [abs(float(oh[i]) - float(oh[i - 1])) for i in active
          if i - 1 in act_set and i < len(oh) and oh[i] is not None and oh[i - 1] is not None]
    motion_active = float(np.mean(dh)) if dh else 0.0
    open_h_std_active = float(np.std(_vals(oh, active))) if active else 0.0
    out_sil = _vals(oo, silent)

    # envelope correlation with lag search (+-200 ms)
    corr0 = peak = lag_ms = None
    pairs_idx = [i for i in used if i < len(oo) and oo[i] is not None]
    if len(pairs_idx) >= 12:
        a = rms[pairs_idx]
        o = np.asarray([oo[i] for i in pairs_idx], dtype=np.float32)
        if a.std() > 1e-6 and o.std() > 1e-6:
            a = (a - a.mean()) / a.std()
            o = (o - o.mean()) / o.std()
            ml = min(max(1, int(round(0.2 * fps))), len(a) // 4)
            cs = {}
            for lag in range(-ml, ml + 1):
                if lag < 0:
                    cs[lag] = float(np.mean(a[-lag:] * o[:len(a) + lag]))
                elif lag > 0:
                    cs[lag] = float(np.mean(a[:len(a) - lag] * o[lag:]))
                else:
                    cs[lag] = float(np.mean(a * o))
            corr0 = round(cs[0], 3)
            bl = max(cs, key=lambda k: cs[k])
            peak, lag_ms = round(cs[bl], 3), round(bl * 1000.0 / max(1.0, fps), 1)

    gap = _longest_gap(bboxes, r0, r1)
    det_used = sum(1 for i in used if i < len(bboxes) and bboxes[i] is not None) / max(1, len(used))
    reasons: list[str] = []
    errors: list[str] = []
    if det_used < 0.8:
        errors.append(f"Twarz wokalistki śledzona tylko w {det_used * 100:.0f}% wykorzystanych klatek.")
    if modified_share < MIN_MODIFIED_SHARE:
        errors.append(f"Obszar ust faktycznie zmieniony tylko w {modified_share * 100:.0f}% klatek — "
                      "wynik jest praktycznie przekodowaniem klipu bazowego.")
    if len(active) >= 12 and open_active_share < MIN_OPEN_ACTIVE_SHARE:
        errors.append(f"Podczas aktywnego wokalu usta są otwarte tylko w {open_active_share * 100:.0f}% klatek "
                      f"(klip bazowy: {base_open_active_share * 100:.0f}%) — usta pozostają zamknięte w trakcie śpiewu.")
    if len(active) >= 12 and motion_active < MIN_OPEN_H_MOTION:
        errors.append(f"Usta praktycznie nieruchome podczas śpiewu (ruch {motion_active:.4f} < {MIN_OPEN_H_MOTION}).")
    if MIN_MODIFIED_SHARE <= modified_share < 0.8:
        reasons.append(f"MuseTalk zmienił usta tylko w {modified_share * 100:.0f}% wykorzystanych klatek.")
    if gap > round(0.5 * fps):
        reasons.append(f"Najdłuższa przerwa w śledzeniu twarzy: {gap} kl. ({gap / fps:.2f} s).")
    if peak is None or peak < 0.2:
        reasons.append("Brak wyraźnej korelacji otwarcia ust z obwiednią wokalu — synchronizację oceń ręcznie.")
    if base_act and out_act and np.mean(out_act) < 0.6 * np.mean(base_act):
        reasons.append(f"Usta po Lip-Sync otwierają się słabiej niż w klipie bazowym "
                       f"({np.mean(out_act):.4f} vs {np.mean(base_act):.4f}).")

    if errors:
        status = "sync_error"
    elif reasons:
        status = "manual_review"
    else:
        status = "mouth_animation_detected"
    return {
        "lipsync_status": status,
        "lipsync_status_pl": LIPSYNC_STATUS_PL[status],
        "inference_completed": True,
        "auto_accept": status == "mouth_animation_detected",
        "used_frame_range": [r0, r1],
        "active_vocal_frames": len(active),
        "silent_frames": len(silent),
        "modified_frames": len(modified),
        "modified_share": round(modified_share, 3),
        "mouth_open_active_share": round(open_active_share, 3),
        "base_mouth_open_active_share": round(base_open_active_share, 3),
        "mouth_open_area_active_mean": round(float(np.mean(out_act)), 5) if out_act else None,
        "base_mouth_open_area_active_mean": round(float(np.mean(base_act)), 5) if base_act else None,
        "mouth_open_area_silent_mean": round(float(np.mean(out_sil)), 5) if out_sil else None,
        "mouth_motion_active": round(motion_active, 5),
        "mouth_open_h_std_active": round(open_h_std_active, 5),
        "envelope_corr_0ms": corr0,
        "envelope_corr_peak": peak,
        "envelope_best_lag_ms": lag_ms,
        "longest_tracking_gap_frames": int(gap),
        "longest_tracking_gap_s": round(gap / max(1.0, fps), 3),
        "used_detection_rate": round(det_used, 4),
        "animation_errors_pl": errors,
        "animation_notes_pl": reasons,
    }


def merge_animation_verdict(qc: dict, anim: dict) -> dict:
    """Fold the animation verdict into the legacy QC dict: ``pass`` now requires visible mouth animation."""
    out = dict(qc)
    out["animation"] = anim
    out["lipsync_status"] = anim["lipsync_status"]
    out["lipsync_status_pl"] = anim.get("lipsync_status_pl") or LIPSYNC_STATUS_PL.get(anim.get("lipsync_status"), "")
    out["inference_completed"] = True
    out["auto_accept"] = bool(anim["auto_accept"] and qc.get("pass"))
    out["errors_pl"] = list(qc.get("errors_pl") or []) + list(anim.get("animation_errors_pl") or [])
    out["warnings_pl"] = list(qc.get("warnings_pl") or []) + list(anim.get("animation_notes_pl") or [])
    out["pass"] = bool(qc.get("pass")) and anim["lipsync_status"] != "sync_error"
    out["needs_manual_review"] = not out["auto_accept"]
    return out
