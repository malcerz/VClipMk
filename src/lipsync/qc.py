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
) -> dict[str, Any]:
    warnings: list[str] = []
    errors: list[str] = []

    det_rate = detected_frames / max(1, total_frames)
    if det_rate < 0.65:
        errors.append(f"Niska wykrywalność twarzy wokalisty ({det_rate * 100:.0f}% klatek).")
    elif det_rate < 0.90:
        warnings.append(f"Twarz wokalisty wykryta tylko w {det_rate * 100:.0f}% klatek (część klatek bez Lip-Sync).")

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

    passed = len(errors) == 0
    needs_manual = (not passed) or len(warnings) > 0
    return {
        "pass": passed,
        "needs_manual_review": needs_manual,
        "face_detection_rate": round(det_rate, 4),
        "detected_frames": int(detected_frames),
        "total_frames": int(total_frames),
        "multi_face_frames": int(multi_face_frames),
        "identity_ambiguous_frames": int(identity_ambiguous_frames),
        "tracking_mean_jump": round(mean_jump, 4),
        "tracking_max_jump": round(max_jump, 4),
        "av_delta_ms": round(av_delta_ms, 2),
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
