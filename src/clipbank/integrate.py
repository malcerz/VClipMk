"""Plan and install accepted performance footage before image and video generation."""
from __future__ import annotations

from pathlib import Path
from collections import Counter, defaultdict
from math import floor

from src import paths
from src.clipbank.store import ClipBank, aspect_from_dims, default_bank


BANK_DEFAULTS = {
    "use_clip_bank": False,
    "clip_bank_band_id": "auto",
    "clip_bank_max_share": 0.5,       # 0.0..1.0 (0-100% of band screen time)
    "clip_bank_generate_missing": True,
    "clip_bank_propose_save": True,
}


def is_bank_material(clip):
    return bool(clip.get("bank_clip_id") or clip.get("material") == "bank_unavailable")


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


def inventory(ctx, budget, bank=None):
    """Resolve the band's identity and read its catalog before P3 plans or prompts."""
    st = bank_settings(budget)
    if not st["use_clip_bank"]:
        return None
    bank = bank or default_bank()
    b = budget or {}
    aspect = b.get("aspect") or aspect_from_dims(b.get("width") or 1280, b.get("height") or 720)
    req_band = st["clip_bank_band_id"]
    explicit = req_band not in (None, "", "auto")
    venue = b.get("band_venue") or "concert"
    facts = ctx.get("facts") or {}
    definition = (bank.get_band(req_band) if explicit else
                  bank.select_band(aspect=aspect, genre=facts.get("genre_en") or "",
                                   venues=None if venue == "mixed" else [venue]))
    clips = bank.list_clips(band_id=definition["band_id"]) if definition else []
    return {"band": definition, "requested": req_band, "explicit": explicit, "aspect": aspect, "clips": clips,
            "root": bank.root}


def band_bible(bible, catalog):
    """Use the verified definitions and paths of this band, including an empty Flow definition."""
    from src.director import performance as PERF
    band = catalog["band"] or {}
    refs = band.get("refs") or {}

    def item_with_refs(item, kind):
        prefix = item["id"]
        out = {}
        for key, rel in refs.items():
            if key == prefix or key.startswith(prefix + ":"):
                view = key.partition(":")[2] or "master"
            elif key.startswith(prefix + "_"):
                view = key[len(prefix) + 1:]
            elif key.startswith(f"{kind}:{prefix}:"):
                view = key.rsplit(":", 1)[-1]
            else:
                continue
            p = paths.ensure_inside(catalog["root"] / rel, "referencja Banku klipów")
            if p.is_file():
                out[view] = str(p)
        return {**item, "bank_refs": out}

    members = [item_with_refs(m, "char") for m in band.get("lineup") or []]
    venues = [item_with_refs({**v, "performance_venue": kind}, "loc") for kind, v in (
        ("concert", (band.get("venues") or {}).get("concert_stage")),
        ("studio", (band.get("venues") or {}).get("studio")),
    ) if v]
    story = {c["id"] for c in bible.get("characters") or [] if not c.get("performer")}
    story |= {l["id"] for l in bible.get("locations") or [] if not l.get("performance_venue")}
    if story.intersection(x["id"] for x in members + venues):
        raise ValueError("Identyfikatory zespołu w banku kolidują z postaciami lub miejscami fabuły.")
    data = PERF.merge_band(bible, members, venues, {
        "source": "clip_bank", "bank_band_id": band.get("band_id"), "name": band.get("name"),
        "lineup": [{**m, "role": m.get("band_role")} for m in members],
        "performance_style_en": band.get("style"),
    })
    if band.get("instruments"):
        data["band"]["instruments"] = band["instruments"]
    return data


def _venue(clip):
    return clip.get("performance_venue") or ("concert" if clip.get("shot_kind") == "performance_concert" else "studio")


def _allows_cutaway(clip):
    return (clip.get("vocal_mode") == "no_vocals" and not clip.get("audio_binding")
            and not clip.get("vocalist_mouth_visible") and (clip.get("audio_sync") or {}).get("source") != "vocals")


def _compatible(row, clip, catalog, uses):
    if row["band_id"] != (catalog["band"] or {}).get("band_id") or row["aspect"] != catalog["aspect"]:
        return False
    if not row["accepted"] or row["status"] != "accepted" or row["venue"] != _venue(clip):
        return False
    if any(s.get("shot_kind") and _venue(s) != row["venue"] for s in uses):
        return False
    if row["vocal_mode"] != "no_vocals" or not _allows_cutaway(clip):
        return False
    duration = max((float(s.get("source_out") or 0) for s in uses), default=0.0)
    if not duration:
        duration = float(clip.get("duration_seconds") or 0)
    return row["duration_seconds"] + 0.002 >= duration and Path(row["file_path"]).is_file()


