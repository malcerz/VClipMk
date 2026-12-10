"""Exact output geometry for AI upscaling without stretching.

Crop mode: take the *largest centred crop with exactly the target aspect ratio* from the source
(e.g. LTX 1280x704 -> 1248x702 = 16:9 exactly), then upscale that crop to the target size.
Letterbox mode: upscale the whole source to fit inside the target, pad the rest with black.
AI upscalers may need sizes in multiples of 8; we upscale to the nearest such size that is >= the exact
size and finish with a sub-1 % resample to the exact size, so the aspect ratio is preserved.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from math import gcd, ceil


@dataclass
class Geometry:
    src_w: int
    src_h: int
    dst_w: int
    dst_h: int
    fit_mode: str
    crop_x: int
    crop_y: int
    crop_w: int
    crop_h: int
    scaled_w: int      # exact size of the picture area in the output (before pad)
    scaled_h: int
    pad_x: int
    pad_y: int
    ai_w: int          # size requested from the AI upscaler (multiple of 8, >= scaled)
    ai_h: int
    scale_factor: float
    aspect_error: float  # relative aspect-ratio error of the picture (0 = exact)

    def as_dict(self):
        return asdict(self)


def _round8_up(x: int) -> int:
    return int(ceil(x / 8.0) * 8)


def compute(src_w: int, src_h: int, dst_w: int, dst_h: int, fit_mode: str = "crop") -> Geometry:
    src_w, src_h, dst_w, dst_h = int(src_w), int(src_h), int(dst_w), int(dst_h)
    if fit_mode not in ("crop", "letterbox", "match_frame"):
        fit_mode = "crop"
    if fit_mode == "match_frame":
        # P6 semantic: crop when aspect differs by < 3 %, otherwise letterbox
        diff = abs((src_w / src_h) - (dst_w / dst_h)) / (dst_w / dst_h)
        fit_mode = "crop" if diff < 0.03 else "letterbox"
    if fit_mode == "crop":
        g = gcd(dst_w, dst_h)
        uw, uh = dst_w // g, dst_h // g
        k = min(src_w // uw, src_h // uh)
        if k >= 16:  # exact-ratio crop available
            cw, ch = uw * k, uh * k
        else:  # odd ratio: nearest-pixel crop (even dimensions for YUV / VSR compatibility)
            if src_w / src_h > dst_w / dst_h:
                ch = src_h - (src_h % 2)
                cw = min(src_w, max(2, round(ch * dst_w / dst_h / 2) * 2))
            else:
                cw = src_w - (src_w % 2)
                ch = min(src_h, max(2, round(cw * dst_h / dst_w / 2) * 2))
        cx, cy = (src_w - cw) // 2, (src_h - ch) // 2
        sw, sh, px, py = dst_w, dst_h, 0, 0
    else:
        cx, cy, cw, ch = 0, 0, src_w, src_h
        s = min(dst_w / src_w, dst_h / src_h)
        sw, sh = min(dst_w, round(src_w * s / 2) * 2), min(dst_h, round(src_h * s / 2) * 2)
        px, py = (dst_w - sw) // 2, (dst_h - sh) // 2
    ai_w, ai_h = _round8_up(sw), _round8_up(sh)
    err = abs((sw / sh) / (cw / ch) - 1.0)
    return Geometry(src_w, src_h, dst_w, dst_h, fit_mode, cx, cy, cw, ch, sw, sh, px, py, ai_w, ai_h,
                    round(sw / cw, 4), round(err, 6))


VSR_MIN_DIM = 64
VSR_MAX_DIM = 4096
VSR_MAX_SCALE = 8.0


def decide_clip_scaling(crop_w: int, crop_h: int, scaled_w: int, scaled_h: int, requested_upscaler: str = "vsr") -> dict:
    """1.0.10: Per-clip smart scaling decision (works for both 16:9 and 9:16, mixed 480p + 720p projects).

    Rules:
    - 720p -> 480p (or any downscale): regular downscaling, NO AI.
    - 480p -> 480p / 720p -> 720p (same tier, <=15% diff & <=32px): NO AI, geometry fit only.
    - 480p -> 1080p, 720p -> 1080p, 720p -> 4K, 480p -> 720p: AI upscaling if enabled.
    """
    cw, ch = max(1, int(crop_w)), max(1, int(crop_h))
    sw, sh = max(1, int(scaled_w)), max(1, int(scaled_h))
    sx = sw / cw
    sy = sh / ch
    req = str(requested_upscaler or "lanczos").lower()

    if cw == sw and ch == sh:
        return {"mode": "none", "use_ai": False, "reason": "exact_match",
                "scale_x": 1.0, "scale_y": 1.0}
    if sw < cw or sh < ch:
        return {"mode": "downscale", "use_ai": False, "reason": "downscale_no_ai",
                "scale_x": round(sx, 4), "scale_y": round(sy, 4)}
    if max(sx, sy) < 1.15 and abs(sw - cw) <= 32 and abs(sh - ch) <= 32:
        return {"mode": "geometry_only", "use_ai": False, "reason": "same_tier_geometry_only",
                "scale_x": round(sx, 4), "scale_y": round(sy, 4)}
    if req in ("lanczos", "none", ""):
        return {"mode": "lanczos_upscale", "use_ai": False, "reason": "ai_disabled",
                "scale_x": round(sx, 4), "scale_y": round(sy, 4)}
    return {"mode": "ai_upscale", "use_ai": True, "reason": f"ai_upscale_{req}",
            "scale_x": round(sx, 4), "scale_y": round(sy, 4)}


def validate_vsr_params(in_w: int, in_h: int, out_w: int, out_h: int) -> tuple[bool, str | None]:
    """Validate input/output dimensions against NVIDIA RTX VSR SDK constraints before calling NvVFX_Run."""
    iw, ih, ow, oh = int(in_w), int(in_h), int(out_w), int(out_h)
    if iw < VSR_MIN_DIM or ih < VSR_MIN_DIM:
        return False, f"Wymiary wejściowe {iw}×{ih} są mniejsze niż minimum SDK ({VSR_MIN_DIM}px)."
    if ow < iw or oh < ih:
        return False, (f"NVIDIA RTX VSR nie obsługuje skalowania w dół ({iw}×{ih} → {ow}×{oh}). "
                       "Wymagane jest skalowanie bez AI (downscaling).")
    if ow > VSR_MAX_DIM or oh > VSR_MAX_DIM:
        return False, f"Wymiary wyjściowe {ow}×{oh} przekraczają maksimum SDK ({VSR_MAX_DIM}px)."
    if ow % 2 != 0 or oh % 2 != 0:
        return False, f"Wymiary wyjściowe {ow}×{oh} muszą być parzyste dla NVIDIA RTX VSR."
    sx, sy = ow / iw, oh / ih
    if max(sx, sy) > VSR_MAX_SCALE + 1e-3:
        return False, (f"Współczynnik skalowania {max(sx, sy):.2f}× ({iw}×{ih} → {ow}×{oh}) "
                       f"przekracza obsługiwany limit NVIDIA RTX VSR ({VSR_MAX_SCALE:.1f}×).")
    return True, None
