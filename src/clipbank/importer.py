"""1.0.7: Importer for Google Flow (Veo), ZIP, Google Takeout, folders, and Incoming/.

Flexible metadata extraction:
* Does NOT assume a rigid Google Flow manifest schema — tolerates flat/nested JSON,
  arrays or dicts (``clips``/``items``/``assets``/``generations``/``videos``/``outputs``),
  sidecar ``*.json`` files (Google Takeout style ``file.mp4.json`` or ``file.json``),
  and supports manual metadata overrides.
* Reads real width, height, aspect (16:9 vs 9:16), FPS, duration, codec and audio
  presence via ``ffprobe`` (inside ``ClipBank.add_clip``).
* Detects duplicates by SHA-256.
* Strips generated audio via stream copy (preserving the original file).
* Imports all external clips as ``status="pending"`` (``accepted=False``) so the user
  always reviews and accepts them before they can enter production.
* Never deletes source files and skips files still being downloaded.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path

from src import paths
from src.clipbank.store import ClipBank, detect_origin

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
ARCHIVE_EXTS = {".zip"}
TEMP_DOWNLOAD_EXTS = {".crdownload", ".part", ".tmp", ".download", ".partial", ".opdownload"}

_INSTR_PATTERNS = [
    ("electric guitar", r"\b(electric\s+guitar|guitarist|guitar)\b"),
    ("bass guitar", r"\b(bass\s+guitar|bassist|electric\s+bass|double\s+bass)\b"),
    ("drum kit", r"\b(drum\s*kit|drums|drummer|cymbals?|snare)\b"),
    ("keyboard", r"\b(keyboard|piano|organ|rhodes|keyboardist)\b"),
    ("synthesizer", r"\b(synth(?:esizer)?|pads?|modular)\b"),
    ("violin", r"\b(violin|fiddle|violinist)\b"),
    ("saxophone", r"\b(sax(?:ophone)?|saxophonist)\b"),
    ("microphone", r"\b(microphone|\bmic\b)\b"),
]


def is_file_ready(path: Path, stability_wait_s: float = 0.0) -> bool:
    """Return False if file is a partial download, empty, unreadable, or still actively growing."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return False
    low = p.name.lower()
    if any(low.endswith(ext) for ext in TEMP_DOWNLOAD_EXTS) or low.startswith("~$"):
        return False
    try:
        st1 = p.stat()
        if st1.st_size <= 0:
            return False
        if stability_wait_s > 0:
            time.sleep(min(stability_wait_s, 1.0))
            st2 = p.stat()
            if st2.st_size != st1.st_size or st2.st_mtime_ns != st1.st_mtime_ns:
                return False
        with open(p, "rb") as f:
            f.read(16)
        return True
    except OSError:
        return False


def _first_val(d: dict, keys: tuple[str, ...], default=None):
    for k in keys:
        if k in d and d[k] not in (None, "", []):
            return d[k]
    # Also check nested metadata / generation / params dicts
    for sub in ("metadata", "meta", "generation", "params", "parameters", "clip", "info", "flow"):
        sd = d.get(sub)
        if isinstance(sd, dict):
            for k in keys:
                if k in sd and sd[k] not in (None, "", []):
                    return sd[k]
    return default


def _as_list(v) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[,;]+", v) if x.strip()]
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, str) and x.strip():
                out.append(x.strip())
            elif isinstance(x, dict):
                nm = x.get("name") or x.get("id") or x.get("role") or x.get("instrument")
                if nm:
                    out.append(str(nm).strip())
        return out
    return []


def _positive(prompt: str) -> str:
    return re.sub(r"\b(?:never|no|avoid|do not|don't|without|negative prompt|forbidden)\b[^.!?\n]*",
                  "", prompt, flags=re.I)


def _infer_venue(raw_venue: str = "", prompt: str = "", filename: str = "") -> str:
    # 1. Explicit manifest location/venue field always wins over prompt text
    rv = (raw_venue or "").lower().strip()
    if rv:
        if any(k in rv for k in ("studio", "rehearsal", "live_room", "live room", "sala")):
            return "studio"
        if any(k in rv for k in ("concert", "stage", "live", "club", "stadium", "arena", "festival")):
            return "concert"
    # 2. Filename cues before prompt (prompt continuity rules often mention both 'concert and studio')
    fn = (filename or "").lower()
    if any(k in fn for k in ("studio", "rehearsal")):
        return "studio"
    if any(k in fn for k in ("stage", "concert")):
        return "concert"
    # 3. Prompt fallback
    txt = (prompt or "").lower()
    if any(k in txt for k in ("recording studio", "rehearsal room", "live room", "control room", "acoustic panel", "mixing console", "sala prób")):
        return "studio"
    return "concert"


