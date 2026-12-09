"""1.0.7: Production pack exporter for Google Flow ('Band Clip Bank Generator').

Exports a self-contained folder (and optional ZIP) inside ``J:\\VClipMk\\`` with:
* musician portraits and full-body / silhouette references;
* concert stage and recording studio references;
* instrumentation definition;
* diverse instrumental-only prompts (guitarist, bassist, drummer, instrument
  close-ups, hands, full band playing without singing, stage/crowd/control-room
  POVs, varied camera angles) that explicitly forbid singing, speaking, and lip
  movement;
* separate sets for ``16:9`` (horizontal) and ``9:16`` (vertical);
* ``manifest.json`` ready for manual upload / Band Clip Bank Generator.

Never automates undocumented Google APIs and never reads session cookies.
"""
from __future__ import annotations

import json
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from src import paths
from src.clipbank.store import ClipBank

NO_VOCAL_RULE = (
    "Strictly instrumental performance. No singing, no speaking, no lip movement, "
    "no mouth motion imitating vocals. If the vocalist is visible, lips remain completely closed."
)

ASPECT_COMPOSITION = {
    "16:9": "Cinematic widescreen 16:9 horizontal framing, balanced stage width, natural camera motion.",
    "9:16": "Native vertical 9:16 portrait framing, centered tall subject composition, no horizontal cropping.",
}

ANGLES_BY_VENUE = {
    "concert": [
        "low angle from the front edge of the stage",
        "three-quarter view from the stage wings",
        "wide eye-level view from the front of the crowd",
        "high angle from the lighting truss",
        "over-the-shoulder view from behind the drum riser",
    ],
    "studio": [
        "eye-level medium view inside the live room",
        "low angle between floor cables and amplifiers",
        "side profile along wooden acoustic panels",
        "high angle looking down over the drum kit",
        "view through the control room glass past the mixing console",
    ],
}


