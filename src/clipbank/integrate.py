"""1.0.6: Production integration for the Global Band Clip Bank.

Searches the bank first, matches orientation (16:9 vs 9:16 strictly), band,
venue, genre/style, instruments, vocal_mode (no_vocals only), tempo and framing,
and links matched clips into the project via hardlinks without consuming new AI
generation budget.
"""
from __future__ import annotations

from pathlib import Path

from src.clipbank.store import ClipBank, aspect_from_dims, default_bank


BANK_DEFAULTS = {
    "use_clip_bank": False,
    "clip_bank_band_id": "auto",
    "clip_bank_max_share": 0.5,       # 0.0..1.0 (0-100% of band screen time)
    "clip_bank_generate_missing": True,
    "clip_bank_propose_save": True,
}


def bank_settings(budget: dict | None) -> dict:
    b = budget or {}
    out = {k: b.get(k, v) for k, v in BANK_DEFAULTS.items()}
    try:
        ms = float(out["clip_bank_max_share"])
        if ms > 1.0:
            ms /= 100.0
        out["clip_bank_max_share"] = round(min(1.0, max(0.0, ms)), 4)
    except (TypeError, ValueError):
        out["clip_bank_max_share"] = 0.5
    out["use_clip_bank"] = bool(out["use_clip_bank"])
    out["clip_bank_generate_missing"] = bool(out["clip_bank_generate_missing"])
    out["clip_bank_propose_save"] = bool(out["clip_bank_propose_save"])
    return out


def apply_bank_to_performance(
    perf_clips: list[dict],
    shots: list[dict],
    ctx: dict,
    budget: dict | None,
    bank: ClipBank | None = None,
    project_id: str = "",
) -> dict:
    """Match non-vocal performance clips against ClipBank before AI generation.

    Matched clips get ``material="clip_bank"``, ``bank_clip_id``, ``bank_band_id``,
    ``bank_file_path`` and do NOT consume new AI generation budget while still
    counting toward planned band screen time.
    """
    st = bank_settings(budget)
    if not st["use_clip_bank"] or st["clip_bank_max_share"] <= 0.0 or not perf_clips:
        return {"enabled": False, "matched": 0, "band_id": None, "bank_share_planned": 0.0, "ai_budget_saved": 0}

    bank = bank or default_bank()
    b = budget or {}
    aspect = b.get("aspect") or aspect_from_dims(b.get("width") or 1280, b.get("height") or 720)
    facts = (ctx or {}).get("facts") or {}
    genre = str(facts.get("genre_en") or "")
    bpm = facts.get("bpm")

    # Select ONE band (never mix musicians from different bands)
    req_band = st["clip_bank_band_id"]
    if not req_band or req_band == "auto":
        venues = sorted({c.get("performance_venue") or ("concert" if c.get("shot_kind") == "performance_concert" else "studio")
                         for c in perf_clips})
        sel = bank.select_band(aspect=aspect, genre=genre, venues=venues)
        band_id = sel["band_id"] if sel else None
    else:
        band_id = req_band if bank.get_band(req_band) else None

    if not band_id:
        return {"enabled": True, "matched": 0, "band_id": None, "bank_share_planned": 0.0, "ai_budget_saved": 0}

    # Total planned performance screen time (frames)
    shot_frames_by_clip: dict[str, int] = {}
    total_perf_frames = 0
    for s in shots or []:
        if (s.get("shot_kind") or "narrative") != "narrative" and s.get("clip_id"):
            df = int(s["end_frame"]) - int(s["start_frame"])
            shot_frames_by_clip[s["clip_id"]] = shot_frames_by_clip.get(s["clip_id"], 0) + df
            total_perf_frames += df

    max_bank_frames = total_perf_frames * st["clip_bank_max_share"]
    used_bank_frames = 0
    used_bank_cids: set[str] = set()
    matched = 0

    for c in perf_clips:
        if c.get("vocal_mode") != "no_vocals" or c.get("audio_binding"):
            continue  # vocal-synced clips NEVER come from universal bank
        c_frames = shot_frames_by_clip.get(c["id"], 0)
        if total_perf_frames > 0 and used_bank_frames > 0 and (used_bank_frames + c_frames) > max_bank_frames + 1e-6:
            continue
        venue = c.get("performance_venue") or ("concert" if c.get("shot_kind") == "performance_concert" else "studio")
        cands = bank.match_clips(
            aspect=aspect,
            band_id=band_id,
            venue=venue,
            genre=genre,
            framing=c.get("framing"),
            bpm=bpm,
            min_duration=float(c.get("duration_seconds") or 0.0) * 0.7,
            exclude_clip_ids=used_bank_cids,
            project_id=project_id,
            limit=3,
        )
        if not cands:
            continue
        pick = cands[0]
        used_bank_cids.add(pick["clip_id"])
        used_bank_frames += c_frames
        matched += 1
        c["material"] = "clip_bank"
        c["bank_clip_id"] = pick["clip_id"]
        c["bank_band_id"] = band_id
        c["bank_file_path"] = pick["file_path"]
        c["consumes_ai_budget"] = False

    return {
        "enabled": True,
        "band_id": band_id,
        "aspect": aspect,
        "matched": matched,
        "matched_bank_clip_ids": sorted(used_bank_cids),
        "bank_share_planned": round(used_bank_frames / max(1, total_perf_frames), 4),
        "ai_budget_saved": matched,
        "generate_missing": st["clip_bank_generate_missing"],
    }