def _infer_framing(raw_shot: str = "", prompt: str = "", filename: str = "") -> str:
    # Prioritize explicit shotType / shotLabel before broad prompt text (so 'bass_guitarist' isn't shadowed by 'full band' rules)
    rs = (raw_shot or "").lower().strip()
    if rs:
        if "full_band" in rs or "full band" in rs:
            return "full_band"
        if "drum" in rs or "perkusj" in rs:
            return "drums"
        if any(k in rs for k in ("guitarist", "bassist", "bass_guitar", "electric_guitar", "keyboardist", "synth", "single_musician", "solo")):
            return "single_musician"
        if "closeup" in rs or "close_up" in rs or "close-up" in rs:
            return "instrument_closeup"
        if "hand" in rs:
            return "hands"
        if "silhouette" in rs or "backlit" in rs:
            return "backlit_silhouette"
        if "rear_stage" in rs or "stage_pov" in rs:
            return "stage_pov"
        if "crowd" in rs or "audience" in rs:
            return "crowd_pov"
        if "control_room" in rs or "control room" in rs:
            return "control_room"
        if "gear" in rs:
            return "gear_detail"
    s = f"{raw_shot} {prompt} {filename}".lower()
    if any(k in s for k in ("drum", "perkusj")):
        return "drums"
    if any(k in s for k in ("close-up", "closeup", "close up", "zbliżen", "macro", "detail")):
        if any(k in s for k in ("hand", "finger", "fret", "dłoni")):
            return "hands"
        if any(k in s for k in ("amp", "pedal", "cable", "knob", "gear", "sprzęt")):
            return "gear_detail"
        return "instrument_closeup"
    if any(k in s for k in ("silhouette", "backlit", "sylwetk")):
        return "backlit_silhouette"
    if any(k in s for k in ("crowd", "audience", "widowni")):
        return "crowd_pov"
    if any(k in s for k in ("control room", "reżyserk")):
        return "control_room"
    if any(k in s for k in ("stage pov", "over the shoulder", "from behind")):
        return "stage_pov"
    if any(k in s for k in ("vocalist", "singer", "wokal")) and any(k in s for k in ("silent", "closed", "waiting")):
        return "vocalist_silent"
    if any(k in s for k in ("guitarist", "bassist", "keyboardist", "solo musician", "single_musician", "single musician")):
        return "single_musician"
    return "full_band"


def _infer_visible_musicians(raw_shot: str = "", prompt: str = "") -> list[str]:
    s = (raw_shot or "").lower()
    if "full_band" in s or "full band" in s:
        return ["full_band"]
    if "bass" in s:
        return ["bassist"]
    if "guitar" in s:
        return ["guitarist"]
    if "drum" in s:
        return ["drummer"]
    if "keyboard" in s or "piano" in s:
        return ["keyboardist"]
    if "synth" in s:
        return ["synth_player"]
    return []


def _extract_visual_style(prompt: str) -> str:
    m = re.search(r"Visual\s+style:\s*([^\n]+?)(?:\.\s*(?:Native|Strict|Do\s+not)|$)", prompt or "", re.I)
    return m.group(1).strip().rstrip(".") if m else ""


def _infer_instruments(raw_instr, prompt: str = "", filename: str = "", raw_shot: str = "") -> list[str]:
    found = _as_list(raw_instr)
    if found:
        return found
    # Check shotType / filename first for single-musician precision (avoid matching 'electric guitar' in bass prompt!)
    primary = f"{raw_shot} {filename}".lower()
    if "bass_guitar" in primary or "bassist" in primary:
        return ["bass guitar"]
    if "electric_guitar" in primary:
        return ["electric guitar"]
    if "drummer" in primary:
        return ["drum kit"]
    txt = f"{raw_shot} {prompt} {filename}"
    for name, rx in _INSTR_PATTERNS:
        if re.search(rx, txt, re.I) and name not in found:
            found.append(name)
    return found