def _build_prompts_for_aspect(band: dict, aspect: str) -> list[dict]:
    """Generate diverse instrumental-only prompts for one aspect ratio (16:9 or 9:16)."""
    lineup = list(band.get("lineup") or [])
    instruments = list(band.get("instruments") or [])
    venues = band.get("venues") or {}
    genre = band.get("genre") or "rock"
    style = band.get("style") or "cinematic film lighting, 35mm grain"
    comp = ASPECT_COMPOSITION[aspect]

    instr_by_member = {i.get("member_id"): i for i in instruments if i.get("member_id")}
    non_singers = [m for m in lineup if not m.get("sings")]
    singer = next((m for m in lineup if m.get("sings")), None)

    prompts = []
    idx = 1

    for venue_key, venue_label in (("concert", "on a dark concert stage with amplifiers and colored spotlights"),
                                   ("studio", "in an intimate recording studio live room with wooden acoustic panels and warm lamps")):
        v_obj = venues.get("concert_stage" if venue_key == "concert" else "studio") or {}
        v_desc = (v_obj.get("architecture_en") or venue_label).strip()
        angles = ANGLES_BY_VENUE[venue_key]
        ang_i = 0

        def _next_angle() -> str:
            nonlocal ang_i
            a = angles[ang_i % len(angles)]
            ang_i += 1
            return a

        # 1. Full band instrumental shot
        who_desc = ", ".join(
            f"{m.get('role_en') or m.get('band_role') or 'musician'} ({m.get('instrument_en') or 'silent at mic'})"
            for m in lineup
        ) or "the full band playing electric guitar, bass guitar, and drums"
        prompts.append({
            "id": f"{aspect.replace(':', 'x')}_{venue_key}_{idx:02d}",
            "aspect": aspect,
            "venue": venue_key,
            "framing": "full_band",
            "vocal_mode": "no_vocals",
            "instruments": [m.get("instrument_en") for m in non_singers if m.get("instrument_en")],
            "musician_refs": [m.get("id") for m in lineup if m.get("id")],
            "camera_angle": _next_angle(),
            "prompt": (
                f"Wide shot of the {genre} band performing an instrumental passage in {v_desc}: {who_desc}. "
                f"Camera: {angles[0]}, slow smooth dolly motion. {NO_VOCAL_RULE} {style}. {comp}"
            ),
            "negative_prompt": "singing, open mouth, speaking, lip movement, text, watermark, subtitle, deformed hands",
        })
        idx += 1

        # 2. Individual instrumentalists (guitarist, bassist, drummer, etc.)
        for m in non_singers:
            role = m.get("band_role") or m.get("role") or "musician"
            role_en = m.get("role_en") or role
            ins = (instr_by_member.get(m.get("id")) or {}).get("description_en") or m.get("instrument_en") or "instrument"
            traits = ", ".join((m.get("invariant_traits_en") or [])[:3])
            traits_txt = f" ({traits})" if traits else ""
            fr = "drums" if role == "drummer" else "single_musician"
            ang = _next_angle()
            prompts.append({
                "id": f"{aspect.replace(':', 'x')}_{venue_key}_{idx:02d}",
                "aspect": aspect,
                "venue": venue_key,
                "framing": fr,
                "vocal_mode": "no_vocals",
                "instruments": [m.get("instrument_en") or role],
                "musician_refs": [m.get("id")] if m.get("id") else [],
                "camera_angle": ang,
                "prompt": (
                    f"Medium shot of the {role_en}{traits_txt} energetically playing {ins} in {v_desc}. "
                    f"Camera position: {ang}, subtle rhythmic orbit. {NO_VOCAL_RULE} {style}. {comp}"
                ),
                "negative_prompt": "singing, open mouth, speaking, lip movement, extra fingers, deformed instrument, text, watermark",
            })
            idx += 1

            # 3. Instrument / hands close-up for each instrumentalist
            ang_cu = _next_angle()
            prompts.append({
                "id": f"{aspect.replace(':', 'x')}_{venue_key}_{idx:02d}",
                "aspect": aspect,
                "venue": venue_key,
                "framing": "instrument_closeup",
                "vocal_mode": "no_vocals",
                "instruments": [m.get("instrument_en") or role],
                "musician_refs": [m.get("id")] if m.get("id") else [],
                "camera_angle": ang_cu,
                "prompt": (
                    f"Close-up of the {ins} and hands of the {role_en} playing in rhythm in {v_desc}, "
                    f"shallow depth of field, sharp focus on strings/sticks/keys. Camera: {ang_cu}. "
                    f"{NO_VOCAL_RULE} {style}. {comp}"
                ),
                "negative_prompt": "singing, face singing, open mouth, extra fingers, deformed hands, text, watermark",
            })
            idx += 1

        # 4. Vocalist standing silent (lips closed) if band has a vocalist
        if singer:
            traits = ", ".join((singer.get("invariant_traits_en") or [])[:3])
            traits_txt = f" ({traits})" if traits else ""
            ang = _next_angle()
            prompts.append({
                "id": f"{aspect.replace(':', 'x')}_{venue_key}_{idx:02d}",
                "aspect": aspect,
                "venue": venue_key,
                "framing": "vocalist_silent",
                "vocal_mode": "no_vocals",
                "instruments": ["microphone"],
                "musician_refs": [singer.get("id")] if singer.get("id") else [],
                "camera_angle": ang,
                "prompt": (
                    f"Medium shot of the lead vocalist{traits_txt} standing silently near the microphone stand in {v_desc}, "
                    f"head nodding gently to the instrumental beat, waiting for the vocal entry. Camera: {ang}. "
                    f"{NO_VOCAL_RULE} {style}. {comp}"
                ),
                "negative_prompt": "singing, open mouth, speaking, lip movement, text, watermark",
            })
            idx += 1

        # 5. Atmospheric / POV / backlit silhouette shot (no visible faces/lips)
        pov_fr = "crowd_pov" if venue_key == "concert" else "control_room"
        ang = _next_angle()
        prompts.append({
            "id": f"{aspect.replace(':', 'x')}_{venue_key}_{idx:02d}",
            "aspect": aspect,
            "venue": venue_key,
            "framing": pov_fr,
            "vocal_mode": "no_vocals",
            "instruments": [m.get("instrument_en") for m in non_singers if m.get("instrument_en")],
            "musician_refs": [m.get("id") for m in lineup if m.get("id")],
            "camera_angle": ang,
            "prompt": (
                f"Backlit wide atmospheric shot of the {genre} band performing an instrumental break in {v_desc}, "
                f"strong rim light and haze, silhouettes moving to the rhythm. Camera: {ang}. "
                f"{NO_VOCAL_RULE} {style}. {comp}"
            ),
            "negative_prompt": "singing, open mouth, close-up mouth, text, watermark",
        })
        idx += 1

    return prompts


