"""Source material loader and validator for P6 Automatic Video Editing (§1, §2, §13).

Loads all existing P1–P5 artifacts from a project directory without modifying
any original source files or triggering regeneration:
  - analysis.json (P1)
  - lyrics/lyrics_alignment.json (P2)
  - director/versions/v###/{storyboard,editing_plan,visual_bible,generation_queue,screenplay}.json (P3)
  - assets/image_assets.json + assets/image_queue.json (P4)
  - assets/video_assets.json (P5)
  - original audio file
"""
import json
from dataclasses import dataclass, field
from pathlib import Path

from src import paths
from src.editing import timeline as TL


def latest_director_version_dir(project_dir: Path, version: str | None = None) -> Path:
    vroot = Path(project_dir) / "director" / "versions"
    if version:
        d = vroot / version
        if not d.exists():
            raise FileNotFoundError(f"Brak wersji Reżysera {version} w {vroot}")
        return d
    if not vroot.exists():
        raise FileNotFoundError(f"Brak katalogu wersji Reżysera: {vroot}")
    vers = sorted(p for p in vroot.iterdir() if p.is_dir() and p.name.startswith("v"))
    if not vers:
        raise FileNotFoundError(f"Brak wyeksportowanych wersji P3 w {vroot}")
    return vers[-1]


def _load_json(path: Path, required: bool = True) -> dict | None:
    if not path.exists():
        if required:
            raise FileNotFoundError(f"Brak wymaganego pliku projektu: {path}")
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_audio_path(project_dir: Path, analysis: dict | None) -> Path | None:
    """Resolve the original music audio path from analysis.json (relative to ROOT or absolute)."""
    if not analysis:
        return None
    a = analysis.get("audio") or {}
    raw = a.get("path")
    if not raw:
        return None
    p = Path(raw)
    if p.exists():
        return p
    cand = paths.ROOT / raw
    if cand.exists():
        return cand
    cand2 = Path(project_dir) / raw
    if cand2.exists():
        return cand2
    return p


def collect_text_overlays(
    generation_queue: dict | None,
    storyboard: dict | None,
    image_assets: dict | None,
    image_queue: dict | None,
) -> dict[str, list[str]]:
    """Collect existing ``text_overlay`` strings per CLIP_ID from P3/P4/P5 metadata."""
    overlays: dict[str, list[str]] = {}

    def _add(cid: str, val):
        if not cid or not val:
            return
        items = val if isinstance(val, list) else [val]
        dst = overlays.setdefault(cid, [])
        for it in items:
            s = str(it).strip()
            if s and s not in dst:
                dst.append(s)

    if generation_queue:
        for entry in generation_queue.get("clips") or []:
            n = entry.get("neutral") or entry
            cid = n.get("clip_id") or n.get("id")
            _add(cid, entry.get("text_overlay") or n.get("text_overlay"))

    if storyboard:
        for sh in storyboard.get("shots") or []:
            _add(sh.get("clip_id"), sh.get("text_overlay"))

    if image_assets:
        for slot_id, slot in (image_assets.get("slots") or {}).items():
            if slot.get("text_overlay") and slot_id.startswith("clip:"):
                parts = slot_id.split(":")
                if len(parts) >= 2:
                    _add(parts[1], slot.get("text_overlay"))
        for img in (image_assets.get("images") or {}).values():
            if img.get("text_overlay"):
                slot_id = img.get("slot_id") or ""
                if slot_id.startswith("clip:"):
                    parts = slot_id.split(":")
                    if len(parts) >= 2:
                        _add(parts[1], img.get("text_overlay"))
                elif img.get("clip_id"):
                    _add(img["clip_id"], img.get("text_overlay"))

    if image_queue:
        for jid, job in (image_queue.get("jobs") or {}).items():
            if job.get("text_overlay"):
                cid = job.get("clip_id")
                if not cid and jid.startswith("clip:"):
                    parts = jid.split(":")
                    if len(parts) >= 2:
                        cid = parts[1]
                _add(cid, job.get("text_overlay"))

    return overlays