def alternatives(clip, catalog, uses, ctx, preferred=None, counts=None):
    """Hard constraints followed by soft visual and musical preferences."""
    members = [m for m in (catalog["band"] or {}).get("lineup") or [] if m["id"] in (clip.get("member_ids") or [])]
    roles = {m.get("band_role") for m in members}
    instruments = {str(m.get("instrument_en") or "").lower() for m in members} - {""}
    facts = ctx.get("facts") or {}
    bpm = facts.get("bpm")
    counts = counts or {}

    def rank(row):
        score = 3 * (row["framing"] == clip.get("framing"))
        score += 2 * bool(roles.intersection(row["visible_musicians"]))
        score += 2 * bool(instruments.intersection(x.lower() for x in row["instruments"]))
        if isinstance(bpm, (int, float)) and bpm > 0 and row["bpm"]:
            score += max(0, 1 - min(abs(row["bpm"] * k / bpm - 1) for k in (0.5, 1, 2)) * 5)
        cid = row["clip_id"]
        return (cid != preferred, counts.get(cid, 0), -score, cid)

    return sorted((row for row in catalog["clips"] if _compatible(row, clip, catalog, uses)), key=rank)


def _within_cap(weights, cap):
    """Find the largest attainable screen time within the limit, in whole clip slots."""
    if sum(weights.values()) <= cap:
        return set(weights)
    reachable = {0: None}
    for cid, weight in weights.items():
        for size in tuple(reachable):
            if size + weight <= cap and size + weight not in reachable:
                reachable[size + weight] = (cid, size)
    selected = set()
    size = max(reachable)
    while size:
        cid, size = reachable[size]
        selected.add(cid)
    return selected


def apply_bank_to_performance(perf_clips, shots, ctx, budget, bank=None, project_id="", catalog=None, replacements=None):
    st = bank_settings(budget)
    catalog = catalog if catalog is not None else inventory(ctx, budget, bank)
    band = (catalog or {}).get("band") or {}
    uses = defaultdict(list)
    for shot in shots:
        uses[shot.get("clip_id")].append(shot)
    weights = {c["id"]: sum(s["end_frame"] - s["start_frame"] for s in uses[c["id"]]) for c in perf_clips}
    total = sum(weights.values())
    counts = Counter()
    candidates = {}
    cap = floor(total * st["clip_bank_max_share"] + 1e-6)
    if catalog and st["clip_bank_max_share"] > 0:
        candidates = {c["id"]: alternatives(c, catalog, uses[c["id"]], ctx) for c in perf_clips}
    selected = _within_cap({cid: weights[cid] for cid, rows in candidates.items() if rows and weights[cid]}, cap)
    replacements = replacements or {}
    for c in perf_clips:
        cid = c["id"]
        for key in ("material", "bank_clip_id", "bank_band_id", "bank_file_path", "bank_original_path",
                    "bank_origin", "bank_framing", "bank_instruments", "bank_musician_refs",
                    "bank_required_seconds", "consumes_ai_budget", "bank_blocked_pl"):
            c.pop(key, None)
        if cid in selected:
            rows = alternatives(c, catalog, uses[cid], ctx, preferred=replacements.get(cid), counts=counts)
            pick = rows[0]
            counts[pick["clip_id"]] += 1
            c.update(material="clip_bank", bank_clip_id=pick["clip_id"], bank_band_id=pick["band_id"],
                     bank_file_path=pick["file_path"], bank_original_path=pick["original_path"],
                     bank_origin=pick["origin"], bank_framing=pick["framing"], bank_instruments=pick["instruments"],
                     bank_musician_refs=pick["musician_refs"], consumes_ai_budget=False,
                     bank_required_seconds=max((s.get("source_out") or 0 for s in uses[cid]), default=0) or c.get("duration_seconds"))
        elif catalog and (not st["clip_bank_generate_missing"] or (band or catalog["explicit"]) and not band.get("lineup")):
            reason = ("Wyłączono generowanie brakujących ujęć zespołu." if not st["clip_bank_generate_missing"] else
                      "Wybrany zespół nie ma zapisanej definicji muzyków. Uzupełnij skład lub dobierz zaakceptowany klip.")
            c.update(material="bank_unavailable", consumes_ai_budget=False, bank_blocked_pl=reason)

    rows = (catalog or {}).get("clips") or []
    oriented = [r for r in rows if r["aspect"] == catalog["aspect"]]
    accepted = [r for r in oriented if r["accepted"] and r["status"] == "accepted"]
    venues = {_venue(c) for c in perf_clips}
    at_venue = [r for r in accepted if r["venue"] in venues]
    silent_venues = {_venue(c) for c in perf_clips if _allows_cutaway(c)}
    compatible_vocals = [r for r in at_venue if r["vocal_mode"] == "no_vocals" and r["venue"] in silent_venues]
    reason = None
    if catalog and not selected:
        if st["clip_bank_max_share"] <= 0:
            reason = "Limit materiału z banku wynosi 0%."
        elif not perf_clips:
            reason = "Scenariusz nie zawiera ujęć zespołu."
        elif not band:
            reason = "Brak wybranego lub pasującego zespołu w banku."
        elif not oriented:
            reason = f"Zespół nie ma klipów w formacie {catalog['aspect']}."
        elif not accepted:
            statuses = Counter(r["status"] for r in oriented)
            reason = (f"Brak zaakceptowanych klipów w formacie {catalog['aspect']} "
                      f"(do akceptacji: {statuses['pending']}, odrzucone: {statuses['rejected']}).")
        elif not at_venue:
            reason = "Zaakceptowane klipy nie pasują do zaplanowanego miejsca występu."
        elif not compatible_vocals:
            reason = "Zaplanowane ujęcia wymagają innego trybu wokalnego niż zaakceptowane klipy w banku."
        elif not any(Path(r["file_path"]).is_file() for r in compatible_vocals):
            reason = "Brakuje plików MP4 zaakceptowanych klipów pasujących do miejsca i wokalu."
        elif any(candidates.values()):
            reason = "Żaden pasujący klip nie mieści się w limicie czasu ekranowego banku."
        else:
            reason = "Brak klipów pokrywających zakres źródłowy i miejsce wszystkich użyć danego ujęcia."
    used = sum(weights[cid] for cid in selected)
    total_frames = sum(s["end_frame"] - s["start_frame"] for s in shots)
    return {
        "enabled": catalog is not None, "band_id": band.get("band_id"), "aspect": (catalog or {}).get("aspect"),
        "matched": len(selected), "matched_bank_clip_ids": sorted(counts),
        "bank_share_planned": round(used / max(1, total), 4),
        "timeline_share": round(used / max(1, total_frames), 4),
        "ai_budget_saved": len(selected), "reason_pl": reason,
        "unavailable": sum(c.get("material") == "bank_unavailable" for c in perf_clips),
        "generate_missing": st["clip_bank_generate_missing"],
    }