def parse_manifest_json(json_path: Path) -> tuple[dict, list[dict]]:
    """Parse a Google Flow / Band Clip Bank Generator / Takeout JSON file flexibly.

    Returns ``(manifest_defaults, entries)`` where each entry is normalized with
    ``filename`` (if present) and extracted metadata fields.
    """
    try:
        data = json.loads(json_path.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return {}, []

    defaults: dict = {}
    raw_entries: list[dict] = []

    if isinstance(data, list):
        raw_entries = [x for x in data if isinstance(x, dict)]
    elif isinstance(data, dict):
        defaults = {
            "band_name": _first_val(data, ("bandName", "band_name", "band", "artist", "group_name", "project_name"), ""),
            "band_id": _first_val(data, ("bandId", "band_id"), ""),
            "genre": _first_val(data, ("genre", "music_genre", "style_genre"), ""),
            "style": _first_val(data, ("style", "visualStyle", "visual_style", "aesthetic"), ""),
            "venue": _first_val(data, ("venue", "location", "setting", "performance_venue"), ""),
            "model": _first_val(data, ("modelDisplayName", "model", "generator", "engine", "video_model"), ""),
            "origin_hint": _first_val(data, ("source", "tool", "platform", "generator"), ""),
            "exported_at": _first_val(data, ("exportedAt", "exported_at"), ""),
            "total_clips": _first_val(data, ("totalClips", "clipCount", "total_clips", "clip_count"), None),
        }
        if isinstance(defaults["band_name"], dict):
            defaults["band_name"] = defaults["band_name"].get("name") or ""
        found_list = None
        for k in ("clips", "items", "assets", "generations", "videos", "outputs", "results", "entries", "media"):
            if isinstance(data.get(k), list):
                found_list = [x for x in data[k] if isinstance(x, dict)]
                break
        if found_list is not None:
            raw_entries = found_list
        elif any(k in data for k in ("prompt", "text_prompt", "video", "filename", "file", "output_file", "title")):
            raw_entries = [data]

    entries = []
    for item in raw_entries:
        fname = _first_val(item, ("uniqueName", "filename", "file", "video", "video_file", "path", "output_file", "media_file", "title", "name"), "")
        prompt = str(_first_val(item, ("prompt", "text_prompt", "video_prompt", "video_prompt_en", "description", "caption"), "") or "")
        model = str(_first_val(item, ("modelDisplayName", "model", "generator", "video_model", "engine"), defaults.get("model") or "") or "")
        origin_hint = str(_first_val(item, ("source", "origin", "platform", "tool"), defaults.get("origin_hint") or "") or "")
        if not origin_hint and ("veo" in model.lower() or "flow" in str(json_path).lower() or "band clip bank" in origin_hint.lower()):
            origin_hint = "google flow"
        band_name = _first_val(item, ("bandName", "band_name", "band", "artist"), defaults.get("band_name") or "")
        if isinstance(band_name, dict):
            band_name = band_name.get("name") or ""
        positive = _positive(prompt)
        subtype = str(item.get("venueSubtype") or "").strip().lower()
        venue_raw = str(_first_val(item, ("venue", "location", "setting", "performance_venue"), defaults.get("venue") or "") or "")
        shot_raw = str(_first_val(item, ("shotType", "shot_type", "framing", "shotLabel", "camera", "shot", "plan"), "") or "")
        instr_raw = _first_val(item, ("instruments", "instrument", "featured_instrument"), [])
        refs_raw = _first_val(item, ("referenceMediaIds", "musician_refs", "references", "character_refs", "characters", "visible_musicians"), [])
        ext_id = str(_first_val(item, ("mediaId", "external_id", "clip_id", "asset_id", "generation_id", "id", "media_id"), "") or "")
        style_raw = str(_first_val(item, ("style", "visualStyle", "visual_style", "aesthetic"), defaults.get("style") or "") or "").strip()
        if not style_raw:
            style_raw = _extract_visual_style(prompt)
        bpm_raw = _first_val(item, ("bpm", "tempo"), None)
        try:
            bpm_val = float(bpm_raw) if bpm_raw not in (None, "") else None
        except (TypeError, ValueError):
            bpm_val = None
        seed_raw = _first_val(item, ("seed",), None)
        try:
            seed_val = int(seed_raw) if seed_raw not in (None, "") else None
        except (TypeError, ValueError):
            seed_val = None

        entries.append({
            "filename": str(fname or ""),
            "basename": Path(str(fname)).name.lower() if fname else "",
            "stem": Path(str(fname)).stem.lower() if fname else "",
            "band_name": str(band_name or "").strip(),
            "band_id": str(_first_val(item, ("bandId", "band_id"), defaults.get("band_id") or "") or "").strip(),
            "genre": str(_first_val(item, ("genre", "music_genre"), defaults.get("genre") or "") or "").strip(),
            "style": style_raw,
            "venue": _infer_venue(subtype if subtype in ("club", "stadium", "studio") else venue_raw, positive, str(fname)),
            "venue_subtype": subtype,
            "aspect": str(item.get("aspectRatio") or "").replace("x", ":"),
            "source_reference_name": item.get("sourceReferenceName") or "",
            "vocal_mode": str(item.get("vocalMode") or "no_vocals").strip().lower(),
            "shot_type": shot_raw,
            "venue_explicit": bool(venue_raw or subtype),
            "instruments": _infer_instruments(instr_raw, positive, str(fname), raw_shot=shot_raw),
            "visible_musicians": _infer_visible_musicians(shot_raw, prompt),
            "framing": _infer_framing(shot_raw, positive, str(fname)),
            "prompt": prompt.strip(),
            "model": model.strip(),
            "origin": detect_origin(model, origin_hint),
            "external_id": ext_id.strip(),
            "musician_refs": _as_list(refs_raw),
            "bpm": bpm_val,
            "seed": seed_val,
            "manifest_path": str(json_path),
            "raw_manifest_entry": item,
        })
    return defaults, entries


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    dest_dir = paths.ensure_inside(dest_dir, "rozpakowanie archiwum ClipBank")
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            # Prevent zip-slip path traversal
            rel = Path(member.filename)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            target = (dest_dir / rel).resolve()
            if not paths.is_inside(target, dest_dir):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    return dest_dir


def _collect_sources(items: list[str | Path], temp_dirs: list[Path], stability_wait_s: float = 0.0) -> tuple[list[Path], list[Path], list[str]]:
    """Expand files, directories, JSON manifests, ZIPs and Google Takeout archives into (videos, jsons, skipped)."""
    videos: list[Path] = []
    jsons: list[Path] = []
    skipped: list[str] = []

    def _scan_dir(d: Path):
        for p in sorted(d.rglob("*")):
            if not p.is_file():
                continue
            suf = p.suffix.lower()
            if suf in TEMP_DOWNLOAD_EXTS or p.name.lower().startswith("~$"):
                skipped.append(str(p))
            elif suf in VIDEO_EXTS:
                if is_file_ready(p, stability_wait_s=stability_wait_s):
                    videos.append(p)
                else:
                    skipped.append(str(p))
            elif suf == ".json":
                if is_file_ready(p):
                    jsons.append(p)
            elif suf in ARCHIVE_EXTS:
                if is_file_ready(p, stability_wait_s=stability_wait_s):
                    ext_dir = paths.TEMP / "clipbank_import" / f"zip_{uuid.uuid4().hex[:8]}"
                    temp_dirs.append(ext_dir)
                    try:
                        _safe_extract_zip(p, ext_dir)
                        _scan_dir(ext_dir)
                    except Exception:
                        skipped.append(str(p))
                else:
                    skipped.append(str(p))

    for raw in items:
        p = Path(raw)
        if not p.exists():
            skipped.append(str(p))
            continue
        if p.is_dir():
            _scan_dir(p)
        elif p.is_file():
            suf = p.suffix.lower()
            if suf in TEMP_DOWNLOAD_EXTS or p.name.lower().startswith("~$"):
                skipped.append(str(p))
            elif suf in VIDEO_EXTS:
                if is_file_ready(p, stability_wait_s=stability_wait_s):
                    videos.append(p)
                else:
                    skipped.append(str(p))
            elif suf == ".json":
                if is_file_ready(p):
                    jsons.append(p)
                    # Also pick up sibling video files referenced by or next to the manifest
                    for sib in sorted(p.parent.glob("*")):
                        if sib.is_file() and sib.suffix.lower() in VIDEO_EXTS and sib not in videos:
                            if is_file_ready(sib, stability_wait_s=stability_wait_s):
                                videos.append(sib)
            elif suf in ARCHIVE_EXTS:
                if is_file_ready(p, stability_wait_s=stability_wait_s):
                    ext_dir = paths.TEMP / "clipbank_import" / f"zip_{uuid.uuid4().hex[:8]}"
                    temp_dirs.append(ext_dir)
                    try:
                        _safe_extract_zip(p, ext_dir)
                        _scan_dir(ext_dir)
                    except Exception:
                        skipped.append(str(p))
                else:
                    skipped.append(str(p))
            else:
                skipped.append(str(p))

    # Deduplicate preserving order
    videos = list(dict.fromkeys(videos))
    jsons = list(dict.fromkeys(jsons))
    return videos, jsons, skipped


def _resolve_band_id(bank: ClipBank, band_id: str | None, band_name: str, genre: str, style: str) -> str:
    if band_id:
        target = bank.get_band(band_id)
        if not target or (band_name and target["name"].strip().casefold() != band_name.strip().casefold()):
            raise ValueError("Manifest nie odpowiada wybranemu zespołowi.")
        return band_id
    if band_name:
        for b in bank.list_bands():
            if b["name"].strip().lower() == band_name.strip().lower():
                return b["band_id"]
        created = bank.create_band(name=band_name.strip(), genre=genre, style=style)
        return created["band_id"]
    raise ValueError("Wybierz zespół dla materiałów bez nazwy zespołu.")


def import_items(
    bank: ClipBank,
    items: list[str | Path],
    *,
    band_id: str | None = None,
    overrides: dict | None = None,
    stability_wait_s: float = 0.0,
    thumbnail: bool = True,
) -> dict:
    """Import single/multiple MP4s, folders, JSON manifests, ZIPs or Google Takeout archives.

    All imported clips enter with ``accepted=False, status="pending"`` (awaiting user review).
    Source files are NEVER deleted.
    """
    ov = dict(overrides or {})
    temp_dirs: list[Path] = []
    report = {
        "imported": [],
        "duplicates": [],
        "skipped_incomplete": [],
        "errors": [],
        "pending_ids": [],
        "manifest_files": [],
    }

    try:
        videos, jsons, skipped = _collect_sources(items, temp_dirs, stability_wait_s=stability_wait_s)
        report["skipped_incomplete"] = skipped
        report["manifest_files"] = [str(j) for j in jsons]

        # Index metadata entries from all discovered JSON manifests & Takeout sidecars
        by_basename: dict[str, dict] = {}
        by_stem: dict[str, dict] = {}
        by_sidecar: dict[str, dict] = {}
        all_entries: list[dict] = []
        used_entry_indices: set[int] = set()
        global_defaults: dict = {}

        for jp in jsons:
            defs, entries = parse_manifest_json(jp)
            for k, v in defs.items():
                if v and not global_defaults.get(k):
                    global_defaults[k] = v
            # Google Takeout sidecar: "clip.mp4.json" -> matches "clip.mp4", or "clip.json" -> matches stem "clip"
            if len(entries) == 1 and not entries[0]["basename"]:
                jname = jp.name.lower()
                if jname.endswith(".mp4.json") or jname.endswith(".mov.json") or jname.endswith(".webm.json"):
                    by_sidecar[jname[:-5]] = entries[0]
                else:
                    by_stem.setdefault(jp.stem.lower(), entries[0])
            for e in entries:
                idx_e = len(all_entries)
                e["_idx"] = idx_e
                all_entries.append(e)
                if e["basename"]:
                    by_basename[e["basename"]] = e
                if e["stem"]:
                    by_stem.setdefault(e["stem"], e)

        if len(jsons) > 1:
            global_defaults.pop("band_name", None)

        def _match_manifest_entry(vp: Path) -> dict:
            m = by_sidecar.get(vp.name.lower()) or by_basename.get(vp.name.lower()) or by_stem.get(vp.stem.lower())
            if m is not None:
                if "_idx" in m:
                    used_entry_indices.add(m["_idx"])
                return m
            # Handle browser-truncated stems (e.g. 48-char limit) and Chrome " (1)" / " (2)" collision suffixes
            raw_stem = vp.stem.lower()
            m_dup = re.search(r"\s*\((\d+)\)$", raw_stem)
            clean_stem = re.sub(r"\s*\(\d+\)$", "", raw_stem).strip()
            if len(clean_stem) >= 16:
                prefix_hits = [e for e in all_entries if e["stem"].startswith(clean_stem)]
                if prefix_hits:
                    unmatched = [e for e in prefix_hits if e["_idx"] not in used_entry_indices]
                    pick = None
                    if m_dup:
                        dup_i = int(m_dup.group(1))
                        if 0 <= dup_i < len(prefix_hits) and prefix_hits[dup_i]["_idx"] not in used_entry_indices:
                            pick = prefix_hits[dup_i]
                    if pick is None:
                        pick = unmatched[0] if unmatched else prefix_hits[0]
                    used_entry_indices.add(pick["_idx"])
                    return pick
            return {}

        for vp in videos:
            try:
                sha = paths.sha256_file(vp)
                existing = bank.find_by_sha256(sha)
                if existing:
                    report["duplicates"].append({
                        "file": str(vp),
                        "existing_clip_id": existing["clip_id"],
                        "sha256": sha[:16],
                    })
                    continue

                meta = _match_manifest_entry(vp)

                # Merge manifest metadata with manual overrides (manual overrides win)
                b_name = meta.get("band_name") or ov.get("band_name") or global_defaults.get("band_name") or ""
                genre = ov.get("genre") or meta.get("genre") or global_defaults.get("genre") or ""
                style = ov.get("style") or meta.get("style") or global_defaults.get("style") or ""
                prompt = ov.get("prompt") or meta.get("prompt") or ""
                venue = ov.get("venue") or meta.get("venue") or _infer_venue(global_defaults.get("venue") or "", _positive(prompt), vp.name)
                if venue not in ("concert", "studio"):
                    venue = "concert"
                framing = ov.get("framing") or meta.get("framing") or _infer_framing("", _positive(prompt), vp.name)
                instruments = ov.get("instruments") or meta.get("instruments") or _infer_instruments([], _positive(prompt), vp.name)
                visible_musicians = ov.get("visible_musicians") or meta.get("visible_musicians") or []
                model = ov.get("model") or meta.get("model") or global_defaults.get("model") or ""
                origin = ov.get("origin") or meta.get("origin") or detect_origin(model, global_defaults.get("origin_hint") or vp.name)
                ext_id = ov.get("external_id") or meta.get("external_id") or ""
                mrefs = ov.get("musician_refs") or meta.get("musician_refs") or []
                bpm = ov.get("bpm") if ov.get("bpm") is not None else meta.get("bpm")
                seed = ov.get("seed") if ov.get("seed") is not None else meta.get("seed")

                target_bid = _resolve_band_id(bank, band_id or ov.get("band_id") or meta.get("band_id"), b_name, genre, style)

                added = bank.add_clip(
                    band_id=target_bid, thumbnail=thumbnail,
                    video_path=vp,
                    venue=venue,
                    vocal_mode=meta.get("vocal_mode", "no_vocals"),
                    accepted=False,
                    allow_pending=True,
                    genre=genre,
                    style=style,
                    instruments=instruments,
                    visible_musicians=visible_musicians,
                    musician_refs=mrefs,
                    bpm=bpm,
                    framing=framing,
                    model=model,
                    origin=origin,
                    external_id=ext_id,
                    prompt=prompt,
                    seed=seed,
                    extra_meta={
                        "source_file": vp.name,
                        **{k: meta.get(k) for k in ("venue_subtype", "aspect", "source_reference_name",
                                                     "shot_type", "vocal_mode")},
                        "manifest_path": meta.get("manifest_path") or "",
                        "vocal_verified_by_user": False,
                        "raw_manifest_entry": meta.get("raw_manifest_entry"),
                    },
                )
                if added.get("_duplicate"):
                    report["duplicates"].append({
                        "file": str(vp),
                        "existing_clip_id": added["clip_id"],
                        "sha256": added["sha256"][:16],
                    })
                else:
                    report["imported"].append(added)
                    report["pending_ids"].append(added["clip_id"])
            except Exception as exc:
                report["errors"].append({"file": str(vp), "error": str(exc)})
    finally:
        for td in temp_dirs:
            if td.exists():
                try:
                    shutil.rmtree(td)
                except OSError:
                    pass

    return report


def scan_incoming(bank: ClipBank, band_id: str | None = None, stability_wait_s: float = 0.2) -> dict:
    """Scan ``ClipBank/Incoming/`` for new completed files without deleting source files."""
    inc = bank.incoming_dir
    if not inc.exists():
        inc.mkdir(parents=True, exist_ok=True)
        return {"imported": [], "duplicates": [], "skipped_incomplete": [], "errors": [], "pending_ids": [], "manifest_files": []}
    return import_items(bank, [inc], band_id=band_id, stability_wait_s=stability_wait_s)