@dataclass
class ProjectBundle:
    project_dir: Path
    director_version: str
    director_dir: Path
    audio_path: Path | None
    audio_probe: dict | None
    analysis: dict
    lyrics_alignment: dict | None
    storyboard: dict
    editing_plan: dict
    visual_bible: dict
    screenplay: dict | None
    generation_queue: dict
    image_assets: dict | None
    image_queue: dict | None
    video_assets: dict
    text_overlays_by_clip: dict[str, list[str]] = field(default_factory=dict)
    clip_neutral_by_id: dict[str, dict] = field(default_factory=dict)
    clip_probes: dict[str, dict] = field(default_factory=dict)
    clip_paths: dict[str, Path] = field(default_factory=dict)
    vocal_timeline: dict | None = None


def load_project_bundle(project_dir: str | Path, version: str | None = None, probe_clips: bool = True) -> ProjectBundle:
    """Load all P1–P5 artifacts for editing and probe audio + existing video clips."""
    pdir = Path(project_dir)
    ddir = latest_director_version_dir(pdir, version=version)

    analysis = _load_json(pdir / "analysis.json", required=True)
    lyrics = _load_json(pdir / "lyrics" / "lyrics_alignment.json", required=False)
    storyboard = _load_json(ddir / "storyboard.json", required=True)
    editing_plan = _load_json(ddir / "editing_plan.json", required=True)
    visual_bible = _load_json(ddir / "visual_bible.json", required=True)
    screenplay = _load_json(ddir / "screenplay.json", required=False)
    generation_queue = _load_json(ddir / "generation_queue.json", required=True)
    if any(c.get("bank_clip_id") for c in editing_plan.get("clips") or []):
        from src.clipbank.integrate import install_plan
        install_plan(pdir, editing_plan)
    image_assets = _load_json(pdir / "assets" / "image_assets.json", required=False)
    image_queue = _load_json(pdir / "assets" / "image_queue.json", required=False)
    video_assets = _load_json(pdir / "assets" / "video_assets.json", required=False) or {
        "clips": {}, "videos": {},
    }

    audio_path = resolve_audio_path(pdir, analysis)
    audio_probe = None
    if audio_path and audio_path.exists():
        audio_probe = TL.probe_media(audio_path)

    clip_neutral = {}
    for entry in generation_queue.get("clips") or []:
        n = entry.get("neutral") or entry
        cid = n.get("clip_id") or n.get("id")
        if cid:
            clip_neutral[cid] = n

    clip_paths: dict[str, Path] = {}
    clip_probes: dict[str, dict] = {}
    videos_map = video_assets.get("videos") or {}
    for cid, cmeta in (video_assets.get("clips") or {}).items():
        vid = cmeta.get("chosen")
        vrec = videos_map.get(vid) if vid else None
        if not vrec or not vrec.get("path"):
            continue
        vp = pdir / vrec["path"]
        clip_paths[cid] = vp
        if probe_clips and vp.exists():
            try:
                clip_probes[cid] = TL.probe_media(vp)
            except Exception as exc:
                clip_probes[cid] = {"error": str(exc), "path": str(vp), "has_video": False, "video": None}

    overlays = collect_text_overlays(generation_queue, storyboard, image_assets, image_queue)
    try:
        from src.lyrics import vocal_timeline as VT
        vtl = VT.load_or_build(pdir, analysis=analysis, alignment=lyrics)
    except Exception:
        vtl = None

    return ProjectBundle(
        project_dir=pdir,
        director_version=ddir.name,
        director_dir=ddir,
        audio_path=audio_path,
        audio_probe=audio_probe,
        analysis=analysis,
        lyrics_alignment=lyrics,
        storyboard=storyboard,
        editing_plan=editing_plan,
        visual_bible=visual_bible,
        screenplay=screenplay,
        generation_queue=generation_queue,
        image_assets=image_assets,
        image_queue=image_queue,
        video_assets=video_assets,
        text_overlays_by_clip=overlays,
        clip_neutral_by_id=clip_neutral,
        clip_probes=clip_probes,
        clip_paths=clip_paths,
        vocal_timeline=vtl,
    )


