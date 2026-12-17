"""Video generation plan builder: one unique job per CLIP_ID (P5 §1, §10, §12).

Combines:
* Visual Bible, ``generation_queue.json``, ``storyboard.json``, ``editing_plan.json`` (P3);
* P4 ``image_assets.json`` (start keyframes, optional end keyframes, acceptance flags);
* ``video_assets.json`` overrides (custom prompts, seeds, generator, ``force_ai``);
* Active video generation profile (``preview`` / ``standard`` / ``quality`` / ``custom``).
"""
import hashlib
import json
from pathlib import Path

from src.clipbank.integrate import is_bank_material
from src.director import clipcheck as CC
from src.imagegen import assets as IMG_A
from src.imagegen import plan as IMG_P
from src.lipsync import a2v as A2V
from src.production import formats as FMT
from src.videogen import procedural as PROC
from src.videogen import profiles as PROF
from src.videogen import workflows as VW


def load_project_inputs(project_dir, version=None):
    """Load P3 Director export (bible, storyboard, queue, editing_plan) + P4 image_assets."""
    pdir = Path(project_dir)
    state_p = pdir / "director" / "work" / "state.json"
    state = json.loads(state_p.read_text(encoding="utf-8")) if state_p.exists() else {}
    accepted = (state.get("accepted") or {}).get("version")
    vdir = IMG_P.latest_version(pdir, version or accepted)
    if vdir is None:
        raise FileNotFoundError("Brak eksportu Reżysera (director/versions/v###) — najpierw wyeksportuj scenariusz P3.")
    rd = lambda n: json.loads((vdir / n).read_text(encoding="utf-8"))
    exp = {
        "dir": str(vdir), "version": vdir.name,
        "bible": rd("visual_bible.json")["bible"],
        "storyboard": rd("storyboard.json"),
        "queue": rd("generation_queue.json"),
        "editing_plan": rd("editing_plan.json") if (vdir / "editing_plan.json").exists() else rd("storyboard.json"),
    }
    img_store = IMG_A.AssetStore(pdir)
    return exp, img_store


