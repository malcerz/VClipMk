"""Production budget profiles and estimates (P3). All values are editable
defaults, not hard limits; time estimates are user assumptions (no video
generator is installed or measured in P3)."""
import math

ASPECTS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1)}
PROFILES = {
    "test": {"label_pl": "Testowy", "max_clips": 10, "clip_seconds": 5.0, "target_shot_seconds": 2.5, "max_characters": 1,
             "max_locations": 2, "max_reuse_ratio": 0.6, "excerpt_seconds": 30.0},
    "economy": {"label_pl": "Ekonomiczny", "max_clips": 30, "clip_seconds": 5.0, "target_shot_seconds": None, "max_characters": 2,
                "max_locations": 3, "max_reuse_ratio": 0.45, "excerpt_seconds": None},
    "standard": {"label_pl": "Standardowy", "max_clips": 50, "clip_seconds": 5.0, "target_shot_seconds": None, "max_characters": 3,
                 "max_locations": 4, "max_reuse_ratio": 0.3, "excerpt_seconds": None},
    "high": {"label_pl": "Wysoka jakość", "max_clips": 80, "clip_seconds": 5.0, "target_shot_seconds": None, "max_characters": 4,
             "max_locations": 6, "max_reuse_ratio": 0.15, "excerpt_seconds": None},
    "custom": {"label_pl": "Własny", "max_clips": 40, "clip_seconds": 5.0, "target_shot_seconds": None, "max_characters": 3,
               "max_locations": 4, "max_reuse_ratio": 0.3, "excerpt_seconds": None},
}
RANGES_PL = {"test": "do 10 klipów, fragment 20–30 s", "economy": "20–30 klipów", "standard": "35–50 klipów",
             "high": "60–80 klipów", "custom": "dowolnie"}
DEFAULTS = {"fps": 24, "aspect": "16:9", "custom_aspect": None, "width": 1280, "height": 720,
            "est_clip_minutes": 6.0, "est_reference_image_minutes": 1.0, "total_budget_hours": 8.0,
            "excerpt_start": None, "min_shot_seconds": None, "max_shot_seconds": None,
            # 0.4.0: editing intensity independent of the music; max_clips is a limit unless fill_clip_budget
            "edit_intensity": "auto", "fill_clip_budget": False}


def make(profile="standard", **overrides):
    b = {"profile": profile, **DEFAULTS, **PROFILES[profile]}
    b.update({k: v for k, v in overrides.items() if v is not None})
    return b


def resolution(b):
    if b.get("aspect") == "custom" and b.get("custom_aspect"):
        w, h = b["custom_aspect"]
    else:
        w, h = ASPECTS.get(b.get("aspect"), (16, 9))
    return {"aspect": f"{w}:{h}", "width": int(b["width"]), "height": int(b["height"]),
            "matches_aspect": abs(b["width"] / b["height"] - w / h) < 0.01}


def time_range(b, duration):
    if b.get("excerpt_seconds"):
        start = float(b.get("excerpt_start") or 0.0)
        start = min(max(0.0, start), max(0.0, duration - 1.0))
        return start, min(duration, start + float(b["excerpt_seconds"]))
    return 0.0, duration


def estimate(b, n_clips, n_shots, n_characters, n_locations, n_scenes, duration):
    refs = n_characters + n_locations
    minutes = n_clips * float(b["est_clip_minutes"]) + refs * float(b["est_reference_image_minutes"])
    out = {"scenes": n_scenes, "shots": n_shots, "unique_clips": n_clips, "reference_images": refs,
           "estimated_generation_minutes": round(minutes, 1),
           "estimated_generation_hours": round(minutes / 60, 2),
           "total_budget_hours": b["total_budget_hours"],
           "material_seconds_generated": round(n_clips * float(b["clip_seconds"]), 1),
           "timeline_seconds": round(duration, 2),
           "note_pl": "Czas generowania to założenie użytkownika (sekundy/klip, obraz referencyjny) — generator nie był mierzony w P3."}
    warnings = []
    if minutes / 60 > float(b["total_budget_hours"]) + 1e-9:
        cap = math.floor((float(b["total_budget_hours"]) * 60 - refs * float(b["est_reference_image_minutes"])) / float(b["est_clip_minutes"]))
        warnings.append({"kind": "time_budget_exceeded",
                         "message_pl": f"Szacowany czas generowania {minutes / 60:.1f} h przekracza budżet {b['total_budget_hours']:g} h.".replace(".", ",", 1),
                         "suggestions_pl": [f"zmniejsz liczbę klipów do ok. {max(cap, 0)}", "zwiększ budżet czasu",
                                            "dopuść większe ponowne użycie materiału"]})
    if n_clips * float(b["clip_seconds"]) < duration * (1 - float(b["max_reuse_ratio"])) - 1e-6:
        warnings.append({"kind": "material_below_timeline",
                         "message_pl": f"{n_clips} klipów × {b['clip_seconds']:g} s = {n_clips * float(b['clip_seconds']):.0f} s materiału "
                                       f"na {duration:.0f} s osi czasu (dozwolone ponowne użycie {float(b['max_reuse_ratio']):.0%})."})
    return out, warnings
