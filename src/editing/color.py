"""Optional, non-destructive color correction for P6 (§7).

Rules (§7):
  * Color correction is ALWAYS optional and non-destructive (stored as parameters
    in ``final_editing_plan.json`` and applied at filter-graph render time; original
    MP4 clips are never altered).
  * NEVER erases intentional color palette differences between scenes from the
    Visual Bible! Auto-harmonization (when explicitly enabled) operates WITHIN
    each scene (matching mild luminance/exposure drift between clips of the same
    scene) and clamps corrections conservatively (|brightness| <= 0.06,
    contrast in [0.92, 1.08]).
"""
import numpy as np


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def build_color_filters(
    shot_color: dict | None = None,
    global_color: dict | None = None,
    enabled: bool = True,
) -> list[str]:
    """Return FFmpeg ``eq`` and ``colorbalance`` filter strings (empty if neutral or disabled)."""
    if not enabled:
        return []
    gc = global_color or {}
    sc = shot_color or {}

    brightness = _clamp(float(gc.get("brightness", 0.0)) + float(sc.get("brightness", 0.0)), -0.35, 0.35)
    contrast = _clamp(float(gc.get("contrast", 1.0)) * float(sc.get("contrast", 1.0)), 0.5, 1.8)
    saturation = _clamp(float(gc.get("saturation", 1.0)) * float(sc.get("saturation", 1.0)), 0.0, 2.5)
    gamma = _clamp(float(gc.get("gamma", 1.0)) * float(sc.get("gamma", 1.0)), 0.5, 2.0)

    filters: list[str] = []
    if (
        abs(brightness) > 1e-3
        or abs(contrast - 1.0) > 1e-3
        or abs(saturation - 1.0) > 1e-3
        or abs(gamma - 1.0) > 1e-3
    ):
        filters.append(
            f"eq=brightness={brightness:.4f}:contrast={contrast:.4f}:saturation={saturation:.4f}:gamma={gamma:.4f}"
        )

    # Optional subtle RGB midtone/shadow/highlight balance
    cb_keys = ("rs", "gs", "bs", "rm", "gm", "bm", "rh", "gh", "bh")
    cb_parts = []
    for k in cb_keys:
        val = _clamp(float(gc.get(k, 0.0)) + float(sc.get(k, 0.0)), -0.3, 0.3)
        if abs(val) > 1e-3:
            cb_parts.append(f"{k}={val:.4f}")
    if cb_parts:
        filters.append("colorbalance=" + ":".join(cb_parts))

    return filters


def compute_scene_harmonization(shots: list[dict], clip_analyses: dict[str, dict]) -> dict[str, dict]:
    """Compute gentle, per-scene exposure harmonization offsets that preserve inter-scene
    Visual Bible palettes (never normalizes different scenes to one global look!).

    Returns ``{shot_id: {"brightness": float, "contrast": float}}``.
    """
    by_scene: dict[str, list[tuple[str, float]]] = {}
    for s in shots:
        cid = s.get("clip_id")
        an = clip_analyses.get(cid) if cid else None
        if not an or an.get("mean_luminance") is None:
            continue
        # Skip dark / intentional blackout clips from scene median
        lum = float(an["mean_luminance"])
        if lum < 20.0:
            continue
        by_scene.setdefault(s.get("scene_id") or "SC00", []).append((s["id"], lum))

    adjustments: dict[str, dict] = {}
    for sid, items in by_scene.items():
        if len(items) < 2:
            continue
        med_lum = float(np.median([x[1] for x in items]))
        for shot_id, lum in items:
            diff = med_lum - lum
            # Gentle 25% pull towards scene median, strictly capped at ±0.05 brightness
            b_adj = _clamp((diff / 255.0) * 0.25, -0.05, 0.05)
            if abs(b_adj) >= 0.008:
                adjustments[shot_id] = {"brightness": round(b_adj, 4), "contrast": 1.0}
    return adjustments
