"""Production constraints for the future screenplay / clip module (P1
correction before P3).

Separates the *generated clip* length (one AI video clip) from the *editing
shot* length (how long a shot stays on screen in the edit). Beats and
downbeats are cut candidates, not requirements, and the measured rhythm data
is never changed here. Qwen's original recommendations stay untouched in
``creative_suggestions``; this block only records where they conflict with
the constraints.
"""
import re

SCHEMA = "1.0.0"
GENERATED_CLIP_SECONDS = {"min": 4.0, "max": 6.0}
EDITING_PROFILES = {
    "calm": {"label_pl": "spokojny", "shot_seconds": {"min": 3.0, "max": 8.0}},
    "standard": {"label_pl": "standardowy", "shot_seconds": {"min": 2.0, "max": 5.0}},
    "dynamic": {"label_pl": "dynamiczny", "shot_seconds": {"min": 1.0, "max": 3.0}},
}
ACCENT_CUT_MAX_SECONDS = 1.0
_STROBE = re.compile(r"strob|stroboskop|flash|błysk|blysk|migaw|miga(ją|nie|jąc)|flicker|migotan", re.I)


def _suggest_profile(facts, segments):
    bpm = (facts or {}).get("bpm_median_interval")
    energy = [s.get("energy_mean_relative") for s in segments or [] if s.get("energy_mean_relative") is not None]
    e = sum(energy) / len(energy) if energy else None
    if bpm is None:
        return None, "brak BPM"
    if bpm >= 135 or (bpm >= 115 and e is not None and e >= 0.6):
        key = "dynamic"
    elif bpm < 90 and (e is None or e < 0.5):
        key = "calm"
    else:
        key = "standard"
    return key, f"heurystyka: BPM {bpm:.0f}" + (f", średnia energia względna {e:.2f}" if e is not None else "")


def build(creative=None, facts=None, segments=None):
    ct = (creative or {}).get("track") or {}
    flags = []
    shot = ct.get("shot_length_seconds")
    if isinstance(shot, dict) and shot.get("min") is not None:
        if shot["min"] < ACCENT_CUT_MAX_SECONDS:
            flags.append({"field": "creative_suggestions.track.shot_length_seconds", "issue": "sub_second_base_shots",
                          "value": shot, "constraint": f"Cięcia < {ACCENT_CUT_MAX_SECONDS:.0f} s tylko jako akcenty, nie jako tempo bazowe."})
    for key in ("lighting_pl", "lighting_en", "editing_pace_pl", "editing_pace_en", "camera_movement_pl", "camera_movement_en"):
        v = ct.get(key)
        if isinstance(v, str) and _STROBE.search(v):
            flags.append({"field": f"creative_suggestions.track.{key}", "issue": "strobe_or_flash_mentioned",
                          "constraint": "Intensywne błyski / stroboskop nie są rekomendowane automatycznie (ryzyko fotosensytywności)."})
    for sid, seg in ((creative or {}).get("segments") or {}).items():
        for key in ("visual_pl", "visual_en"):
            v = seg.get(key) if isinstance(seg, dict) else None
            if isinstance(v, str) and _STROBE.search(v):
                flags.append({"field": f"creative_suggestions.segments.{sid}.{key}", "issue": "strobe_or_flash_mentioned",
                              "constraint": "Intensywne błyski / stroboskop nie są rekomendowane automatycznie."})
    profile, why = _suggest_profile(facts, segments)
    return {
        "schema": SCHEMA,
        "generated_clip_seconds": {**GENERATED_CLIP_SECONDS,
                                   "note": "Długość jednego generowanego klipu wideo (P3) — niezależna od długości ujęcia w montażu."},
        "editing_profiles": EDITING_PROFILES,
        "suggested_editing_profile": {"value": profile, "basis": why,
                                      "note": "Sugestia heurystyczna; wybór profilu należy do użytkownika."},
        "sub_second_cuts": {"max_seconds": ACCENT_CUT_MAX_SECONDS, "policy": "only_as_accents",
                            "note": "Ujęcia krótsze niż 1 s wyłącznie jako akcenty (np. silny akcent, downbeat kulminacji)."},
        "beats_policy": "Nie każdy beat oznacza zmianę ujęcia. Beaty, downbeaty i cut_candidates są kandydatami, nie wymaganiami; zmierzone dane rytmu pozostają bez zmian.",
        "strobe_policy": {"auto_recommend": False,
                          "note": "Nie rekomenduje się automatycznie intensywnych błysków ani stroboskopu."},
        "qwen_recommendations": "Zachowane bez zmian w creative_suggestions i visual_recommendations; poniższe flagi wskazują konflikty z ograniczeniami.",
        "qwen_conflicts": flags,
    }
