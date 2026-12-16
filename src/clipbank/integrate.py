"""Plan and install accepted performance footage before image and video generation."""
from __future__ import annotations

from pathlib import Path
from collections import Counter, defaultdict
from math import floor

from src import paths
from src.clipbank.store import DETAILS, ClipBank, aspect_from_dims, default_bank
from src.lipsync import a2v as A2V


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
    fb_venues = {v["performance_venue"]: v for v in PERF.fallback_venues(band.get("style") or "")}
    raw_venues = band.get("venues") or {}
    venues = []
    for kind, vkey in (("concert", "concert_stage"), ("studio", "studio")):
        v = raw_venues.get(vkey) or (fb_venues.get(kind) if members else None)
        if v:
            venues.append(item_with_refs({**v, "performance_venue": kind}, "loc"))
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
    return (not clip.get("lipsync_required")
            and clip.get("vocal_mode") == "no_vocals" and not clip.get("audio_binding")
            and not clip.get("vocalist_mouth_visible") and (clip.get("audio_sync") or {}).get("source") != "vocals")


def reject_reason(row, clip, catalog, uses):
    """1.0.14: ``None`` when the bank row may serve the planned clip, otherwise the concrete reason (Polish)."""
    if row["band_id"] != (catalog["band"] or {}).get("band_id"):
        return "inny zespół"
    subtype = (row.get("meta") or {}).get("venue_subtype")
    if clip.get("venue_subtype") and subtype != clip["venue_subtype"].lower():
        return "inny rodzaj miejsca"
    if row.get("framing") in DETAILS and not clip.get("lipsync_required"):
        return "detal instrumentalny"
    if row["aspect"] != catalog["aspect"]:
        return f"proporcje {row['aspect']} ≠ {catalog['aspect']}"
    if not row["accepted"] or row["status"] != "accepted":
        return f"status {row['status']} (niezaakceptowany)"
    if row["venue"] != _venue(clip):
        return f"miejsce {row['venue']} ≠ {_venue(clip)}"
    if any(s.get("shot_kind") and _venue(s) != row["venue"] for s in uses):
        return "ujęcie użyte w innym miejscu występu"
    if A2V.is_a2v(clip):
        return "ujęcie Lip-Sync powstaje w LTX A2V (z obrazu startowego, nie z klipu banku)"
    if clip.get("lipsync_required"):
        # 1.0.13: Type A (no_vocals) can NEVER replace a lipsync_required clip!
        # Only Type B (lipsync_base) vocalist clips in ClipBank may serve as reusable base footage for MuseTalk.
        if row["vocal_mode"] != "lipsync_base":
            return f"ujęcie Lip-Sync wymaga bazy wokalisty (lipsync_base), klip ma {row['vocal_mode']}"
        want_g = clip.get("vocalist_gender")
        cat = str(row.get("category") or row.get("shot_type") or (row.get("meta") or {}).get("shot_type") or "").lower()
        if want_g == "female" and "male" in cat and "female" not in cat:
            return "płeć wokalisty niezgodna"
        if want_g == "male" and "female" in cat:
            return "płeć wokalisty niezgodna"
    else:
        if row["vocal_mode"] != "no_vocals":
            return f"tryb wokalu klipu {row['vocal_mode']} (wymagany no_vocals)"
        if not _allows_cutaway(clip):
            return f"zaplanowane ujęcie wymaga widocznego wokalu ({clip.get('vocal_mode')})"
    duration = max((float(s.get("source_out") or 0) for s in uses), default=0.0)
    if not duration:
        duration = float(clip.get("duration_seconds") or 0)
    if row["duration_seconds"] + 0.002 < duration:
        return f"za krótki ({row['duration_seconds']:.2f}s < {duration:.2f}s)"
    if not Path(row["file_path"]).is_file():
        return "brak pliku MP4"
    return None


def _compatible(row, clip, catalog, uses):
    return reject_reason(row, clip, catalog, uses) is None


