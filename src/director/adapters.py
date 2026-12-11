"""Generator adapters (P3) — formatting only.

No generator is installed or run in P3. The neutral format is the contract;
Wan 2.2 TI2V, Wan 2.2 I2V and LTX formatters only translate it to the
parameters those projects document. Their values are NOT verified on this
machine (``verified: False``) and must be checked when a generator is added.
"""
import hashlib
import math

UNVERIFIED = "nieweryfikowane — generator nie jest zainstalowany ani uruchamiany w P3; parametry wg publicznej dokumentacji, do sprawdzenia"


def seed_for(clip_id, project_id):
    return int(hashlib.sha256(f"{project_id}:{clip_id}".encode()).hexdigest()[:8], 16) % 2_147_483_647


def neutral(clip, prompt, budget, project_id, bible, scene):
    fps = int(budget["fps"])
    refs = [f"ref_{cid}.png" for cid in prompt.get("character_ids") or []]
    if prompt.get("location_id"):
        refs.append(f"ref_{prompt['location_id']}.png")
    # 1.0.3 + 1.0.6 + 1.0.13 + 1.0.14: performance / Lip-Sync / ClipBank + literalism metadata
    band = {k: clip[k] for k in ("shot_kind", "performance_venue", "framing", "member_ids", "anchor_s", "audio_sync",
                                 "vocal_mode", "vocalist_mouth_visible", "audio_binding", "sync_confidence",
                                 "lipsync_required", "lipsync_engine", "lipsync_use_isolated_vocals",
                                 "vocalist_id", "vocalist_gender", "required_frame_range", "song_id",
                                 "production_status", "material", "bank_clip_id", "bank_band_id", "bank_origin",
                                 "bank_blocked_pl",
                                 "interpretation_type", "lyric_line_ids", "lyric_excerpt", "lyric_start",
                                 "lyric_end", "visual_description", "interpretation_reason", "literalism_mode")
            if clip.get(k) is not None}
    return {**band, 
        "clip_id": clip["id"], "scene_id": clip["scene_id"],
        "duration_seconds": clip["duration_seconds"], "fps": fps, "num_frames": clip["duration_frames"],
        "width": int(budget["width"]), "height": int(budget["height"]), "aspect": budget.get("aspect"),
        "keyframe_prompt_en": prompt.get("image_prompt_en"), "motion_prompt_en": prompt.get("video_prompt_en"),
        "negative_prompt_en": prompt.get("negative_prompt_en"),
        "seed": seed_for(clip["id"], project_id),
        "reference_images_required": refs,
        "keyframe_image": f"keyframes/{clip['id']}.png",
        "character_ids": prompt.get("character_ids") or [], "location_id": prompt.get("location_id"),
        "prop_ids": prompt.get("prop_ids") or [],
        "shot_type": prompt.get("shot_type"), "camera_movement": prompt.get("camera_movement"),
        "continuity_en": prompt.get("continuity_en") or [],
        "used_by_shots": [u["shot"] for u in clip.get("uses") or []],
        "source_ranges_frames": [[u["source_in_frame"], u["source_out_frame"]] for u in clip.get("uses") or []],
        "status": "pending",
    }


def _frames(seconds, fps, step, offset=1):
    """Frame count of the form step*n + offset covering ``seconds``."""
    n = math.ceil((seconds * fps - offset) / step)
    return step * max(1, n) + offset


def _round_to(v, k):
    return max(k, int(round(v / k)) * k)


def wan22_ti2v(n):
    """Wan2.2-TI2V-5B: text+image to video, 720p class (1280×704 / 704×1280), 24 fps, 4n+1 frames."""
    landscape = n["width"] >= n["height"]
    w, h = (1280, 704) if landscape else (704, 1280)
    return {"adapter": "wan2.2_ti2v_5b", "verified": False, "support_note_pl": UNVERIFIED,
            "task": "ti2v-5B", "size": f"{w}*{h}", "fps": 24, "frame_num": _frames(n["duration_seconds"], 24, 4),
            "prompt": f"{n['keyframe_prompt_en']} {n['motion_prompt_en']}".strip(),
            "negative_prompt": n["negative_prompt_en"], "image": n["keyframe_image"], "seed": n["seed"],
            "note_pl": "Wymiary i fps mogą różnić się od budżetu projektu — wynik należy przeskalować/dopasować przy montażu."}


def wan22_i2v(n):
    """Wan2.2-I2V-A14B: image to video, 480p/720p, 16 fps, 4n+1 frames (81 ≈ 5 s)."""
    landscape = n["width"] >= n["height"]
    w, h = (1280, 720) if landscape else (720, 1280)
    return {"adapter": "wan2.2_i2v_a14b", "verified": False, "support_note_pl": UNVERIFIED,
            "task": "i2v-A14B", "size": f"{w}*{h}", "fps": 16, "frame_num": _frames(n["duration_seconds"], 16, 4),
            "image": n["keyframe_image"], "prompt": n["motion_prompt_en"], "negative_prompt": n["negative_prompt_en"],
            "seed": n["seed"], "requires_keyframe": True,
            "note_pl": "Wymaga obrazu startowego (keyframe z image_prompt). 16 fps — retiming do fps projektu przy montażu."}


def ltx_video(n):
    """LTX-Video: width/height divisible by 32, 8n+1 frames."""
    w, h = _round_to(n["width"], 32), _round_to(n["height"], 32)
    fps = n["fps"]
    return {"adapter": "ltx_video", "verified": False, "support_note_pl": UNVERIFIED,
            "width": w, "height": h, "frame_rate": fps, "num_frames": _frames(n["duration_seconds"], fps, 8),
            "prompt": f"{n['keyframe_prompt_en']} {n['motion_prompt_en']}".strip(), "negative_prompt": n["negative_prompt_en"],
            "conditioning_image": n["keyframe_image"], "seed": n["seed"]}


ADAPTERS = {"wan2.2_ti2v": wan22_ti2v, "wan2.2_i2v": wan22_i2v, "ltx_video": ltx_video}
