"""Video generation profiles and per-generator geometry/frame-count solver (P5 §6).

Each generator has strict architectural constraints (dimension multiples, frame
step ``4n+1`` or ``8n+1``, native FPS). Profiles express user intent (Preview,
Standard, Quality, Custom), and ``resolve_params`` computes the exact compliant
parameters while preserving both ``requested`` and ``actual`` values.
"""
import math

from src.videogen import models as M

PROFILES = {
    "preview": {
        "label_pl": "Podgląd",
        "description_pl": "Szybki podgląd ruchu i kompozycji (~480p, krótszy klip, przyspieszona inferencja).",
        "generator": M.DEFAULT_PREVIEW,
        "resolution_tier": "480p",
        "max_duration_seconds": 3.0,
        "fps": 24,
        "stages": "single",
        "steps": None,  # generator default (8 for LTX-2.5 distilled, 6-8 for FastWan, 12 for Wan preview)
        "cfg": None,
        "tiled_vae": True,
        "use_end_frame": False,
        "offload": "default",
    },
    # P7: production-usable fast profile (simple-interface "Szybki"): the preview settings (~480p, LTX-2.5 INT8,
    # single stage, distilled 8 steps) but the clip length follows the editing plan (min. required duration),
    # unlike "preview", which caps clips at 3 s for motion previews only.
    "fast": {
        "label_pl": "Szybki (480p)",
        "description_pl": "Najszybsza produkcja robocza: ~480p, długość klipu zgodna z planem montażu, przyspieszona inferencja.",
        "generator": M.DEFAULT_PREVIEW,
        "resolution_tier": "480p",
        "max_duration_seconds": 6.0,
        "fps": 24,
        "stages": "single",
        "steps": None,
        "cfg": None,
        "tiled_vae": True,
        "use_end_frame": False,
        "offload": "default",
    },
    "standard": {
        "label_pl": "Standard",
        "description_pl": "Najlepszy stosunek jakości do czasu (~720p, 4–6 s, preferowane 24 FPS).",
        "generator": M.DEFAULT_STANDARD,
        "resolution_tier": "720p",
        "max_duration_seconds": 6.0,
        "fps": 24,
        "stages": "two_stage",
        "steps": None,
        "cfg": None,
        "tiled_vae": True,
        "use_end_frame": False,
        "offload": "reserve_3gb",
    },
    "quality": {
        "label_pl": "Jakość",
        "description_pl": "Najlepsza zweryfikowana konfiguracja, większy budżet czasu, opcjonalne klatki końcowe.",
        "generator": M.DEFAULT_QUALITY,
        "resolution_tier": "720p",
        "max_duration_seconds": 6.0,
        "fps": 24,
        "stages": "two_stage",
        "steps": None,
        "cfg": None,
        "tiled_vae": True,
        "use_end_frame": True,
        "offload": "reserve_3gb",
    },
    "custom": {
        "label_pl": "Własny",
        "description_pl": "Pełna kontrola modelu, precyzji, rozdzielczości, FPS, kroków, CFG, samplera i odciążania.",
        "generator": M.DEFAULT_STANDARD,
        "resolution_tier": "720p",
        "max_duration_seconds": 6.0,
        "fps": 24,
        "stages": "two_stage",
        "steps": None,
        "cfg": None,
        "sampler": None,
        "scheduler": None,
        "tiled_vae": True,
        "use_end_frame": False,
        "offload": "default",
    },
}

OFFLOAD_ARGS = {
    "default": [],
    "async_offload": ["--async-offload"],
    "no_async_offload": ["--disable-async-offload"],
    "lowvram": ["--disable-dynamic-vram", "--lowvram"],
    "novram": ["--disable-dynamic-vram", "--novram"],
    "reserve_2gb": ["--reserve-vram", "2.0"],
    "reserve_3gb": ["--reserve-vram", "3.0"],
    "disable_smart_memory": ["--disable-smart-memory"],
}

ATTENTION_ARGS = {
    "default": [],
    "pytorch": ["--use-pytorch-cross-attention"],
    "ck_attention": ["--use-ck-attention"],
    "quad": ["--use-quad-cross-attention"],
    "fp8_fast": ["--fast", "fp8_matrix_mult"],
}


def snap_dim(val, multiple):
    return max(multiple, int(round(val / multiple)) * multiple)


def fit_resolution(req_w, req_h, tier, generator_id, stages="single"):
    """Compute generator-compliant (width, height) preserving aspect ratio."""
    g = M.GENERATORS[generator_id]
    mult = g.get("dims_multiple_two_stage", g["dims_multiple"]) if stages == "two_stage" else g["dims_multiple"]
    ar = (req_w / req_h) if (req_w and req_h) else (16.0 / 9.0)
    if tier == "480p":
        base_w, base_h = g["recommended_480p"]
    elif tier == "720p":
        base_w, base_h = g["recommended_720p"]
    else:
        base_w, base_h = int(req_w or 1280), int(req_h or 720)
    # Match target pixel area while respecting orientation & aspect ratio
    if tier in ("480p", "720p"):
        if ar >= 1.0:
            w = snap_dim(base_w, mult)
            h = snap_dim(w / ar, mult)
        else:
            h = snap_dim(base_w, mult)
            w = snap_dim(h * ar, mult)
    else:
        w = snap_dim(base_w, mult)
        h = snap_dim(base_h, mult)
    return int(w), int(h)