def export_band_flow_pack(
    bank: ClipBank,
    band_id: str,
    dest_dir: str | Path | None = None,
    *,
    project_dir: str | Path | None = None,
    create_zip: bool = True,
) -> dict:
    """Export a complete Google Flow production pack for ``band_id`` inside ``J:\\VClipMk\\``."""
    band = bank.get_band(band_id)
    if not band:
        raise ValueError(f"Nieznany zespół w ClipBank: {band_id}")

    out_dir = paths.ensure_inside(
        Path(dest_dir) if dest_dir else (bank.root / "exports" / f"{band_id}_flow_pack"),
        "eksport pakietu Google Flow",
    )
    if out_dir.exists():
        shutil.rmtree(out_dir)
    for sub in ("references/musicians", "references/venues", "prompts"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)

    exported_refs = {"musicians": [], "venues": []}

    # 1. Copy references stored in ClipBank
    for ref_key, rel_p in (band.get("refs") or {}).items():
        src = bank.root / rel_p
        if not src.exists():
            continue
        is_venue = ref_key.startswith("LOC_") or "concert" in ref_key.lower() or "studio" in ref_key.lower()
        sub = "venues" if is_venue else "musicians"
        dst = out_dir / "references" / sub / src.name
        shutil.copy2(src, dst)
        exported_refs[sub].append({"id": ref_key, "file": dst.relative_to(out_dir).as_posix()})

    # 2. Also collect portraits + full-body silhouettes + stage/studio refs from project_dir if provided
    if project_dir:
        pdir = Path(project_dir)
        char_dir = pdir / "assets" / "characters"
        loc_dir = pdir / "assets" / "locations"
        known_mids = {m.get("id") for m in band.get("lineup") or [] if m.get("id")}
        if char_dir.exists():
            for img in sorted(char_dir.glob("*.png")):
                # Match CHAR_8x portraits, full-body, silhouettes
                if any(mid in img.name for mid in known_mids) or "CHAR_8" in img.name:
                    dst = out_dir / "references" / "musicians" / img.name
                    if not dst.exists():
                        shutil.copy2(img, dst)
                        exported_refs["musicians"].append({"id": img.stem, "file": dst.relative_to(out_dir).as_posix()})
        if loc_dir.exists():
            for img in sorted(loc_dir.glob("*.png")):
                if "LOC_81" in img.name or "LOC_82" in img.name:
                    dst = out_dir / "references" / "venues" / img.name
                    if not dst.exists():
                        shutil.copy2(img, dst)
                        exported_refs["venues"].append({"id": img.stem, "file": dst.relative_to(out_dir).as_posix()})

    # 3. Build separate 16:9 and 9:16 instrumental-only prompt sets
    prompts_16x9 = _build_prompts_for_aspect(band, "16:9")
    prompts_9x16 = _build_prompts_for_aspect(band, "9:16")

    (out_dir / "prompts" / "prompts_16x9.json").write_text(
        json.dumps(prompts_16x9, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "prompts" / "prompts_9x16.json").write_text(
        json.dumps(prompts_9x16, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "prompts" / "prompts_16x9.txt").write_text(
        "\n\n".join(f"[{p['id']}] ({p['venue']} / {p['framing']})\n{p['prompt']}" for p in prompts_16x9),
        encoding="utf-8",
    )
    (out_dir / "prompts" / "prompts_9x16.txt").write_text(
        "\n\n".join(f"[{p['id']}] ({p['venue']} / {p['framing']})\n{p['prompt']}" for p in prompts_9x16),
        encoding="utf-8",
    )

    # 4. Instrumentation + Band definition + Manifest JSON
    instruments_doc = {
        "band_id": band["band_id"],
        "band_name": band["name"],
        "genre": band["genre"],
        "instruments": band.get("instruments") or [],
    }
    (out_dir / "instruments.json").write_text(json.dumps(instruments_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest = {
        "format": "vclipmk.google_flow_band_pack",
        "format_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "band": {
            "band_id": band["band_id"],
            "name": band["name"],
            "genre": band["genre"],
            "style": band["style"],
            "lineup": band.get("lineup") or [],
            "instruments": band.get("instruments") or [],
            "venues": band.get("venues") or {},
        },
        "references": exported_refs,
        "vocal_policy": {
            "vocal_mode": "no_vocals",
            "rule_en": NO_VOCAL_RULE,
            "note_pl": "Wszystkie prompty wykluczają śpiewanie, mówienie i ruch ust. Po imporcie klipy nadal wymagają akceptacji użytkownika.",
        },
        "prompt_sets": {
            "16:9": {"file": "prompts/prompts_16x9.json", "count": len(prompts_16x9)},
            "9:16": {"file": "prompts/prompts_9x16.json", "count": len(prompts_9x16)},
        },
    }
    manifest_p = out_dir / "manifest.json"
    manifest_p.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    zip_path = None
    if create_zip:
        zip_path = paths.ensure_inside(out_dir.with_suffix(".zip"), "eksport ZIP pakietu Google Flow")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(out_dir.rglob("*")):
                if f.is_file():
                    zf.write(f, f.relative_to(out_dir).as_posix())

    return {
        "band_id": band_id,
        "export_dir": str(out_dir),
        "manifest_path": str(manifest_p),
        "zip_path": str(zip_path) if zip_path else None,
        "prompts_16x9_count": len(prompts_16x9),
        "prompts_9x16_count": len(prompts_9x16),
        "references": exported_refs,
    }