def rejection_summary(clip, catalog, uses) -> dict:
    """{reason: count} over the band's catalog rows for one planned clip (only the selected band)."""
    out = Counter()
    for row in (catalog or {}).get("clips") or []:
        r = reject_reason(row, clip, catalog, uses)
        if r and r != "inny zespół":
            out[r] += 1
    return dict(out)


def alternatives(clip, catalog, uses, ctx, preferred=None, counts=None, previous=None):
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
        return (cid != preferred, counts.get(cid, 0), cid == previous, -score, cid)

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


def a2v_images(perf_clips, catalog, bank=None) -> dict:
    """1.0.15: {clip_id: picture} — accepted A2V start images of the SELECTED bank band for the singing shots."""
    band = (catalog or {}).get("band") or {}
    if not band.get("band_id"):
        return {}
    from src.clipbank import a2v_images as AI
    from src.clipbank.store import ClipBank
    bank = bank or (ClipBank(catalog["root"]) if catalog.get("root") else None)
    if bank is None or not bank.get_band(band["band_id"]):
        return {}
    used, out = {}, {}
    for c in perf_clips:
        if A2V.is_a2v(c):
            row = AI.pick(bank, band["band_id"], venue=_venue(c), aspect=catalog["aspect"],
                          gender=c.get("vocalist_gender"), vocalist_id=c.get("vocalist_id"), used=used)
            if row:
                out[c["id"]] = row["path"]
    return out


def generation_support(clip, band, root=None, project_members=None, a2v_image=None):
    """1.0.9: can a missing performance shot be generated with the band's own people? -> (ok, needs, warnings).

    ``needs`` lists reference slots (``src.clipbank.references.SLOTS``) without which a new shot would invent musicians.
    A member defined in the bank (text or picture) is never random; a member without a picture only gives a warning."""
    from src.clipbank import references as R
    band = band or {}
    lineup = band.get("lineup") or []
    st = R.status(band, root) if band else {"members": [], "venues": {}}
    venue = _venue(clip)
    warnings = []
    if not st["venues"].get(venue):
        warnings.append(R.VENUE_SLOT[venue])
    if a2v_image:  # 1.0.15: the band's own accepted start image shows its singer
        return True, [], warnings
    if not lineup and project_members:
        # 1.0.14: the bank band has no line-up/references — generate with the project's OWN band (bible), which already
        # exists in this project (no new band is created); the user is warned that the bank band lacks references
        warnings.append("project_band")
        if clip.get("lipsync_required") and not any(m.get("sings") or m.get("role") == "vocalist" or
                                                     (m.get("band_role") or "").startswith("vocal")
                                                     for m in project_members):
            g = clip.get("vocalist_gender")
            return False, ["vocalist_female" if g == "female" else ("vocalist_male" if g == "male" else "vocalist_female|vocalist_male")], warnings
        return True, [], warnings
    if not lineup:
        if clip.get("lipsync_required"):
            g = clip.get("vocalist_gender")
            vslot = "vocalist_female" if g == "female" else ("vocalist_male" if g == "male" else "vocalist_female|vocalist_male")
            return False, [vslot], warnings
        return False, ["vocalist_female|vocalist_male", "guitarist", "bassist", "drummer"], warnings
    have = {m["id"]: m for m in st["members"]}
    for mid in clip.get("member_ids") or []:
        m = have.get(mid)
        if m is None:
            return False, [f"member:{mid}"], warnings
        if not m["has_reference"]:
            role = m.get("role") or ""
            warnings.append(("vocalist_female" if m.get("gender") == "female" else "vocalist_male")
                            if role == "vocalist" else R.ROLE_SLOT.get(role, "other_musician"))
    return True, [], warnings