def install_plan(project_dir, editing_plan):
    pdir = Path(project_dir)
    clips = editing_plan.get("clips") or []
    if not any(c.get("bank_clip_id") for c in clips) and not (pdir / "assets" / "video_assets.json").exists():
        return []
    aspect = (((editing_plan.get("config") or {}).get("budget") or {}).get("aspect"))
    return materialize_bank_clips(pdir, [{**c, "aspect": aspect} for c in clips])


def materialize_bank_clips(
    project_dir: str | Path,
    clips: list[dict],
    bank: ClipBank | None = None,
) -> list[dict]:
    """Install accepted working MP4s and their thumbnails. Keep all earlier versions."""
    from datetime import datetime, timezone
    from src.clipbank.store import _make_thumbnail, _safe_link_or_copy
    from src.videogen import assets as VID_A
    from src.videogen import procedural as PROC
    pdir = Path(project_dir)
    store = VID_A.VideoAssetStore(pdir)
    linked = []
    for c in clips or []:
        cid = c.get("id") or c.get("clip_id")
        if not cid:
            continue
        bcid = c.get("bank_clip_id")
        if not bcid:
            with store.transaction():
                slot = store.clip(cid)
                chosen = store.chosen_video(cid) or {}
                if chosen.get("bank_clip_id"):
                    slot.update(chosen=None, accepted=False, status="pending", production_ready=False)
                    store.save()
            continue
        bank = bank or default_bank()
        bc = bank.get_clip(bcid)
        if not bc or not _compatible(bc, c, {"band": {"band_id": c["bank_band_id"]},
                                              "aspect": c.get("aspect") or bc["aspect"]},
                                     [{"source_out": c.get("bank_required_seconds")}]):
            raise ValueError(f"{cid}: klip {bcid} jest niedostępny lub utracił zgodność. Dobierz ponownie klipy z banku.")
        ext = Path(bc["file_path"]).suffix
        with store.transaction():
            cslot = store.ensure_clip(cid)
            existing = next((v for uid in cslot["versions"] if (v := store.data["videos"].get(uid))
                             and v.get("bank_clip_id") == bcid and store.abs(v["path"]).is_file()), None)
            if existing and existing.get("thumbnail") and store.abs(existing["thumbnail"]).is_file():
                if cslot.get("chosen") != existing["version_id"] or not cslot["production_ready"]:
                    cslot.update(chosen=existing["version_id"], status="approved", accepted=True, requires_keyframe=False)
                    cslot.pop("stale_reason_pl", None)
                    store._recompute_ready(cslot)
                    store.save()
                continue
            vid = store.next_version_id(cid)
            dest = store.root / f"{vid}{ext}"
            thumb = store.root / "bank_thumbnails" / f"{bcid}.jpg"
            if not thumb.is_file():
                if bc.get("thumb_path"):
                    _safe_link_or_copy(Path(bc["thumb_path"]), thumb)
                elif not _make_thumbnail(Path(bc["file_path"]), thumb):
                    raise ValueError(f"{cid}: nie można odczytać miniatury z filmu banku.")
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
                "bank_origin": bc["origin"],
                "bank_original_path": bc["original_path"],
                "thumbnail": store.rel(thumb),
                "link_mode": res["link_mode"],
                "status": "approved",
                "accepted": True,
            }
            store.data["videos"][vid] = rec
            cslot.setdefault("versions", []).append(vid)
            cslot["chosen"] = vid
            cslot.update(status="approved", accepted=True, requires_keyframe=False)
            cslot.pop("stale_reason_pl", None)
            store._recompute_ready(cslot)
            store.save()
        linked.append({"clip_id": cid, "bank_clip_id": bcid, "link_mode": res["link_mode"], "path": str(dest)})
    return linked