def snap_frames(duration_seconds, fps, step, offset=1, min_frames=None):
    """Smallest frame count of the form ``step * n + offset`` covering ``duration_seconds``."""
    target = max(1.0, float(duration_seconds) * float(fps))
    n = math.ceil((target - offset) / step)
    frames = step * max(1, n) + offset
    if min_frames and frames < min_frames:
        n2 = math.ceil((min_frames - offset) / step)
        frames = step * max(1, n2) + offset
    return int(frames)


def resolve_params(profile_name="standard", generator_id=None, req_width=1280, req_height=720,
                   req_duration=5.0, req_fps=24, min_duration=None, overrides=None):
    """Resolve requested parameters into generator-compliant actual parameters.

    Returns ``{"profile": ..., "requested": {...}, "actual": {...}}``.
    Never truncates below ``min_duration`` (required by ``editing_plan.json``).
    """
    prof = dict(PROFILES.get(profile_name) or PROFILES["standard"])
    ov = dict(overrides or {})
    gid = ov.get("generator") or generator_id or prof["generator"]
    if gid not in M.GENERATORS:
        raise ValueError(f"Nieznany generator wideo: {gid}")
    g = M.GENERATORS[gid]

    stages = ov.get("stages") or prof.get("stages") or "single"
    if g["family"] != "ltx25":
        stages = "single"

    tier = ov.get("resolution_tier")
    if ov.get("width") and ov.get("height"):
        tier = "explicit"
        req_w, req_h = int(ov["width"]), int(ov["height"])
    else:
        tier = tier or prof.get("resolution_tier", "720p")
        req_w, req_h = int(req_width or 1280), int(req_height or 720)

    max_dur = ov.get("max_duration_seconds", prof.get("max_duration_seconds"))
    dur = float(ov.get("duration_seconds") or req_duration or 5.0)
    if max_dur is not None and profile_name == "preview":
        dur = min(dur, float(max_dur))
    if min_duration is not None and profile_name != "preview":
        dur = max(dur, float(min_duration))

    # FPS: respect native FPS of Wan 14B (16) and Wan 5B (24); LTX-2.5 supports 24/25
    fps_req = int(ov.get("fps") or req_fps or prof.get("fps") or g["native_fps"])
    if g["family"] == "wan22_14b":
        fps_act = 16
    elif g["family"] == "wan22_5b":
        fps_act = 24
    else:
        fps_act = fps_req

    w_act, h_act = fit_resolution(req_w, req_h, tier, gid, stages=stages)
    frames_act = snap_frames(dur, fps_act, g["frame_step"], g["frame_offset"])
    dur_act = round(frames_act / float(fps_act), 4)

    # Default steps / cfg per generator & profile
    steps = ov.get("steps") if ov.get("steps") is not None else prof.get("steps")
    cfg = ov.get("cfg") if ov.get("cfg") is not None else prof.get("cfg")
    if steps is None:
        if g["family"] == "wan22_5b":
            if gid == "wan22_ti2v_5b_fast":
                steps = 6 if profile_name == "preview" else 8
            else:
                steps = 12 if profile_name == "preview" else (24 if profile_name == "quality" else 20)
        elif g["family"] == "ltx25":
            steps = 8  # distilled official sigmas (8 stage-1 + 3 stage-2 if two_stage)
        elif g["family"] == "wan22_14b":
            steps = 4 if gid == "wan22_i2v_14b_lightx2v" else (12 if profile_name == "preview" else 20)
    if cfg is None:
        if g["family"] == "wan22_5b":
            cfg = 1.0 if gid == "wan22_ti2v_5b_fast" else 5.0
        elif g["family"] == "ltx25":
            cfg = 1.0
        elif g["family"] == "wan22_14b":
            cfg = 1.0 if gid == "wan22_i2v_14b_lightx2v" else 3.5

    requested = {
        "profile": profile_name, "generator": gid, "width": req_w, "height": req_h,
        "resolution_tier": tier, "duration_seconds": round(float(req_duration or dur), 4),
        "min_duration_seconds": round(float(min_duration), 4) if min_duration is not None else None,
        "fps": fps_req, "stages": stages, "steps": steps, "cfg": cfg,
        "sampler": ov.get("sampler"), "scheduler": ov.get("scheduler"),
        "tiled_vae": bool(ov.get("tiled_vae", prof.get("tiled_vae", True))),
        "use_end_frame": bool(ov.get("use_end_frame", prof.get("use_end_frame", False))),
        "offload": ov.get("offload") or prof.get("offload") or "default",
        "attention": ov.get("attention") or "default",
        "seed": ov.get("seed"),
    }
    actual = {
        "generator": gid, "family": g["family"], "precision": g["precision"],
        "width": w_act, "height": h_act, "fps": fps_act, "num_frames": frames_act,
        "duration_seconds": dur_act, "stages": stages, "steps": int(steps), "cfg": float(cfg),
        "sampler": ov.get("sampler"), "scheduler": ov.get("scheduler"),
        "tiled_vae": requested["tiled_vae"], "use_end_frame": requested["use_end_frame"],
        "offload": requested["offload"], "attention": requested["attention"],
    }
    return {"profile": profile_name, "requested": requested, "actual": actual}