def apply_bank_to_performance(perf_clips, shots, ctx, budget, bank=None, project_id="", catalog=None, replacements=None,
                              locked=None, prefer_reuse=False):
    """Assign accepted bank footage to performance clips within the bank share limit.

    1.0.9: a clip that cannot be generated (the band has no definition / reference of the needed musicians) reuses a
    compatible clip of the SAME band even beyond the limit (``bank_over_cap``) instead of blocking the production.
    ``locked`` ({clip_id: bank_clip_id}) keeps earlier assignments untouched (re-match only the missing shots);
    ``prefer_reuse`` fills every clip that has a compatible bank clip before anything is generated."""
    st = bank_settings(budget)
    catalog = catalog if catalog is not None else inventory(ctx, budget, bank)
    band = (catalog or {}).get("band") or {}
    uses = defaultdict(list)
    for shot in shots:
        uses[shot.get("clip_id")].append(shot)
    weights = {c["id"]: sum(s["end_frame"] - s["start_frame"] for s in uses[c["id"]]) for c in perf_clips}
    total = sum(weights.values())
    counts = Counter()
    previous = None
    candidates = {}
    cap = floor(total * st["clip_bank_max_share"] + 1e-6)
    locked = {cid: bid for cid, bid in (locked or {}).items() if bid}
    if catalog and st["clip_bank_max_share"] > 0:
        candidates = {c["id"]: alternatives(c, catalog, uses[c["id"]], ctx) for c in perf_clips}
    keep = {cid for cid in locked if any(r["clip_id"] == locked[cid] for r in candidates.get(cid) or [])}
    free_cap = max(0, cap - sum(weights.get(cid, 0) for cid in keep))
    selected = keep | _within_cap({cid: weights[cid] for cid, rows in candidates.items()
                                   if rows and weights[cid] and cid not in keep}, free_cap)
    pmembers = (ctx or {}).get("project_band_members") or []
    # 1.0.15: footage of a bank band without a line-up shows musicians the project knows nothing about. As soon as it is
    # used, the project's own band must not fill the other shots - that would mix two different bands in one video.
    starts = a2v_images(perf_clips, catalog, bank)
    no_mix = bool(selected or starts) and not band.get("lineup") and bool(pmembers)
    if no_mix:
        pmembers = []
    support = {c["id"]: generation_support(c, band, (catalog or {}).get("root"), pmembers, starts.get(c["id"]))
               for c in perf_clips} if catalog else {}
    bank_off = st["clip_bank_max_share"] <= 0  # 1.0.14: a 0% share means "generate everything", never "block"
    over_cap = set()
    for c in perf_clips:
        cid = c["id"]
        if cid in selected or not candidates.get(cid) or not weights[cid]:
            continue
        if bank_off:
            continue
        if prefer_reuse or not st["clip_bank_generate_missing"] or not support[cid][0]:
            over_cap.add(cid)  # reuse the band's own footage rather than block or invent musicians
    replacements = dict(replacements or {})
    replacements.update(locked)
    for c in perf_clips:
        cid = c["id"]
        for key in ("material", "bank_clip_id", "bank_band_id", "bank_file_path", "bank_original_path",
                    "bank_origin", "bank_framing", "bank_instruments", "bank_musician_refs",
                    "bank_required_seconds", "consumes_ai_budget", "bank_blocked_pl", "bank_over_cap",
                    "bank_needs_refs", "bank_ref_warnings", "a2v_bank_image"):
            c.pop(key, None)
        if cid in starts:
            c["a2v_bank_image"] = starts[cid]
            c["bank_band_id"] = band["band_id"]
        if cid in selected or cid in over_cap:
            rows = alternatives(c, catalog, uses[cid], ctx, preferred=replacements.get(cid), counts=counts, previous=previous)
            pick = rows[0]
            counts[pick["clip_id"]] += 1
            previous = pick["clip_id"]
            mat_kind = "clip_bank_lipsync_base" if c.get("lipsync_required") else "clip_bank"
            c.update(material=mat_kind, bank_clip_id=pick["clip_id"], bank_band_id=pick["band_id"],
                     bank_file_path=pick["file_path"], bank_original_path=pick["original_path"],
                     bank_origin=pick["origin"], bank_framing=pick["framing"], bank_instruments=pick["instruments"],
                     bank_musician_refs=pick["musician_refs"], consumes_ai_budget=False,
                     bank_required_seconds=max((s.get("source_out") or 0 for s in uses[cid]), default=0) or c.get("duration_seconds"))
            if c.get("lipsync_required"):
                c["production_status"] = "lipsync_pending"
            if cid in over_cap:
                c["bank_over_cap"] = True
        elif catalog and cid not in starts and not bank_off and (not st["clip_bank_generate_missing"] or (band or catalog["explicit"]) and not support[cid][0]):
            ok, needs, _ = support.get(cid) or (False, [], [])
            if not st["clip_bank_generate_missing"]:
                reason = "Wyłączono generowanie brakujących ujęć zespołu, a bank nie ma pasującego klipu."
            elif A2V.is_a2v(c):
                reason = ("Wybrany zespół nie ma zdjęcia referencyjnego wokalisty ani obrazu startowego A2V dla tego "
                          "miejsca i formatu. Zaimportuj je w Banku klipów („Edytuj zespół”) przed generowaniem "
                          "storyboardu.")
            elif c.get("lipsync_required"):
                reason = ("Bank klipów nie zawiera bazowego ujęcia wokalisty (lipsync_base), a wybrany zespół nie ma "
                          "zdjęcia referencyjnego wokalisty do wygenerowania bazy LTX. Zaimportuj referencję wokalisty "
                          "w Banku klipów („Edytuj zespół”) przed generowaniem storyboardu.")
            else:
                reason = ("Bank nie ma klipu tego zespołu zgodnego z orientacją, miejscem występu i wokalem, a zespół "
                          "nie ma referencji muzyków do wygenerowania nowego ujęcia. Zaimportuj referencje zespołu "
                          "(„Edytuj zespół”) lub zmień rodzaj ujęcia.")
            if no_mix:
                reason += " Zespołu projektu nie użyto, aby nie mieszać jego wyglądu z muzykami z banku."
            c.update(material="bank_unavailable", consumes_ai_budget=False, bank_blocked_pl=reason,
                     bank_needs_refs=needs)
        elif catalog and support.get(cid) and support[cid][2]:
            c["bank_ref_warnings"] = support[cid][2]
    selected_all = selected | over_cap
    rejections = {}
    if catalog:
        for c in perf_clips:
            if c["id"] in selected_all:
                continue
            rs = rejection_summary(c, catalog, uses[c["id"]])
            if candidates.get(c["id"]):
                rs = {"poza limitem udziału banku": len(candidates[c["id"]]), **rs}
            rejections[c["id"]] = rs

    rows = (catalog or {}).get("clips") or []
    oriented = [r for r in rows if r["aspect"] == catalog["aspect"]]
    accepted = [r for r in oriented if r["accepted"] and r["status"] == "accepted"]
    venues = {_venue(c) for c in perf_clips}
    at_venue = [r for r in accepted if r["venue"] in venues]
    silent_venues = {_venue(c) for c in perf_clips if _allows_cutaway(c)}
    compatible_vocals = [r for r in at_venue if r["vocal_mode"] == "no_vocals" and r["venue"] in silent_venues]
    reason = None
    if catalog and not selected_all:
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
    used = sum(weights[cid] for cid in selected_all)
    total_frames = sum(s["end_frame"] - s["start_frame"] for s in shots)
    from src import logging_hub as LH
    to_gen = sum(c.get("consumes_ai_budget", True) and c.get("material") != "bank_unavailable" for c in perf_clips)
    unavail = sum(c.get("material") == "bank_unavailable" for c in perf_clips)
    LH.log(
        "clipbank",
        "WARNING" if (reason or unavail) else "INFO",
        f"Dopasowanie Banku klipów (zespół={band.get('band_id')}, proporcje={(catalog or {}).get('aspect')}): "
        f"dopasowane={len(selected_all)} (unikalne={len(counts)}), do_generacji={to_gen}, "
        f"niedostępne={unavail}, udział_osi={100 * used / max(1, total_frames):.1f}%"
        + (f" | powód: {reason}" if reason else ""),
    )
    if rejections:
        agg = Counter()
        for rs in rejections.values():
            agg.update(rs)
        LH.log("clipbank", "INFO",
               "Przyczyny odrzucenia kandydatów z banku (łącznie po ujęciach): "
               + "; ".join(f"{k}: {v}" for k, v in agg.most_common(8)))
        for cid, rs in sorted(rejections.items()):
            LH.log("clipbank", "DEBUG", f"Bank → {cid}: " + (", ".join(f"{k}×{v}" for k, v in rs.items()) or "brak klipów zespołu"))
    elif catalog is None and st["use_clip_bank"]:
        LH.log("clipbank", "WARNING", "Bank klipów włączony, ale nie wybrano zespołu (brak katalogu).")
    ls_clips_all = [c for c in perf_clips if c.get("lipsync_required")]
    return {
        "enabled": catalog is not None, "requested_enabled": st["use_clip_bank"],
        "band_id": band.get("band_id"), "aspect": (catalog or {}).get("aspect"),
        "rejections": rejections,
        "matched": len(selected_all), "matched_bank_clip_ids": sorted(counts),
        "within_cap": len(selected), "over_cap": len(over_cap), "over_cap_clip_ids": sorted(over_cap),
        "locked": len(keep),
        "to_generate": sum(c.get("consumes_ai_budget", True) and c.get("material") != "bank_unavailable"
                           for c in perf_clips),
        "lipsync_total": len(ls_clips_all),
        "lipsync_from_bank_base": sum(bool(c.get("bank_clip_id")) for c in ls_clips_all),
        "lipsync_to_generate_ltx": sum(c.get("consumes_ai_budget", True) and c.get("material") != "bank_unavailable" for c in ls_clips_all),
        "lipsync_blocked": sum(c.get("material") == "bank_unavailable" for c in ls_clips_all),
        "bank_share_planned": round(used / max(1, total), 4),
        "timeline_share": round(used / max(1, total_frames), 4),
        "ai_budget_saved": len(selected_all), "reason_pl": reason,
        "over_cap_note_pl": (f"{len(over_cap)} ujęć zespołu użyje ponownie klipów z banku ponad limit "
                             f"{round(st['clip_bank_max_share'] * 100)}% — "
                             + ("tak wybrano przy uzupełnianiu brakujących ujęć." if prefer_reuse else
                                "zespół nie ma referencji muzyków do wygenerowania nowych ujęć.")) if over_cap else None,
        "unavailable": sum(c.get("material") == "bank_unavailable" for c in perf_clips),
        "generate_missing": st["clip_bank_generate_missing"],
    }