def materialize_bank_clips(
    project_dir: str | Path,
    clips: list[dict],
    bank: ClipBank | None = None,
) -> list[dict]:
    """Hardlink matched ClipBank clips into ``project_dir/assets/videos/`` and register in VideoAssetStore."""
    from datetime import datetime, timezone
    from src.videogen import assets as VID_A
    from src.videogen import procedural as PROC
    pdir = Path(project_dir)
    bank = bank or default_bank()
    store = VID_A.VideoAssetStore(pdir)
    linked = []
    for c in clips or []:
        bcid = c.get("bank_clip_id")
        if not bcid:
            continue
        cid = c.get("id") or c.get("clip_id")
        if not cid:
            continue
        bc = bank.get_clip(bcid)
        if not bc:
            continue
        ext = "." + (bc.get("format") or "mp4").lstrip(".")
        with store.transaction():
            cslot = store.ensure_clip(cid)
            vid = store.next_version_id(cid)
            dest = store.root / f"{vid}{ext}"
            res = bank.link_to_project(bcid, dest, project_id=pdir.name, project_clip_id=cid)
            meta_probe = PROC.probe_video(dest)
            rel = store.rel(dest)
            rec = {
                "version_id": vid,
                "clip_id": cid,
                "path": rel,
                "sha256": bc["sha256"],
                "size_bytes": dest.stat().st_size,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "generator": "clip_bank",
                "profile": "clip_bank",
                "mode": "clip_bank",
                "prompt": bc.get("prompt") or "",
                "seed": bc.get("seed") or 0,
                "width": meta_probe["width"] or bc.get("width") or 0,
                "height": meta_probe["height"] or bc.get("height") or 0,
                "fps": meta_probe["fps"] or bc.get("fps") or 24.0,
                "duration_seconds": meta_probe["duration_seconds"] or bc.get("duration_seconds") or 0.0,
                "num_frames": meta_probe["num_frames"],
                "procedural": False,
                "shot_kind": c.get("shot_kind") or ("performance_concert" if bc["venue"] == "concert" else "performance_studio"),
                "vocal_mode": "no_vocals",
                "bank_clip_id": bcid,
                "bank_band_id": bc["band_id"],
                "link_mode": res["link_mode"],
                "status": "done",
                "accepted": True,
            }
            store.data["videos"][vid] = rec
            cslot.setdefault("versions", []).append(vid)
            cslot["chosen"] = vid
            cslot["status"] = "done"
            cslot["accepted"] = True
            store._recompute_ready(cslot)
            store.save()
        linked.append({"clip_id": cid, "bank_clip_id": bcid, "link_mode": res["link_mode"], "path": str(dest)})
    return linked