def validate_sources(
    bundle: ProjectBundle,
    shots: list[dict] | None = None,
    fps=None,
    allow_draft: bool = False,
    allow_missing_placeholder: bool = False,
) -> dict:
    """Validate audio, clips, acceptance status, file integrity, and duration sufficiency.

    Returns a structured report distinguishing:
      - ``blocking_errors``: prevent final export (or even draft if audio/corrupt missing without consent)
      - ``draft_only_issues``: e.g., unaccepted clips (blocked for final export, allowed when ``allow_draft=True``)
      - ``warnings``: non-blocking QC warnings, stale flags, etc.
      - ``clip_status``: per-clip diagnostic dict
    """
    shots = shots if shots is not None else (bundle.editing_plan.get("shots") or [])
    target_fps = TL.parse_rational(fps or bundle.editing_plan.get("fps") or 24)

    blocking: list[dict] = []
    draft_issues: list[dict] = []
    warnings: list[dict] = []
    clip_status: dict[str, dict] = {}

    if not bundle.audio_path or not bundle.audio_path.exists():
        blocking.append({
            "kind": "missing_audio",
            "message_pl": f"Brak oryginalnego pliku audio: {bundle.audio_path}",
        })
    elif not bundle.audio_probe or not bundle.audio_probe.get("has_audio"):
        blocking.append({
            "kind": "invalid_audio",
            "message_pl": f"Uszkodzony lub pozbawiony strumienia audio plik: {bundle.audio_path}",
        })

    used_cids = sorted({s["clip_id"] for s in shots if s.get("clip_id")})
    clips_map = (bundle.video_assets.get("clips") or {})
    videos_map = (bundle.video_assets.get("videos") or {})

    # Compute max required output frames per clip across shots
    max_req_by_clip: dict[str, int] = {}
    for s in shots:
        cid = s.get("clip_id")
        if not cid:
            continue
        dur_f = int(s.get("duration_frames") or (int(s["end_frame"]) - int(s["start_frame"])))
        spd = float(s.get("speed") or 1.0)
        # Store max output frames * speed (adjusted with actual source_fps below)
        max_req_by_clip[cid] = max(max_req_by_clip.get(cid, 0), dur_f)

    for cid in used_cids:
        cmeta = clips_map.get(cid)
        vid = cmeta.get("chosen") if cmeta else None
        vrec = videos_map.get(vid) if vid else None
        vp = bundle.clip_paths.get(cid)
        probe = bundle.clip_probes.get(cid)
        planned = bundle.clip_neutral_by_id.get(cid) or {}
        if planned.get("material") == "bank_unavailable" or (planned.get("bank_clip_id") and
                (vrec or {}).get("bank_clip_id") != planned["bank_clip_id"]):
            blocking.append({"kind": "bank_material_missing", "clip_id": cid,
                             "message_pl": planned.get("bank_blocked_pl") or f"{cid}: dobierz ponownie klipy z banku."})
            continue

        st = {
            "clip_id": cid,
            "exists": bool(vp and vp.exists()),
            "valid_video": bool(probe and probe.get("has_video") and (probe.get("video") or {}).get("num_frames", 0) > 0),
            "status": (cmeta or {}).get("status", "missing"),
            "accepted": bool((cmeta or {}).get("accepted")),
            "locked": bool((cmeta or {}).get("locked")),
            "production_ready": bool((cmeta or {}).get("production_ready")),
            "procedural": bool((vrec or {}).get("procedural")),
            "qc_warnings": list(((vrec or {}).get("qc") or {}).get("warnings_pl") or []),
            "issues": [],
        }

        if not cmeta or not vid or not vp or not vp.exists():
            msg = f"{cid}: brak wygenerowanego pliku wideo."
            st["issues"].append("missing_file")
            item = {"kind": "missing_clip", "clip_id": cid, "message_pl": msg}
            if allow_missing_placeholder:
                warnings.append(item)
            else:
                blocking.append(item)
        elif not st["valid_video"]:
            err_detail = (probe or {}).get("error", "0 klatek")
            msg = f"{cid}: uszkodzony plik wideo ({err_detail})."
            st["issues"].append("corrupted_video")
            item = {"kind": "corrupted_clip", "clip_id": cid, "message_pl": msg}
            if allow_missing_placeholder:
                warnings.append(item)
            else:
                blocking.append(item)
        else:
            v = probe["video"]
            src_fps = TL.parse_rational(v["fps_rational"])
            st["width"] = v["width"]
            st["height"] = v["height"]
            st["fps_rational"] = v["fps_rational"]
            st["num_frames"] = v["num_frames"]
            st["duration_seconds"] = v["stream_duration"]
            # Check duration against longest shot using this clip
            req_out_f = max_req_by_clip.get(cid, 0)
            req_src_f = TL.map_source_frames_for_output(req_out_f, target_fps, src_fps, speed=1.0)
            if req_src_f > v["num_frames"]:
                msg = (
                    f"{cid}: klip ma {v['num_frames']} kl. ({v['stream_duration']:.2f} s @ {v['fps_rational']} FPS), "
                    f"a najdłuższe ujęcie wymaga {req_src_f} kl. źródłowych ({req_out_f / float(target_fps):.2f} s)."
                )
                st["issues"].append("clip_too_short")
                blocking.append({"kind": "clip_too_short", "clip_id": cid, "message_pl": msg,
                                 "available_frames": v["num_frames"], "required_frames": req_src_f})

            if not st["accepted"] or not st["production_ready"]:
                msg = f"{cid}: materiał niezaakceptowany do produkcji (status={st['status']}, accepted={st['accepted']})."
                st["issues"].append("unaccepted")
                draft_issues.append({"kind": "unaccepted_clip", "clip_id": cid, "status": st["status"], "message_pl": msg})

            if st["status"] in ("rejected", "failed", "needs_update"):
                msg = f"{cid}: status wymaga uwagi ({st['status']})."
                st["issues"].append(f"status_{st['status']}")
                draft_issues.append({"kind": "clip_status_not_ready", "clip_id": cid, "status": st["status"], "message_pl": msg})

            if st["qc_warnings"]:
                warnings.append({
                    "kind": "qc_warning", "clip_id": cid,
                    "message_pl": f"{cid}: ostrzeżenia VideoQC ({len(st['qc_warnings'])}): " + "; ".join(st["qc_warnings"][:2]),
                })

        clip_status[cid] = st

    can_export_final = (len(blocking) == 0 and len(draft_issues) == 0)
    can_export_draft = (len(blocking) == 0)
    ready_to_export = can_export_draft if allow_draft else can_export_final

    return {
        "can_export_final": can_export_final,
        "can_export_draft": can_export_draft,
        "ready_to_export": ready_to_export,
        "allow_draft": allow_draft,
        "allow_missing_placeholder": allow_missing_placeholder,
        "used_clips_count": len(used_cids),
        "accepted_clips_count": sum(1 for c in clip_status.values() if c["accepted"]),
        "missing_clips_count": sum(1 for c in clip_status.values() if "missing_file" in c["issues"]),
        "corrupted_clips_count": sum(1 for c in clip_status.values() if "corrupted_video" in c["issues"]),
        "blocking_errors": blocking,
        "draft_only_issues": draft_issues,
        "warnings": warnings,
        "clip_status": clip_status,
    }