def coverage_report(perf_clips, shots, ctx, budget, catalog=None, bank=None, prefer_reuse=False):
    """1.0.9: dry run of the bank assignment before the scenario is accepted (nothing is written).

    How many band shots the bank covers, how many need a new generation, which references those need and what is
    still unresolved, with concrete proposals — so a problem never surfaces after most of the storyboard is made."""
    import copy
    from src.clipbank import references as R
    clips = copy.deepcopy([c for c in perf_clips if (c.get("shot_kind") or "narrative") != "narrative"])
    catalog = catalog if catalog is not None else inventory(ctx, budget, bank)
    if catalog is None:
        return {"enabled": False, "ok": True, "total": len(clips)}
    current = {c["id"]: c.get("bank_clip_id") for c in clips if c.get("bank_clip_id")}
    info = apply_bank_to_performance(clips, shots, ctx, budget, catalog=catalog, locked=current, prefer_reuse=prefer_reuse)
    band = catalog.get("band") or {}
    rstat = R.status(band, catalog.get("root")) if band else {"slots": {}, "members": [], "venues": {}}
    blocked = [c for c in clips if c.get("material") == "bank_unavailable"]
    generate = [c for c in clips if c.get("consumes_ai_budget", True) and c.get("material") != "bank_unavailable"]
    needs = sorted({n for c in blocked for n in c.get("bank_needs_refs") or []})
    warn_refs = sorted({n for c in generate for n in c.get("bank_ref_warnings") or []})
    label = lambda k: " lub ".join(R.SLOTS[x][0] for x in k.split("|") if x in R.SLOTS) or k
    proposals = []
    if blocked:
        proposals.append({"action": "import_references",
                          "label_pl": "Zaimportuj referencje zespołu (Bank klipów → „Edytuj zespół”): "
                                      + ", ".join(label(n) for n in needs if not n.startswith("member:"))
                                      + (" — dla ujęć śpiewanych wystarczy obraz startowy A2V wokalisty"
                                         if any(A2V.is_a2v(c) for c in blocked) else "")})
        venues = {_venue(c) for c in blocked}
        other = [r for r in catalog.get("clips") or [] if r["aspect"] == catalog["aspect"] and r["accepted"]
                 and r["status"] == "accepted" and r["vocal_mode"] == "no_vocals" and r["venue"] not in venues]
        if any(not _allows_cutaway(c) for c in blocked):
            proposals.append({"action": "change_shot_kind",
                              "label_pl": "Zmień brakujące ujęcia wokalne na instrumentalne przebitki (bank ma tylko "
                                          "klipy bez wokalu)."})
        if other:
            proposals.append({"action": "change_shot_kind",
                              "label_pl": "Zmień miejsce brakujących ujęć na "
                                          + ("studio" if other[0]["venue"] == "studio" else "scenę koncertową")
                                          + f" — bank ma tam {len(other)} zaakceptowanych klipów."})
    if generate and any(c.get("id") for c in generate):
        reusable = [c for c in generate if alternatives(c, catalog, [s for s in shots if s.get("clip_id") == c["id"]], ctx)]
        if reusable:
            proposals.append({"action": "increase_reuse",
                              "label_pl": f"Zwiększ wykorzystanie istniejących klipów: {len(reusable)} z "
                                          f"{len(generate)} nowych ujęć może użyć materiału z banku (bez generowania)."})
    ls_clips = [c for c in clips if c.get("lipsync_required")]
    ls_from_bank = [c for c in ls_clips if c.get("material") == "clip_bank_lipsync_base"]
    ls_to_gen = [c for c in ls_clips if c.get("consumes_ai_budget", True) and c.get("material") != "bank_unavailable"]
    ls_blocked = [c for c in ls_clips if c.get("material") == "bank_unavailable"]
    return {
        "enabled": True, "band_id": band.get("band_id"), "band_name": band.get("name"), "aspect": catalog["aspect"],
        "total": len(clips), "from_bank": info["matched"], "within_cap": info["within_cap"],
        "over_cap": info["over_cap"], "to_generate": len(generate), "blocked": len(blocked),
        "blocked_clip_ids": [c["id"] for c in blocked], "generate_clip_ids": [c["id"] for c in generate],
        "lipsync_total": len(ls_clips), "lipsync_from_bank_base": len(ls_from_bank),
        "lipsync_to_generate_ltx": len(ls_to_gen), "lipsync_blocked": len(ls_blocked),
        "needs_references": needs, "needs_references_pl": [label(n) for n in needs],
        "missing_reference_warnings": warn_refs, "references": rstat,
        "references_ok": not needs, "ok": not blocked, "proposals": proposals,
        "reason_pl": info.get("reason_pl"), "over_cap_note_pl": info.get("over_cap_note_pl"),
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
                if chosen.get("bank_clip_id") and not ((chosen.get("lipsync") or {}).get("active")):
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
            cur_chosen = store.data["videos"].get(cslot.get("chosen")) or {}
            if (cur_chosen.get("lipsync") or {}).get("active") and cur_chosen.get("base_bank_clip_id") == bcid:
                continue  # 1.0.13: keep approved Type C lipsync.mp4 derived from this Type B bank base!
            if existing and existing.get("thumbnail") and store.abs(existing["thumbnail"]).is_file():
                if not ((cur_chosen.get("lipsync") or {}).get("active")):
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
                "vocal_mode": bc.get("vocal_mode") or "no_vocals",
                "lipsync_base": bc.get("vocal_mode") == "lipsync_base",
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
