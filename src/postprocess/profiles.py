"""P7 §13: editable final production profiles (shared by the simple and the advanced interface).

Defaults live here; user edits are stored in ``J:\\VClipMk\\config\\production_profiles.json`` (only the
changed fields). 24 FPS stays the default for cinematic music videos.
The upscaler / interpolator choices follow the P7 benchmark (RAPORT_P7_FINAL_PRODUCTION.md §2–§4).
"""
from __future__ import annotations

import copy
import json

from src import paths

CONFIG = paths.ROOT / "config" / "production_profiles.json"

UPSCALERS_PL = {
    "lanczos": "Bez AI (FFmpeg Lanczos)",
    "vsr": "NVIDIA RTX Video Super Resolution",
    "esrgan": "Real-ESRGAN",
}
INTERPOLATORS_PL = {
    "none": "Bez interpolacji (konwersja FFmpeg)",
    "vfg": "NVIDIA RTX Video Frame Generation",
    "rife": "RIFE 4.26",
    "film": "FILM",
}
# 1.0.1: 480p is a full export resolution (also without AI upscaling); sizes are landscape, 9:16 swaps them
RESOLUTIONS = {"480p": (854, 480), "720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440), "2160p": (3840, 2160)}
FPS_CHOICES = ("24/1", "30/1", "48/1", "60/1")
CODECS = ("h264", "h265", "av1")

DEFAULTS = {
    "fast": {
        # fastest verified generator setting (P5 "preview" parameters): LTX-2.5 INT8, ~480p, single stage, 8 steps;
        # P5 profile "fast" keeps the clip length required by the editing plan
        "label_pl": "Szybki", "video_generator": "ltx25_int8", "video_profile": "fast",
        "resolution": "720p", "fps": "24/1", "upscaler": {"kind": "lanczos"}, "interpolator": {"kind": "none"},
        "codec": "h264", "container": "mp4", "quality": "standard", "order": "interp_first",
    },
    "standard": {
        "label_pl": "Standard", "video_generator": "ltx25_int8", "video_profile": "standard",
        "resolution": "1080p", "fps": "24/1", "upscaler": {"kind": "vsr", "quality": "HIGH"}, "interpolator": {"kind": "none"},
        "codec": "h265", "container": "mp4", "quality": "standard", "order": "interp_first",
    },
    "high": {
        "label_pl": "Wysoka jakość", "video_generator": "ltx25_int8_diffvae", "video_profile": "quality",
        "resolution": "1080p", "fps": "24/1", "upscaler": {"kind": "vsr", "quality": "HIGH"},
        "interpolator": {"kind": "none"}, "interpolator_optional": {"kind": "vfg", "mode": "MEDIUM"},
        "codec": "h265", "container": "mp4", "quality": "high", "order": "interp_first",
    },
    "max": {
        "label_pl": "Maksymalny", "video_generator": "ltx25_int8_diffvae", "video_profile": "quality",
        "resolution": "2160p", "fps": "24/1", "upscaler": {"kind": "vsr", "quality": "HIGH"},
        "interpolator": {"kind": "none"}, "interpolator_optional": {"kind": "vfg", "mode": "MEDIUM"},
        "codec": "h265", "container": "mp4", "quality": "high", "order": "interp_first",
    },
    "custom": {
        "label_pl": "Własny", "video_generator": "ltx25_int8", "video_profile": "standard",
        "resolution": "1080p", "fps": "24/1", "upscaler": {"kind": "vsr", "quality": "HIGH"}, "interpolator": {"kind": "none"},
        "codec": "h265", "container": "mp4", "quality": "standard", "order": "interp_first",
    },
}
ORDER = ("fast", "standard", "high", "max", "custom")


def load() -> dict:
    prof = copy.deepcopy(DEFAULTS)
    if CONFIG.exists():
        try:
            user = json.loads(CONFIG.read_text(encoding="utf-8"))
            for k, v in user.items():
                if k in prof and isinstance(v, dict):
                    prof[k].update(v)
        except (OSError, ValueError):
            pass
    return prof


def save_override(key: str, fields: dict):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {}
    data.setdefault(key, {}).update(fields)
    paths.ensure_inside(CONFIG, "profile produkcji")
    CONFIG.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def reset(key: str | None = None):
    if not CONFIG.exists():
        return
    if key is None:
        CONFIG.unlink()
        return
    data = json.loads(CONFIG.read_text(encoding="utf-8"))
    data.pop(key, None)
    CONFIG.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def gen_tier(profile: dict) -> str:
    """AI generation tier implied by a profile (P5 video profile 'fast'/'preview' = 480p, otherwise 720p)."""
    return "480p" if profile.get("video_profile") in ("fast", "preview") else "720p"


def to_settings(profile: dict, overrides: dict | None = None, aspect: str | None = None) -> dict:
    """Profile -> ``engine.produce`` settings. ``aspect`` '9:16' gives the vertical size (480p = 480x854 …)."""
    p = {**profile, **(overrides or {})}
    w, h = RESOLUTIONS[p["resolution"]] if p.get("resolution") in RESOLUTIONS else (int(p["width"]), int(p["height"]))
    if aspect:
        lo, hi = min(w, h), max(w, h)
        w, h = (lo, hi) if aspect == "9:16" else (hi, lo)
    return {"width": w, "height": h, "fps": p.get("fps", "24/1"), "upscaler": p.get("upscaler") or {"kind": "lanczos"},
            "interpolator": p.get("interpolator") or {"kind": "none"}, "order": p.get("order", "interp_first"),
            "codec": p.get("codec", "h265"), "quality": p.get("quality", "standard"), "cq": p.get("cq"),
            "container": p.get("container", "mp4"), "fit_mode": p.get("fit_mode", "crop")}


def describe_pl(profile: dict) -> str:
    up = UPSCALERS_PL.get((profile.get("upscaler") or {}).get("kind"), "?")
    it = INTERPOLATORS_PL.get((profile.get("interpolator") or {}).get("kind"), "?")
    fps = profile.get("fps", "24/1").split("/")[0]
    return (f"{profile.get('label_pl')}: {profile.get('video_generator')} · {profile.get('resolution')}{fps} · "
            f"{up} · {it} · {profile.get('codec', '').upper()}")