def prompt_sha(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def editing_plan_requirements(editing_plan):
    """Map CLIP_ID -> {shots: [...], max_source_out: float, max_source_out_frame: int}."""
    reqs = {}
    shots = editing_plan.get("shots") or []
    fps = float(editing_plan.get("fps") or 24.0)
    for sh in shots:
        cid = sh.get("clip_id")
        if not cid:
            continue
        r = reqs.setdefault(cid, {"shots": [], "max_source_out": 0.0, "max_source_out_frame": 0})
        sid = sh.get("id") or sh.get("shot_id")
        if sid and sid not in r["shots"]:
            r["shots"].append(sid)
        sout = sh.get("source_out")
        sout_f = sh.get("source_out_frame")
        if sout is None and sout_f is not None:
            sout = float(sout_f) / fps
        if sout is not None:
            r["max_source_out"] = max(r["max_source_out"], float(sout))
        if sout_f is not None:
            r["max_source_out_frame"] = max(r["max_source_out_frame"], int(sout_f))
    return reqs


def _keyframe_info(img_store, clip_id, view="start"):
    slot = f"clip:{clip_id}:{view}"
    s = img_store.slot(slot)
    if not s or not s.get("chosen"):
        return None
    im = img_store.data["images"].get(s["chosen"])
    if not im:
        return None
    # Prefer original full-quality keyframe or video_ready copy (both exist in P4)
    vr = im.get("video_ready") or {}
    vp = img_store.abs(vr["path"]) if vr.get("path") else None
    p = vp if (vp and vp.exists()) else img_store.abs(im["path"])
    if not p.exists():
        return None
    return {
        "slot": slot, "image_id": im["id"], "path": str(p),
        "sha256": vr.get("sha256") if (vp and vp.exists()) else im.get("sha256"),
        "accepted": bool(s.get("accepted")), "locked": bool(s.get("locked")),
        "status": s.get("status"),
        "procedural": im.get("model") == "procedural",
        "procedural_spec": im.get("procedural"),
    }


def compose_video_prompt(neutral, bible=None, mode="i2v"):
    """Build clean English motion prompt for I2V / T2V without hallucinated text overlays."""
    kf = (neutral.get("keyframe_prompt_en") or "").strip()
    mp = (neutral.get("motion_prompt_en") or "").strip()
    kf_clean, _ = CC.without_requested_text(kf)
    mp_clean, _ = CC.without_requested_text(mp)
    if mode == "t2v":
        base = f"{kf_clean} {mp_clean}".strip()
    else:
        # For I2V: focus on motion while keeping core scene/style cue concise
        base = f"{mp_clean} {kf_clean}".strip() if mp_clean else kf_clean
    if "no text" not in base.lower():
        base = base.rstrip(". ") + ". No text, no subtitles, no watermark."
    if int(neutral.get("height") or 0) > int(neutral.get("width") or 0):  # 1.0.1: native vertical clip
        fr = FMT.framing_en("9:16")
        if fr not in base:
            base = base.rstrip() + " " + fr
    return base.strip()


def build_plan(exp, img_store, video_store=None, profile="standard", overrides=None):
    """Build one video job per unique CLIP_ID (never per editing shot)."""
    budget = (exp["queue"].get("config") or {}).get("budget") or {}
    ep_reqs = editing_plan_requirements(exp["editing_plan"])
    seen = set()
    jobs = []
    ep_clips = {c.get("id"): c for c in exp["editing_plan"].get("clips") or []}
    # 1.0.20: natural camera moves rotate over the singing shots in timeline order (no move twice in a row)
    first_use = {}
    for sh in exp["editing_plan"].get("shots") or []:
        if sh.get("clip_id") and sh["clip_id"] not in first_use:
            first_use[sh["clip_id"]] = float(sh.get("start") or sh.get("start_frame") or 0)
    a2v_ids = sorted((cid for cid, c in ep_clips.items() if A2V.is_a2v(c)), key=lambda x: (first_use.get(x, 1e9), x))
    cam_over = {cid: (video_store.clip(cid) or {}).get("a2v_camera") for cid in a2v_ids} if video_store else {}
    a2v_camera = A2V.camera_moves(a2v_ids, cam_over)

    for c in exp["queue"].get("clips") or []:
        n = c["neutral"]
        if is_bank_material(n):
            continue
        cid = n["clip_id"]
        if cid in seen:
            continue  # guarantee 1 clip per unique CLIP_ID
        seen.add(cid)

        vclip = video_store.clip(cid) if video_store else None
        per_clip_ov = dict(overrides or {})
        if vclip and vclip.get("override"):
            per_clip_ov.update({k: v for k, v in vclip["override"].items() if v is not None})
        # 1.0.15: a singing shot is generated directly by LTX-2.5 A2V (never a plain take followed by MuseTalk)
        a2v = A2V.is_a2v(n) and not (vclip or {}).get("lipsync_waived")

        req_ep = ep_reqs.get(cid) or {"shots": n.get("used_by_shots") or [], "max_source_out": 0.0}
        min_dur = max(float(req_ep.get("max_source_out") or 0.0), 0.0) or None
        req_dur = float(n.get("duration_seconds") or budget.get("clip_seconds") or 5.0)
        req_w = int(n.get("width") or budget.get("width") or 1280)
        req_h = int(n.get("height") or budget.get("height") or 720)
        req_fps = int(n.get("fps") or budget.get("fps") or 24)

        start_kf = _keyframe_info(img_store, cid, "start")
        end_kf = _keyframe_info(img_store, cid, "end")

        # Determine procedural vs AI (respecting force_ai override)
        force_ai = bool(a2v or per_clip_ov.get("force_ai") or (vclip and vclip.get("force_ai")))
        p4_kind, p4_det = CC.material_of({
            "clip_id": cid, "image_prompt_en": n.get("keyframe_prompt_en"),
            "video_prompt_en": n.get("motion_prompt_en"), "material": n.get("material"),
        })
        p4_mat = {"kind": p4_kind, **p4_det} if p4_kind != "generated" else (start_kf.get("procedural_spec") if start_kf and start_kf.get("procedural") else None)
        is_proc, proc_spec, proc_reason = PROC.classify_procedural(n, p4_material=p4_mat, force_ai=force_ai)

        if is_proc:
            dur_proc = max(req_dur, min_dur or 0.0)
            jobs.append({
                "clip_id": cid,
                "scene_id": n.get("scene_id"),
                "used_by_shots": req_ep["shots"],
                "procedural": True,
                "procedural_spec": proc_spec,
                "procedural_reason_pl": proc_reason,
                "generator": "procedural",
                "profile": profile,
                "mode": "procedural",
                "prompt": n.get("motion_prompt_en") or n.get("keyframe_prompt_en") or "",
                "negative_prompt": "",
                "seed": int(per_clip_ov.get("seed") if per_clip_ov.get("seed") is not None else (n.get("seed") or 42)),
                "start_frame": start_kf["path"] if start_kf else None,
                "start_frame_sha256": start_kf["sha256"] if start_kf else None,
                "start_frame_accepted": True,  # procedural does not require AI keyframe acceptance
                "end_frame": None,
                "end_frame_sha256": None,
                "requires_keyframe": proc_spec.get("kind") in ("static_still", "ken_burns"),
                "min_required_duration": min_dur,
                "requested": {"profile": profile, "generator": "procedural", "width": req_w, "height": req_h, "fps": req_fps, "duration_seconds": dur_proc},
                "actual": {"generator": "procedural", "width": req_w, "height": req_h, "fps": req_fps, "duration_seconds": dur_proc, "num_frames": int(round(dur_proc * req_fps))},
                "camera_movement": n.get("camera_movement") or "",
                "description_pl": n.get("description_pl") or "",
                "priority": int((vclip or {}).get("priority", 0)),
            })
            continue

        if a2v:
            tier = per_clip_ov.get("resolution_tier") or PROF.PROFILES.get(profile, {}).get("resolution_tier") or "480p"
            per_clip_ov.update(generator=A2V.GENERATOR, stages=A2V.STAGES, fps=A2V.FPS, offload=A2V.OFFLOAD,
                               tiled_vae=True, use_end_frame=False, resolution_tier=tier,
                               duration_seconds=max(req_dur, min_dur or 0.0))
            per_clip_ov.pop("width", None)
            per_clip_ov.pop("height", None)
        resolved = PROF.resolve_params(
            profile_name="standard" if a2v and profile == "preview" else profile, req_width=req_w, req_height=req_h,
            req_duration=req_dur, req_fps=req_fps, min_duration=min_dur, overrides=per_clip_ov,
        )
        act = resolved["actual"]
        use_end = bool(act.get("use_end_frame") and end_kf)
        mode = "flf2v" if (start_kf and use_end) else ("i2v" if start_kf else "t2v")
        custom_prompt = per_clip_ov.get("prompt") or (vclip or {}).get("custom_prompt")
        prompt = custom_prompt if custom_prompt else compose_video_prompt(n, exp["bible"], mode=mode)
        neg = per_clip_ov.get("negative_prompt") or n.get("negative_prompt_en") or None
        seed = int(per_clip_ov["seed"]) if per_clip_ov.get("seed") is not None else int(n.get("seed") or 42)
        a2v_job = None
        if a2v:
            mode, use_end = "a2v", False
            pc = ep_clips.get(cid) or {}
            binding = n.get("audio_binding") or pc.get("audio_binding") or {}
            legacy_sha = None
            if not custom_prompt:
                prompt = A2V.prompt({**pc, **n}, pc.get("music"), camera=a2v_camera.get(cid))
                legacy_sha = prompt_sha(A2V.prompt({**pc, **n}, pc.get("music")))
            neg = ", ".join(x for x in (neg or VW.LTX_NEG_DEFAULT, A2V.NEGATIVE_EXTRA) if x)
            a2v_job = {
                "start_s": float(binding.get("start_s") if binding.get("start_s") is not None else pc.get("anchor_s") or 0.0),
                "audio_sha256": binding.get("audio_sha256"),
                "offset_ms": float((vclip or {}).get("a2v_offset_ms") or 0.0),
                "use_isolated_vocals": bool(pc.get("lipsync_use_isolated_vocals",
                                                   n.get("lipsync_use_isolated_vocals", True))),
                "tier": per_clip_ov["resolution_tier"],
                "camera": a2v_camera.get(cid) if not custom_prompt else None,
                # an existing take made with the 1.0.15 prompt (no camera move) is not invalidated by the new move
                "legacy_prompt_sha256": legacy_sha,
            }

        jobs.append({
            "clip_id": cid,
            "scene_id": n.get("scene_id"),
            "used_by_shots": req_ep["shots"],
            "procedural": False,
            "procedural_spec": None,
            "procedural_reason_pl": proc_reason,
            "generator": act["generator"],
            "profile": profile,
            "mode": mode,
            "prompt": prompt,
            "negative_prompt": neg,
            "seed": seed,
            "start_frame": start_kf["path"] if start_kf else None,
            "start_frame_sha256": start_kf["sha256"] if start_kf else None,
            "start_frame_accepted": bool(start_kf and start_kf.get("accepted")),
            "end_frame": end_kf["path"] if (use_end and end_kf) else None,
            "end_frame_sha256": end_kf["sha256"] if (use_end and end_kf) else None,
            "requires_keyframe": mode != "t2v",
            "a2v": a2v_job,
            "min_required_duration": min_dur,
            "requested": resolved["requested"],
            "actual": act,
            "camera_movement": n.get("camera_movement") or "",
            "description_pl": n.get("description_pl") or "",
            "priority": int((vclip or {}).get("priority", 0)),
            # 1.0.3 + 1.0.6: band performance shots — vocal_mode, audio_binding & LTX Audio-to-Video excerpt
            "shot_kind": n.get("shot_kind") or "narrative",
            "performance_venue": n.get("performance_venue"),
            "vocal_mode": n.get("vocal_mode"),
            "vocalist_mouth_visible": n.get("vocalist_mouth_visible"),
            "audio_binding": n.get("audio_binding"),
            "sync_confidence": n.get("sync_confidence"),
            "bank_clip_id": n.get("bank_clip_id"),
            "bank_band_id": n.get("bank_band_id"),
            "audio_sync": (
                n.get("audio_sync")
                or (
                    n.get("audio_binding")
                    if (
                        n.get("vocal_mode") in ("singing", "spoken", "whispered")
                        and (not n.get("lipsync_required") or n.get("lipsync_engine") == "ltx_a2v")
                    )
                    else None
                )
            ) if str(act["generator"]).startswith("ltx25") and not a2v else None,
        })

    return jobs


def order_jobs(jobs):
    """Sort jobs: highest priority first, procedural before AI, then grouped by generator to avoid swaps."""
    return sorted(
        jobs,
        key=lambda j: (-int(j.get("priority", 0)), 0 if j["procedural"] else 1, j["generator"], j["clip_id"]),
    )
