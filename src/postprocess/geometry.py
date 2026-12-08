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
        else:  # odd ratio: nearest-pixel crop
            if src_w / src_h > dst_w / dst_h:
                ch, cw = src_h, round(src_h * dst_w / dst_h)
            else:
                cw, ch = src_w, round(src_w * dst_h / dst_w)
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
