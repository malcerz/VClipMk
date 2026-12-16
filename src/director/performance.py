"""1.0.3: band performance shots inside the Director (P3) — deterministic part.

Three kinds of material share one timeline and one clip budget:

* ``narrative``            — the existing story (P3 scenes, LLM shot plan and prompts),
* ``performance_concert``  — the musicians on a concert stage,
* ``performance_studio``   — the same musicians in a studio / rehearsal room.

The user sets the *screen-time* share of the band (0–100 %, step 5 %), never a number of clips. This module:

* derives a line-up that fits the music (instrumentation, vocals, genre — never a forced rock band for electronic,
  instrumental or solo music) and deterministic fallback descriptions of the musicians and both venues;
* assigns every planned shot a kind so that the real performance share of the timeline matches the target within a
  tolerance given by the shot lengths (cut points are never moved for it), spread over the whole song by error
  diffusion weighted with the music (energy, instrumental parts, choruses, the scene's affinity) — never one block;
* splits the existing clip budget between narrative and performance clips (no extra clips for the band) and lets one
  performance clip serve several shots (consecutive shots of one take keep the song time; other shots reuse it);
* gives every performance clip a framing (whole band, one musician, instrument, hands, backlit silhouette, drums,
  vocalist at the microphone, stage-view camera, gear details); a frontal close-up of the singing vocalist is used
  only when lip-sync was confirmed — otherwise profile / silhouette shots;
* binds an optional Audio-to-Video clip to its real position in the song (``audio_sync``): such a clip is never moved
  to another part of the song without being marked as unsynchronised;
* keeps clip ids stable between montages (the same scene / framing keeps its id), so material that is already
  generated stays in use when only the share changes. Nothing is ever deleted.

Solo parts get a featured instrument only when the analysis names one (segment label / description); no timestamp is
ever invented.
"""
from __future__ import annotations

import math
import re

KINDS = ("narrative", "performance_concert", "performance_studio")
KIND_PL = {"narrative": "Fabuła", "performance_concert": "Koncert", "performance_studio": "Studio"}
VENUES = ("concert", "studio", "mixed")
VENUE_PL = {"concert": "Koncert", "studio": "Studio / sala prób", "mixed": "Mieszane"}
DEFAULTS = {"band_share": 0.0, "band_venue": "concert", "band_concert_ratio": 0.5, "band_a2v": False,
            "band_a2v_vocals": True, "band_lipsync_confirmed": False,
            "lipsync_enabled": False, "lipsync_engine": "ltx_a2v", "lipsync_vocal_gender": "auto",
            "lipsync_vocal_share": 0.40, "lipsync_use_isolated_vocals": True,
            "use_clip_bank": False, "clip_bank_band_id": "auto", "clip_bank_max_share": 0.5,
            "clip_bank_generate_missing": True, "clip_bank_propose_save": True}
SHARE_STEP = 0.05
LEVELS_PL = {0: "wyłącznie narracja", 25: "sporadyczne ujęcia zespołu", 50: "równowaga fabuły i występu",
             75: "dominują ujęcia zespołu", 100: "wyłącznie występ muzyczny"}
BAND_ID0 = 81                         # musicians CHAR_81.. (never collide with story characters CHAR_01..)
LOC_CONCERT, LOC_STUDIO = "LOC_81", "LOC_82"
PLANNER_VERSION = 1


# ------------------------------------------------------------------ settings
def settings_of(budget: dict | None) -> dict:
    b = budget or {}
    out = {k: b.get(k, v) for k, v in DEFAULTS.items()}
    out["band_share"] = snap_share(out["band_share"])
    out["band_concert_ratio"] = min(1.0, max(0.0, round(float(out["band_concert_ratio"] or 0.0), 4)))
    out["lipsync_vocal_share"] = snap_share(out.get("lipsync_vocal_share") if out.get("lipsync_vocal_share") is not None else 0.40)
    if out.get("lipsync_engine") != "musetalk_exp":  # 1.0.15: also "musetalk" stored by older projects (old default)
        out["lipsync_engine"] = "ltx_a2v"
    if out.get("lipsync_vocal_gender") not in ("auto", "male", "female"):
        out["lipsync_vocal_gender"] = "auto"
    out["lipsync_enabled"] = bool(out.get("lipsync_enabled", False))
    out["lipsync_use_isolated_vocals"] = bool(out.get("lipsync_use_isolated_vocals", True))
    if out["band_venue"] not in VENUES:
        out["band_venue"] = "concert"
    return out


LIPSYNC_PROMPT_RULES_EN = (
    "close-up or medium close-up, frontal or slight three-quarter face clearly visible, "
    "natural subtle head and torso movement, moderate steady camera, face-illuminating lighting, "
    "microphone positioned below mouth without obscuring lips, vocalist singing only (no instrument in hands)"
)


def plan_lipsync_summary(shots: list[dict], vocal_timeline: dict | None, budget: dict | None) -> dict:
    """1.0.11: Compute planned singing vocalist time and estimated Lip-Sync operations.

    ``lipsync_vocal_share`` (default 40%) is the target share of visible singing vocalist shots
    ONLY within band-performance segments where active vocals actually occur — never across the
    whole video and never during instrumental intros, breaks, or outros.
    """
    st = settings_of(budget)
    regions = (vocal_timeline or {}).get("regions") or []
    voice_summ = ((vocal_timeline or {}).get("summary") or {}).get("voice_summary") or {}
    auto_gender = voice_summ.get("dominant_gender") or "uncertain"
    chosen_gender = st["lipsync_vocal_gender"] if st["lipsync_vocal_gender"] in ("male", "female") else auto_gender

    vocal_intervals = [
        (float(r["start"]), float(r["end"]), r.get("state"), r.get("vocal_role"))
        for r in regions
        if r.get("state") in ("singing", "spoken", "whispered") and r.get("allow_singing_lips", True)
    ]

    band_vocal_shots = []
    band_vocal_seconds = 0.0
    for sh in shots or []:
        kind = sh.get("kind") or sh.get("shot_kind") or "narrative"
        if kind not in ("performance_concert", "performance_studio"):
            continue
        t0 = float(sh.get("start") or 0.0)
        t1 = float(sh.get("end") or t0)
        dur = max(0.0, t1 - t0)
        if dur < 0.4:
            continue
        # Check overlap with verified active vocal regions
        ov = 0.0
        for vs, ve, _vst, _vr in vocal_intervals:
            a, b = max(t0, vs), min(t1, ve)
            if b > a:
                ov += (b - a)
        if ov >= min(dur * 0.55, 1.0):
            band_vocal_seconds += dur
            band_vocal_shots.append((sh, dur, ov))

    target_vocal_s = band_vocal_seconds * st["lipsync_vocal_share"] if st["lipsync_enabled"] else 0.0
    planned_s = 0.0
    planned_ids: list[str] = []
    if st["lipsync_enabled"] and target_vocal_s > 0.2:
        # Prefer 3–6 s shots with highest vocal coverage
        ranked = sorted(
            band_vocal_shots,
            key=lambda x: (abs(x[1] - 4.5), -(x[2] / max(0.01, x[1]))),
        )
        for sh, dur, _ov in ranked:
            if planned_s >= target_vocal_s and planned_ids:
                break
            planned_s += dur
            planned_ids.append(str(sh.get("id") or sh.get("clip_id") or len(planned_ids)))

    return {
        "enabled": st["lipsync_enabled"],
        "engine": st["lipsync_engine"],
        "vocal_gender_setting": st["lipsync_vocal_gender"],
        "resolved_gender": chosen_gender,
        "vocal_share_target": st["lipsync_vocal_share"],
        "use_isolated_vocals": st["lipsync_use_isolated_vocals"],
        "band_vocal_seconds": round(band_vocal_seconds, 2),
        "target_singing_seconds": round(target_vocal_s, 2),
        "planned_singing_seconds": round(planned_s, 2),
        "planned_lipsync_ops": len(planned_ids),
        "planned_shot_ids": planned_ids,
        "ambiguous_gender": chosen_gender == "uncertain",
    }


def snap_share(v) -> float:
    """0–1, exact value (the slider steps by 5 %, the number field accepts any value; a percentage > 1 works too)."""
    try:
        v = float(v or 0.0)
    except (TypeError, ValueError):
        v = 0.0
    if v > 1.0:
        v /= 100.0
    return round(min(1.0, max(0.0, v)), 4)


def enabled(budget) -> bool:
    return settings_of(budget)["band_share"] > 0.0


def deps(budget, level="montage"):
    """Fingerprint parts of the band settings. Empty when the band is off: projects of 1.0.2 keep their fingerprints."""
    st = settings_of(budget)
    if st["band_share"] <= 0:
        return {}
    if level in ("bible", "story"):  # who plays and where — not how much
        return {"band": True, "venue": st["band_venue"], "v": PLANNER_VERSION,
                **({"bank": st["clip_bank_band_id"]} if st["use_clip_bank"] else {})}
    return {"band": st, "v": PLANNER_VERSION}


def venue_targets(st) -> dict:
    """Screen-time fractions of the three kinds."""
    s = st["band_share"]
    if st["band_venue"] == "concert":
        c = s
    elif st["band_venue"] == "studio":
        c = 0.0
    else:
        c = s * st["band_concert_ratio"]
    return {"narrative": round(1.0 - s, 4), "performance_concert": round(c, 4), "performance_studio": round(s - c, 4)}


# ------------------------------------------------------------------ music → line-up
ELECTRONIC = re.compile(r"\b(edm|electronic|electro|house|techno|trance|dubstep|drum and bass|dnb|synthwave|synth-?pop|"
                        r"idm|ambient|downtempo|trap|hip[- ]?hop|lo-?fi|chillwave|electronica|club)\b", re.I)
SOLO_GENRE = re.compile(r"\b(singer[- ]songwriter|folk|acoustic|ballad|chanson|piano ballad)\b", re.I)
# 1.0.5: a rock / metal band plays guitar, bass and drums even when the analysis does not list the instruments
ROCK = re.compile(r"\b(rock|metal|punk|grunge|hardcore|thrash|metalcore|deathcore|djent|doom|sludge|stoner|emo|shoegaze|"
                  r"garage|nu[- ]metal|post[- ]hardcore|hard rock|alternative)\b", re.I)
ROCK_CORE = ("guitarist", "bassist", "drummer")
INSTR = [  # (role, regex on the instrumentation text, instrument description)
    ("guitarist", r"\b(electric guitars?|guitars?|riffs?)\b", "electric guitar"),
    ("bassist", r"\b(bass guitar|electric bass|double bass|upright bass|bass(?!\s*drum)(?![- ]?(?:line)?\s*synth))\b", "bass guitar"),
    ("drummer", r"\b(drum kit|drums|drummer|snare|cymbals?|toms?)\b", "drum kit"),
    ("keyboardist", r"\b(piano|keyboards?|organ|rhodes|electric piano|wurlitzer)\b", "keyboard"),
    ("synth_player", r"\b(synth(?:esizer)?s?|pads?|arpeggiat\w*|sequencer)\b", "analog synthesizer"),
    ("violinist", r"\b(violins?|fiddle|strings? section|string quartet)\b", "violin"),
    ("cellist", r"\b(cellos?)\b", "cello"),
    ("saxophonist", r"\b(sax(?:ophone)?s?)\b", "saxophone"),
    ("trumpeter", r"\b(trumpets?|brass|horns? section)\b", "trumpet"),
]
ROLE_PL = {"vocalist": "Wokalista", "guitarist": "Gitarzysta", "bassist": "Basista", "drummer": "Perkusista",
           "keyboardist": "Klawiszowiec", "synth_player": "Syntezatory", "producer": "Producent (elektronika)",
           "violinist": "Skrzypek", "cellist": "Wiolonczelista", "saxophonist": "Saksofonista", "trumpeter": "Trębacz"}
ROLE_EN = {"vocalist": "lead vocalist", "guitarist": "guitarist", "bassist": "bass player", "drummer": "drummer",
           "keyboardist": "keyboard player", "synth_player": "synthesizer player", "producer": "electronic music producer",
           "violinist": "violinist", "cellist": "cellist", "saxophonist": "saxophonist", "trumpeter": "trumpet player"}
MAX_MEMBERS = 5


def _txt(v):
    if isinstance(v, dict):
        en = v.get("en")
        if isinstance(en, dict):
            return str(en.get("value") or "")
        return str(v.get("value") or en or "")
    return str(v or "")


def music_profile(analysis: dict | None, ctx: dict | None = None, extra_text: str = "") -> dict:
    """What the analysis says about genre, instruments and vocals (texts of Music Flamingo / DSP), plus the solo parts
    it names. Nothing is guessed beyond the texts: an empty analysis gives an empty profile."""
    a = analysis or {}
    mf = (a.get("music_flamingo") or {}).get("answers") or {}
    genre = " ".join(x for x in (_txt(a.get("genre")), mf.get("genre") or "") if x)
    instr = " ".join(x for x in (_txt(a.get("instrumentation")), mf.get("instruments") or "") if x)
    vocals = " ".join(x for x in (_txt(a.get("vocals")), mf.get("vocals") or "") if x)
    extra = extra_text or ""
    has_text = bool(((ctx or {}).get("lyrics") or {}).get("has_text"))
    no_voc = re.search(r"\b(no vocals?|instrumental (?:track|piece|only)|without vocals?|purely instrumental)\b", vocals + " " + instr, re.I)
    voc_words = re.search(r"\b(vocals?|sing(?:s|ing|er)?|rap(?:s|ping|per)?|voice|choir)\b", vocals + " " + instr + " " + extra, re.I)
    has_vocals = has_text or (bool(voc_words) and not no_voc)
    gender = ("female" if re.search(r"\b(female|woman|women)\b", vocals, re.I) else
              "male" if re.search(r"\b(male|man|men)\b", vocals, re.I) else None)
    src = instr + " " + extra
    found = []
    for role, rx, desc in INSTR:
        if re.search(rx, src, re.I):
            found.append(role)
    electronic = bool(ELECTRONIC.search(genre + " " + extra))
    if electronic and re.search(r"\b(electronic drums?|drum machine|programmed drums?|808|kick)\b", src, re.I) \
            and not re.search(r"\b(live drums?|acoustic drums?|drum kit|drummer)\b", src, re.I):
        found = [r for r in found if r != "drummer"]
    if re.search(r"\b(synth[- ]?bass|808|bass synth)\b", src, re.I) and not re.search(r"\b(bass guitar|electric bass|double bass)\b", src, re.I):
        found = [r for r in found if r != "bassist"]
    return {"genre_text": genre.strip(), "instrumentation_text": instr.strip(), "vocals_text": vocals.strip(),
            "has_vocals": bool(has_vocals), "vocal_gender": gender, "instruments": found, "electronic": electronic,
            "solo_genre": bool(SOLO_GENRE.search(genre + " " + extra)),
            "rock": bool(ROCK.search(genre + " " + extra)) and not electronic,
            "solos": solo_parts(a, ctx)}


def complete_profile(prof: dict) -> dict:
    """A stored profile of an earlier version (without the ``rock`` flag) read with the rules of this version."""
    p = dict(prof or {})
    if "rock" not in p:
        p["rock"] = bool(ROCK.search(p.get("genre_text") or "")) and not p.get("electronic")
    return p


def solo_parts(analysis, ctx=None):
    """Segments the analysis itself calls a solo (label or per-segment description). Returns
    [{segment_id, start, end, instrument|None}] — empty when nothing is recognised."""
    out = []
    det = {s.get("id"): s for s in ((analysis or {}).get("segments_detailed") or {}).get("items") or []}
    for seg in (ctx or {}).get("segments") or []:
        label = str(seg.get("type") or "")
        d = det.get(seg["id"]) or {}
        desc = " ".join(str(v) for v in ((d.get("music_flamingo") or {}).get("answers_en") or {}).values())
        m = re.search(r"\b(guitar|bass|drum|piano|keyboard|synth\w*|sax\w*|violin|trumpet)\w*\s+solo\b", desc, re.I)
        if "solo" in label.lower() or m:
            out.append({"segment_id": seg["id"], "start": seg["start"], "end": seg["end"],
                        "instrument": (m.group(1).lower() if m else None)})
    return out


def lineup(profile: dict) -> list[dict]:
    """Performers that fit the music. Electronic → producer at synths / pads (+ singer); instrumental → no singer;
    singer-songwriter → one singer playing the instrument; a rock line-up only when the instruments say so."""
    roles = list(profile.get("instruments") or [])
    voc = profile.get("has_vocals")
    out = []
    if profile.get("electronic"):
        if voc:
            out.append("vocalist")
        out.append("producer")
        out += [r for r in roles if r in ("guitarist", "drummer", "violinist", "cellist", "saxophonist", "trumpeter", "keyboardist")]
    elif profile.get("solo_genre") and len(roles) <= 2:
        out.append("vocalist" if voc else (roles[0] if roles else "keyboardist"))
        if not voc:
            out += roles[1:]
    else:
        if voc:
            out.append("vocalist")
        if profile.get("rock"):  # 1.0.5: guitar, bass and drums first (the usual line-up of the genre), then the rest
            roles = list(ROCK_CORE) + [r for r in roles if r not in ROCK_CORE]
        out += roles
        if not out:
            out = ["vocalist", "keyboardist"] if voc else ["keyboardist"]
    seen, res = set(), []
    for r in out:
        if r not in seen:
            seen.add(r)
            res.append(r)
    res = res[:MAX_MEMBERS]
    solo_singer = profile.get("solo_genre") and len(roles) <= 2 and voc
    members = []
    for i, r in enumerate(res):
        instr = None
        if r == "vocalist" and solo_singer and roles:
            instr = dict((x[0], x[2]) for x in INSTR).get(roles[0])
        elif r != "vocalist":
            instr = "synthesizers, sampler and drum pads" if r == "producer" else dict((x[0], x[2]) for x in INSTR).get(r)
        members.append({"id": f"CHAR_{BAND_ID0 + i:02d}", "role": r, "role_pl": ROLE_PL.get(r, r), "role_en": ROLE_EN.get(r, r),
                        "instrument_en": instr, "sings": r == "vocalist",
                        "gender": profile.get("vocal_gender") if r == "vocalist" else None})
    return members


# ------------------------------------------------------------------ fallback bible items (LLM refines them)
_LOOKS = [  # distinct, generator-friendly looks; LLM output replaces them when valid
    ("short black hair with a shaved undercut", "angular face, sharp cheekbones, dark brown eyes", "lean",
     "black leather jacket over a plain white T-shirt", ["short black undercut hair", "black leather jacket", "silver hoop earring"]),
    ("shoulder-length wavy auburn hair", "freckled oval face, green eyes", "slim",
     "dark green corduroy shirt with rolled sleeves", ["wavy auburn shoulder-length hair", "green corduroy shirt", "freckles"]),
    ("shaved head", "broad face, short dark beard, brown eyes", "stocky",
     "grey sleeveless band T-shirt and black jeans", ["shaved head", "short dark beard", "grey sleeveless T-shirt"]),
    ("long straight platinum blonde hair", "pale narrow face, blue eyes, thin eyebrows", "tall and slim",
     "oversized burgundy knit sweater", ["long platinum blonde hair", "burgundy knit sweater", "round wire glasses"]),
    ("curly dark hair tied in a bun", "warm brown skin, round face, dark eyes", "medium build",
     "mustard yellow bomber jacket", ["curly dark hair in a bun", "mustard yellow bomber jacket", "small nose ring"]),
]


def fallback_member(m: dict, i: int, style_en: str = "") -> dict:
    hair, face, build, wear, traits = _LOOKS[i % len(_LOOKS)]
    who = {"female": "woman", "male": "man"}.get(m.get("gender") or "", "musician")
    instr = (f" playing the {m['instrument_en']}" if m.get("instrument_en") else "") \
        + (" and singing at a black microphone" if m.get("sings") else "")
    return {"id": m["id"], "name_pl": m["role_pl"], "age_range": "25-35", "face_en": face, "build_en": build, "hair_en": hair,
            "wardrobe_en": wear, "distinctive_features_en": traits[2], "personality_pl": "skupiony, pewny na scenie",
            "story_role_pl": f"muzyk zespołu — {m['role_pl'].lower()}", "performer": True, "band_role": m["role"],
            "instrument_en": m.get("instrument_en"), "sings": m.get("sings", False),
            "reference_prompt_en": (f"Portrait of a {who}, {m['role_en']}{instr}, {face}, {hair}, wearing {wear}. "
                                    f"{style_en}".strip()),
            "invariant_traits_en": list(traits)}


def fallback_venues(style_en: str = "") -> list[dict]:
    return [
        {"id": LOC_CONCERT, "name_pl": "Scena koncertowa", "architecture_en": "medium-sized club stage with a black drum riser, "
         "amplifier stacks and a lighting truss", "era_en": "contemporary", "time_of_day_en": "night",
         "weather_en": "indoor, light haze", "lighting_en": "coloured stage spotlights and backlight cutting through haze",
         "key_elements_en": ["drum riser", "amplifier stacks", "lighting truss", "microphone stands", "haze"],
         "reference_prompt_en": "Empty concert stage of a club at night, drum riser, amplifiers, microphone stands, coloured "
                                f"spotlights in light haze, audience space in darkness. {style_en}".strip(),
         "performance_venue": "concert"},
        {"id": LOC_STUDIO, "name_pl": "Studio / sala prób", "architecture_en": "intimate recording studio live room with wooden "
         "acoustic panels, rugs and cables on the floor", "era_en": "contemporary", "time_of_day_en": "evening",
         "weather_en": "indoor", "lighting_en": "warm practical lamps and soft window light",
         "key_elements_en": ["acoustic panels", "rugs", "studio microphones", "headphones", "cables"],
         "reference_prompt_en": "Empty recording studio live room, wooden acoustic panels, rugs, studio microphones on stands, "
                                f"headphones, warm practical lamps. {style_en}".strip(),
         "performance_venue": "studio"},
    ]


def merge_band(bible_data: dict, members: list[dict], venues: list[dict], meta: dict) -> dict:
    """Musicians as characters (``performer``), venues as locations, band metadata in ``bible['band']``.
    Story characters / locations are untouched; earlier band items are replaced."""
    import copy
    from src.director import bandcheck as BC
    b = copy.deepcopy(bible_data or {})
    ids = {m["id"] for m in members} | {v["id"] for v in venues}
    # 1.0.5: musicians are performers seen on the stage and in the studio — never story characters, never invisible
    members = [{**m, "performer": True, "visible": True, "story_character": False} for m in members]
    venues = [{**v, "purpose_en": "concert stage" if v.get("performance_venue") == "concert" else "recording studio"}
              for v in venues]
    b["characters"] = [c for c in b.get("characters") or [] if not c.get("performer") and c.get("id") not in ids] + members
    b["locations"] = [l for l in b.get("locations") or [] if not l.get("performance_venue") and l.get("id") not in ids] + venues
    meta = dict(meta or {})
    meta["instruments"] = BC.instrument_items(members)
    meta.setdefault("vocalist_is_story_character", False)
    s = BC.sections(b)
    meta["sections"] = {"story_characters": [c["id"] for c in s["story_characters"]],
                        "musicians": [c["id"] for c in s["musicians"]],
                        "story_locations": [l["id"] for l in s["story_locations"]],
                        "concert_stage": (s["concert_stage"] or {}).get("id"), "studio": (s["studio"] or {}).get("id"),
                        "instruments": [i["id"] for i in meta["instruments"]]}
    b["band"] = meta
    return b


def band_members(bible_data):
    return [c for c in (bible_data or {}).get("characters") or [] if c.get("performer")]


def venue_location(bible_data, kind):
    want = "concert" if kind == "performance_concert" else "studio"
    for l in (bible_data or {}).get("locations") or []:
        if l.get("performance_venue") == want:
            return l
    return None


# ------------------------------------------------------------------ shot kinds
AFFINITY = {"low": -0.35, "medium": 0.0, "high": 0.35}
CHORUS = re.compile(r"\b(chorus|refrain|hook|drop|climax)\b", re.I)


def _seg_at(ctx, t):
    for s in ctx.get("segments") or []:
        if s["start"] - 1e-6 <= t < s["end"]:
            return s
    segs = ctx.get("segments") or []
    return segs[-1] if segs else None


def _overlap(a0, a1, regions):
    tot = 0.0
    for r in regions or []:
        tot += max(0.0, min(a1, r["end"]) - max(a0, r["start"]))
    return tot / max(1e-6, a1 - a0)


def shot_weight(shot, ctx, scenes_by_id=None):
    """How well a shot suits the band (music dramaturgy): energy, instrumental parts, choruses, scene affinity;
    a verse line sung in the shot leans to the story."""
    t0, t1 = shot["start"], shot["end"]
    seg = _seg_at(ctx, (t0 + t1) / 2) or {}
    e = seg.get("energy")
    e = 0.5 if e is None else float(e)
    inst = _overlap(t0, t1, ctx.get("instrumental_regions"))
    chorus = 1.0 if CHORUS.search(str(seg.get("type") or "")) else 0.0
    lyr = 1.0 if (shot.get("lines") or any(ln.get("tier") == "anchor" and ln.get("start") is not None and t0 <= ln["start"] < t1
                                            for ln in ctx.get("lines") or [])) else 0.0
    sc = (scenes_by_id or {}).get(shot.get("scene_id")) or {}
    aff = AFFINITY.get(sc.get("performance_affinity") or "medium", 0.0)
    return round(0.7 * e + 0.5 * inst + 0.3 * chorus - 0.2 * lyr * (1.0 - chorus) + aff, 4)


def tolerance_frames(shots, total_frames):
    """Half of the median shot: the share cannot be met more exactly without moving cuts (which never happens)."""
    d = sorted(s["end_frame"] - s["start_frame"] for s in shots) or [0]
    return max(1, int(round(d[len(d) // 2] / 2)))


def assign_kinds(shots, ctx, settings, scenes_by_id=None):
    """Set ``shot_kind`` on every shot. Returns statistics (target vs planned shares, spread over the song)."""
    st = settings_of(settings) if "band_share" in (settings or {}) else settings
    share = st["band_share"]
    total = sum(s["end_frame"] - s["start_frame"] for s in shots) or 1
    w = {s["id"]: shot_weight(s, ctx, scenes_by_id) for s in shots}
    wm = sum(w.values()) / max(1, len(w))
    perf = set()
    if share >= 1.0 - 1e-9:
        perf = {s["id"] for s in shots}
    elif share > 0:
        acc_t = acc_p = 0.0
        prev = False
        for s in shots:  # error diffusion: even spread over the song, music decides where exactly
            d = s["end_frame"] - s["start_frame"]
            acc_t += share * d
            deficit = acc_t - acc_p
            bias = 0.9 * (w[s["id"]] - wm) * d + (0.15 * d if prev else -0.05 * d)
            if deficit + bias >= d / 2:
                perf.add(s["id"])
                acc_p += d
                prev = True
            else:
                prev = False
        tol = tolerance_frames(shots, total)
        for _ in range(len(shots)):  # exact-share correction: flip the shot that fixes the most, music-wise best
            got = sum(s["end_frame"] - s["start_frame"] for s in shots if s["id"] in perf)
            err = got - share * total
            if abs(err) <= tol:
                break
            cand = [s for s in shots if (s["id"] in perf) == (err > 0)]
            best = None
            for s in cand:
                d = s["end_frame"] - s["start_frame"]
                new = abs(err - d) if err > 0 else abs(err + d)
                if new >= abs(err):
                    continue
                key = (new, w[s["id"]] if err > 0 else -w[s["id"]])
                if best is None or key < best[0]:
                    best = (key, s)
            if best is None:
                break
            perf.symmetric_difference_update({best[1]["id"]})
    tg = venue_targets(st)
    _venues(shots, perf, st, ctx)
    for s in shots:
        if s["id"] not in perf:
            s["shot_kind"] = "narrative"
    return stats(shots, tg, ctx.get("duration"))


def _venues(shots, perf, st, ctx):
    """Concert / studio per run of consecutive performance shots (no flicker between venues inside one run)."""
    runs, cur = [], []
    for s in shots:
        if s["id"] in perf:
            if cur and cur[-1]["end_frame"] != s["start_frame"]:
                runs.append(cur)
                cur = []
            cur.append(s)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    if st["band_venue"] in ("concert", "studio"):
        k = "performance_concert" if st["band_venue"] == "concert" else "performance_studio"
        for r in runs:
            for s in r:
                s["shot_kind"] = k
        return
    ratio = st["band_concert_ratio"]
    energy = []
    for r in runs:
        es = [(_seg_at(ctx, (s["start"] + s["end"]) / 2) or {}).get("energy") for s in r]
        es = [x for x in es if x is not None]
        energy.append(sum(es) / len(es) if es else 0.5)
    em = sum(energy) / max(1, len(energy))
    # a long run is split into blocks of ≤ 4 shots so a 50/50 mix is reachable inside one long performance part
    blocks, ben = [], []
    for r, e in zip(runs, energy):
        for i in range(0, len(r), 4):
            blocks.append(r[i:i + 4])
            ben.append(e)
    acc_t = acc_c = 0.0
    for r, e in zip(blocks, ben):
        d = sum(s["end_frame"] - s["start_frame"] for s in r)
        acc_t += ratio * d
        concert = (acc_t - acc_c) + 0.8 * (e - em) * d >= d / 2
        if ratio >= 1.0:
            concert = True
        elif ratio <= 0.0:
            concert = False
        if concert:
            acc_c += d
        for s in r:
            s["shot_kind"] = "performance_concert" if concert else "performance_studio"


def stats(shots, targets=None, duration=None):
    total = sum(s["end_frame"] - s["start_frame"] for s in shots) or 1
    got = {k: 0 for k in KINDS}
    for s in shots:
        got[s.get("shot_kind") or "narrative"] += s["end_frame"] - s["start_frame"]
    planned = {k: round(v / total, 4) for k, v in got.items()}
    out = {"planned": planned, "target": targets, "tolerance_frames": tolerance_frames(shots, total),
           "tolerance_share": round(tolerance_frames(shots, total) / total, 4)}
    if shots:  # spread: performance share in each third of the song (a share in one block only = bad spread)
        f0, f1 = shots[0]["start_frame"], shots[-1]["end_frame"]
        thirds = []
        for k in range(3):
            a, b = f0 + (f1 - f0) * k / 3, f0 + (f1 - f0) * (k + 1) / 3
            tot = perf = 0.0
            for s in shots:
                o = max(0.0, min(b, s["end_frame"]) - max(a, s["start_frame"]))
                tot += o
                if (s.get("shot_kind") or "narrative") != "narrative":
                    perf += o
            thirds.append(round(perf / tot, 3) if tot else 0.0)
        out["performance_by_third"] = thirds
    if targets:
        perf_t = targets["performance_concert"] + targets["performance_studio"]
        perf_p = planned["performance_concert"] + planned["performance_studio"]
        out["performance_target"] = round(perf_t, 4)
        out["performance_planned"] = round(perf_p, 4)
        out["within_tolerance"] = abs(perf_t - perf_p) <= out["tolerance_share"] + 1e-9
    return out


# ------------------------------------------------------------------ clip budget
def split_budget(max_clips, n_narr_need, n_perf_need, share):
    """Clips for the story and for the band inside ONE budget (never max_clips for each)."""
    max_clips = int(max_clips)
    if n_perf_need <= 0:
        return max_clips, 0
    if n_narr_need <= 0:
        return 0, min(max_clips, n_perf_need)
    perf = min(n_perf_need, max(1, int(round(max_clips * share))))
    narr = max(1, max_clips - perf)
    if narr + perf > max_clips:
        perf = max(1, max_clips - narr)
    spare = max_clips - narr - perf
    if spare > 0 and n_perf_need > perf:  # narrative needs fewer than its part: the rest serves the band
        perf += min(spare, n_perf_need - perf)
    return narr, perf


def perf_windows(shots, clip_f):
    """Consecutive performance shots of one kind form takes of at most one clip length; inside a take the clip time
    follows the song time (source = shot start − take start)."""
    wins, cur = [], None
    for s in shots:
        k = s.get("shot_kind") or "narrative"
        if k == "narrative":
            cur = None
            continue
        if cur and cur["kind"] == k and cur["end_frame"] == s["start_frame"] and s["end_frame"] - cur["anchor_frame"] <= clip_f:
            cur["shots"].append(s)
            cur["end_frame"] = s["end_frame"]
        else:
            cur = {"kind": k, "anchor_frame": s["start_frame"], "end_frame": s["end_frame"], "shots": [s]}
            wins.append(cur)
    return wins


def _pick_even(n_items, n_pick):
    if n_pick >= n_items:
        return list(range(n_items))
    if n_pick <= 0:
        return []
    return sorted({min(n_items - 1, int((i + 0.5) * n_items / n_pick)) for i in range(n_pick)})


def _resolve_vocal_gender(ctx: dict | None, st: dict) -> str:
    want = st.get("lipsync_vocal_gender") or "auto"
    if want in ("male", "female"):
        return want
    vtl = (ctx or {}).get("vocal_timeline") or {}
    dom = ((vtl.get("summary") or {}).get("voice_summary") or {}).get("dominant_gender")
    if dom in ("male", "female"):
        return dom
    return "uncertain"


def allocate_performance(shots, budget_clips, clip_s, fps, ctx, members, settings, id_of=None):
    """Performance clips for the performance shots. Returns (clips, info, conflicts).

    1.0.13: When ``lipsync_enabled`` is active and ``lipsync_vocal_share > 0``:
    1. Identifies windows with verified active vocal activity (never instrumental intros/breaks/outros).
    2. Reserves ``lipsync_required=True`` vocal takes FIRST up to ``lipsync_vocal_share`` of vocal performance time.
    3. Builds real Lip-Sync clip contracts (``lipsync_required``, ``lipsync_engine``, ``vocalist_id``,
       ``vocal_mode``, ``audio_binding``, ``required_frame_range``, ``song_id``, ``production_status``).
    4. Only remaining takes are allocated as ``no_vocals`` instrumental/band clips for ClipBank / reuse.
    """
    from src import logging_hub as LH

    st = settings_of(settings)
    clip_f = round(clip_s * fps)
    wins = perf_windows(shots, clip_f)
    n = min(len(wins), max(0, int(budget_clips)))
    conflicts = []
    if wins and n <= 0:
        conflicts.append({"kind": "no_clip_budget_for_band", "message_pl": "Budżet klipów nie zostawia miejsca na ujęcia zespołu."})
        n = 1

    # Strict role separation: vocalists do not play instruments; instrumentalists do not sing
    resolved_gender = _resolve_vocal_gender(ctx, st)
    norm_members = []
    for m in members or []:
        mc = dict(m)
        role = mc.get("band_role") or mc.get("role")
        if role == "vocalist" or mc.get("sings"):
            mc["sings"] = True
            mc["instrument_en"] = None
            if resolved_gender in ("male", "female") and not mc.get("gender"):
                mc["gender"] = resolved_gender
        else:
            mc["sings"] = False
        norm_members.append(mc)
    members = norm_members

    vocal_member = None
    if resolved_gender in ("male", "female"):
        vocal_member = next((m for m in members if m.get("sings") and m.get("gender") == resolved_gender), None)
    if vocal_member is None:
        vocal_member = next((m for m in members if m.get("sings")), None)
    if vocal_member is None and st.get("lipsync_enabled") and st.get("lipsync_vocal_share", 0) > 0:
        # Flow-only ClipBank band with empty lineup: create deterministic vocalist contract slot so planner
        # reserves Lip-Sync clips and ClipBank / pre-storyboard check verifies vocalist reference or base clip.
        g_eff = resolved_gender if resolved_gender in ("male", "female") else None
        vocal_member = {
            "id": f"CHAR_{BAND_ID0:02d}",
            "role": "vocalist",
            "band_role": "vocalist",
            "role_pl": "Wokalistka" if g_eff == "female" else "Wokalista",
            "role_en": "lead vocalist",
            "instrument_en": None,
            "sings": True,
            "gender": g_eff,
            "synthetic_placeholder": True,
        }

    # Evaluate vocal eligibility of every performance window
    win_music = []
    qualifying_vocal_wins = []
    excluded_reasons = {}
    for i, w in enumerate(wins):
        t_a, t_b = w["anchor_frame"] / fps, w["end_frame"] / fps
        mus = music_at(ctx, t_a, t_b)
        win_music.append(mus)
        rec_mode = mus.get("recommended_vocal_mode") or "no_vocals"
        seg_type = str(mus.get("segment_type") or "").lower()
        inst_frac = float(mus.get("instrumental_fraction") or 0.0)
        dur_s = t_b - t_a
        if seg_type in ("intro", "inst", "instrumental", "solo", "break", "outro", "silence") and inst_frac >= 0.45:
            excluded_reasons[i] = f"sekcja instrumentalna ({seg_type or 'inst'})"
        elif not mus.get("allow_singing_lips") or rec_mode not in ("singing", "spoken", "whispered"):
            excluded_reasons[i] = f"brak potwierdzonego śpiewu (stan={mus.get('vocal_state')})"
        elif inst_frac >= 0.45:
            excluded_reasons[i] = f"zbyt duży udział ciszy/instrumentów ({inst_frac * 100:.0f}%)"
        elif dur_s < 0.8:
            excluded_reasons[i] = f"zbyt krótkie ujęcie ({dur_s:.2f}s)"
        else:
            qualifying_vocal_wins.append(i)

    # Step 1: Reserve Lip-Sync takes FIRST when enabled
    lipsync_own: set[int] = set()
    vocal_perf_frames = sum(wins[i]["end_frame"] - wins[i]["anchor_frame"] for i in qualifying_vocal_wins)
    target_ls_frames = 0
    if st.get("lipsync_enabled") and st.get("lipsync_vocal_share", 0) > 0 and wins:
        target_ls_frames = int(round(vocal_perf_frames * st["lipsync_vocal_share"]))
        if qualifying_vocal_wins and vocal_member and target_ls_frames > 0:
            # Leave 1 slot for reusable no_vocals ONLY when ClipBank is off and non-vocal takes exist
            non_voc_exists = len(qualifying_vocal_wins) < len(wins)
            reserve_inst = 1 if (non_voc_exists and not st.get("use_clip_bank") and n >= 2) else 0
            max_ls = max(1, n - reserve_inst)
            # Estimate how many takes needed to cover target_ls_frames, spread evenly across song
            avg_f = max(1.0, vocal_perf_frames / len(qualifying_vocal_wins))
            want_k = min(max_ls, len(qualifying_vocal_wins), max(1, int(round(target_ls_frames / avg_f))))
            even_pos = _pick_even(len(qualifying_vocal_wins), want_k)
            acc_f = 0
            for pos in even_pos:
                wi = qualifying_vocal_wins[pos]
                # Prefer a neighbouring qualifying window if its duration is closer to 3–6s
                best_wi = wi
                for cand_pos in (pos, pos - 1, pos + 1):
                    if 0 <= cand_pos < len(qualifying_vocal_wins):
                        cwi = qualifying_vocal_wins[cand_pos]
                        if cwi in lipsync_own:
                            continue
                        d_cur = (wins[best_wi]["end_frame"] - wins[best_wi]["anchor_frame"]) / fps
                        d_cnd = (wins[cwi]["end_frame"] - wins[cwi]["anchor_frame"]) / fps
                        score_cur = (0 if 2.5 <= d_cur <= 6.2 else abs(d_cur - 4.2)) - float(win_music[best_wi].get("sync_confidence") or 0)
                        score_cnd = (0 if 2.5 <= d_cnd <= 6.2 else abs(d_cnd - 4.2)) - float(win_music[cwi].get("sync_confidence") or 0)
                        if score_cnd + 0.15 < score_cur:
                            best_wi = cwi
                lipsync_own.add(best_wi)
                acc_f += wins[best_wi]["end_frame"] - wins[best_wi]["anchor_frame"]
            # If still significantly below target_ls_frames and budget remains, add another qualifying take
            for wi in qualifying_vocal_wins:
                if len(lipsync_own) >= max_ls or acc_f >= target_ls_frames * 0.85:
                    break
                if wi not in lipsync_own:
                    lipsync_own.add(wi)
                    acc_f += wins[wi]["end_frame"] - wins[wi]["anchor_frame"]
        elif st.get("lipsync_enabled") and st.get("lipsync_vocal_share", 0) > 0:
            vtl_has = bool(((ctx.get("vocal_timeline") or {}).get("summary") or {}).get("has_vocals"))
            if vtl_has and not qualifying_vocal_wins:
                conflicts.append({
                    "kind": "lipsync_no_qualifying_band_shots",
                    "message_pl": "Lip-Sync jest aktywny, ale żadne ujęcie zespołu nie wypadło w potwierdzonym fragmencie wokalnym.",
                })
            elif vtl_has and not vocal_member:
                conflicts.append({
                    "kind": "lipsync_missing_vocalist",
                    "message_pl": "Lip-Sync jest aktywny, ale wybrany zespół nie posiada zdefiniowanego wokalisty.",
                })

    # Step 2: Allocate remaining own clip slots across non-Lip-Sync windows proportionally by venue
    rem_n = max(0, n - len(lipsync_own))
    by_kind = {}
    for i, w in enumerate(wins):
        if i not in lipsync_own:
            by_kind.setdefault(w["kind"], []).append(i)
    own = set(lipsync_own)
    if rem_n > 0 and by_kind:
        dur = {k: sum(wins[i]["end_frame"] - wins[i]["anchor_frame"] for i in v) for k, v in by_kind.items()}
        tot = sum(dur.values()) or 1
        quota = {k: max(1, int(round(rem_n * dur[k] / tot))) for k in by_kind}
        while sum(quota.values()) > rem_n and any(q > 1 for q in quota.values()):
            k = max(quota, key=lambda x: quota[x] - rem_n * dur[x] / tot)
            quota[k] -= 1
        while sum(quota.values()) < rem_n:
            k = max(quota, key=lambda x: (len(by_kind[x]) - quota[x], dur[x]))
            if quota[k] >= len(by_kind[k]):
                break
            quota[k] += 1
        for k, idx in by_kind.items():
            q = min(quota.get(k, 0), len(idx))
            if q <= 0:
                continue
            if q < len(idx):
                weights = [sum(shot_weight(s, ctx) for s in wins[i]["shots"]) for i in idx]
                even = _pick_even(len(idx), q)
                chosen = set(idx[j] for j in even)
                for j in even:
                    for nb in (j - 1, j + 1):
                        if 0 <= nb < len(idx) and idx[nb] not in chosen and weights[nb] > weights[j] + 0.25:
                            chosen.discard(idx[j])
                            chosen.add(idx[nb])
                            break
                own |= chosen
            else:
                own |= set(idx)

    # When ClipBank is enabled and some non-Lip-Sync takes are not in own, ensure at least 1 no_vocals clip slot
    # exists per venue that has non-Lip-Sync takes (consumes_ai_budget will become False once matched to bank)
    all_by_kind = {}
    for i, w in enumerate(wins):
        all_by_kind.setdefault(w["kind"], []).append(i)
    for k, idx in all_by_kind.items():
        non_ls = [i for i in idx if i not in lipsync_own]
        if non_ls and not any((i in own and i not in lipsync_own) for i in non_ls):
            if st.get("use_clip_bank") or not any(i in own for i in idx):
                own.add(non_ls[0])

    audio_sha = ((ctx.get("audio") or {}).get("sha256")) or ctx.get("audio_sha256")
    global_off = float(((ctx.get("vocal_timeline") or {}).get("global_offset_seconds")) or ((ctx.get("p2") or {}).get("global_offset_seconds")) or 0.0)
    takes_per_kind = {k: len([i for i in v if i not in lipsync_own]) for k, v in all_by_kind.items()}
    own_per_kind = {k: sum(1 for i in v if (i in own and i not in lipsync_own)) for k, v in all_by_kind.items()}

    clips, by_id = [], {}
    cov_state = {"ptr": 0, "venues": set(), "angles": {}, "n_own": len(own), "n_venues": len(all_by_kind),
                 "no_vocals_by_kind": {}}
    for i, w in enumerate(wins):
        if i not in own:
            continue
        t_a = w["anchor_frame"] / fps
        t_b = w["end_frame"] / fps
        take_frames = w["end_frame"] - w["anchor_frame"]
        mus = win_music[i]
        venue_name = "concert" if w["kind"] == "performance_concert" else "studio"
        cid = id_of(len(clips)) if id_of else f"PERF_{len(clips) + 1:03d}"

        if i in lipsync_own and vocal_member:
            fr = "vocalist_mic"
            who = [vocal_member["id"]]
            vmode = mus.get("recommended_vocal_mode") if mus.get("recommended_vocal_mode") in ("singing", "spoken", "whispered") else "singing"
            mouth_visible = True
            ls_req = True
            clip_end_s = round(min(t_a + clip_s, float(ctx.get("duration") or (t_a + clip_s))), 4)
            binding = {
                "audio_sha256": audio_sha,
                "offset_s": round(global_off, 4),
                "start_s": round(t_a, 4),
                "end_s": round(t_b, 4),
                "clip_end_s": clip_end_s,
                "duration_s": round(t_b - t_a, 4),
                "clip_duration_s": float(clip_s),
                "source": "vocals" if st.get("lipsync_use_isolated_vocals", True) else "mix",
                "lipsync_claimed": True,
            }
            sync = dict(binding) if (st.get("lipsync_engine") != "musetalk_exp" or st.get("band_a2v")) else None
            c = {
                "id": cid, "scene_id": w["shots"][0]["scene_id"],
                "duration_seconds": clip_s, "duration_frames": clip_f,
                "fps": fps, "used_by_shots": [], "uses": [],
                "shot_kind": w["kind"], "performance_venue": venue_name,
                "framing": fr, "member_ids": who,
                "vocalist_id": vocal_member["id"],
                "vocalist_gender": vocal_member.get("gender") or resolved_gender,
                "vocal_mode": vmode, "vocalist_mouth_visible": mouth_visible,
                "lipsync_required": True,
                "lipsync_engine": st.get("lipsync_engine", "ltx_a2v"),
                "lipsync_use_isolated_vocals": bool(st.get("lipsync_use_isolated_vocals", True)),
                "required_frame_range": [0, int(take_frames)],
                "song_id": audio_sha,
                "production_status": "lipsync_pending",
                "sync_confidence": float(mus.get("sync_confidence") or 0.0),
                "audio_binding": binding,
                "anchor_frame": w["anchor_frame"], "anchor_s": round(t_a, 4), "audio_sync": sync,
                "music": mus, "camera_angle": "eye level frontal medium close-up",
            }
        else:
            # Non-Lip-Sync take: strictly no open-mouth frontal singing without Lip-Sync
            need_reusable = (takes_per_kind.get(w["kind"], 0) > own_per_kind.get(w["kind"], 0)
                             and cov_state["no_vocals_by_kind"].get(w["kind"], 0) == 0)
            fr, who, vmode = plan_framing(w, ctx, members, st, cov_state, force_no_vocals=True if not st.get("band_lipsync_confirmed") else need_reusable)
            if vmode != "no_vocals" and not st.get("band_lipsync_confirmed"):
                vmode = "no_vocals"
                if fr in ("vocalist_mic", "vocalist_profile"):
                    fr = "vocalist_silent"
            if vmode == "no_vocals":
                cov_state["no_vocals_by_kind"][w["kind"]] = cov_state["no_vocals_by_kind"].get(w["kind"], 0) + 1
            ls_req = False
            mouth_visible = False
            is_vocal_clip = vmode in ("singing", "spoken", "whispered")
            binding = {
                "audio_sha256": audio_sha,
                "offset_s": round(global_off, 4),
                "start_s": round(t_a, 4),
                "end_s": round(min(t_a + clip_s, float(ctx.get("duration") or (t_a + clip_s))), 4),
                "duration_s": float(clip_s),
                "source": "vocals" if (is_vocal_clip and st.get("band_a2v_vocals") and vocal_member) else "mix",
                "lipsync_claimed": False,
            }
            sync = dict(binding) if st.get("band_a2v") else None
            c = {
                "id": cid, "scene_id": w["shots"][0]["scene_id"],
                "duration_seconds": clip_s, "duration_frames": clip_f,
                "fps": fps, "used_by_shots": [], "uses": [],
                "shot_kind": w["kind"], "performance_venue": venue_name,
                "framing": fr, "member_ids": who,
                "vocal_mode": vmode, "vocalist_mouth_visible": mouth_visible,
                "lipsync_required": False,
                "production_status": "pending",
                "sync_confidence": float(mus.get("sync_confidence") or 0.0),
                "audio_binding": binding if is_vocal_clip else None,
                "anchor_frame": w["anchor_frame"], "anchor_s": round(t_a, 4), "audio_sync": sync,
                "music": mus, "camera_angle": camera_angle(fr, w["kind"], cov_state),
            }
        clips.append(c)
        by_id[cid] = c
        for s in w["shots"]:
            a, b_f = s["start_frame"] - w["anchor_frame"], s["end_frame"] - w["anchor_frame"]
            _use(c, s, a, b_f, fps, reuse=False, synced=bool(ls_req or sync))
            if ls_req:
                s["lipsync_required"] = True

    # takes without an own clip: reuse ONLY a non-Lip-Sync no_vocals clip of the same venue (NEVER downgrade a Lip-Sync clip!)
    prev_cid = None
    for i, w in enumerate(wins):
        if i in own:
            prev_cid = w["shots"][-1].get("clip_id")
            continue
        same_venue = [c for c in clips if c["shot_kind"] == w["kind"] and not c.get("lipsync_required")]
        no_voc_same = [c for c in same_venue if c.get("vocal_mode") == "no_vocals"]
        pool = no_voc_same
        if not pool and same_venue:
            fallback_c = min(same_venue, key=lambda x: len(x["used_by_shots"]))
            fallback_c["vocal_mode"] = "no_vocals"
            fallback_c["vocalist_mouth_visible"] = False
            fallback_c["audio_binding"] = None
            if fallback_c["framing"] in ("vocalist_mic", "vocalist_profile"):
                fallback_c["framing"] = "vocalist_silent"
            pool = [fallback_c]
        if not pool:
            # Create a dedicated non-Lip-Sync cutaway slot so we NEVER destroy a lipsync_required clip!
            venue_name = "concert" if w["kind"] == "performance_concert" else "studio"
            cid = id_of(len(clips)) if id_of else f"PERF_{len(clips) + 1:03d}"
            instr_pool = [m["id"] for m in members if not m.get("sings")]
            cut_c = {
                "id": cid, "scene_id": w["shots"][0]["scene_id"],
                "duration_seconds": clip_s, "duration_frames": clip_f,
                "fps": fps, "used_by_shots": [], "uses": [],
                "shot_kind": w["kind"], "performance_venue": venue_name,
                "framing": "full_band" if len(members) >= 2 else ("single_musician" if instr_pool else "gear_detail"),
                "member_ids": [m["id"] for m in members] if len(members) >= 2 else instr_pool[:1],
                "vocal_mode": "no_vocals", "vocalist_mouth_visible": False,
                "lipsync_required": False, "production_status": "pending",
                "sync_confidence": 0.0, "audio_binding": None,
                "anchor_frame": w["anchor_frame"], "anchor_s": round(w["anchor_frame"] / fps, 4),
                "audio_sync": None, "music": win_music[i],
                "camera_angle": camera_angle("full_band", w["kind"], cov_state),
            }
            clips.append(cut_c)
            by_id[cid] = cut_c
            pool = [cut_c]
        for s in w["shots"]:
            d = s["end_frame"] - s["start_frame"]
            cand = [c for c in pool if c["id"] != prev_cid] or pool
            c = min(cand, key=lambda x: (len(x["used_by_shots"]), x["id"]))
            a = 0 if d >= clip_f else min(clip_f - d, (len(c["used_by_shots"]) * round(fps * 0.7)) % max(1, clip_f - d + 1))
            _use(c, s, a, a + min(d, clip_f), fps, reuse=True, synced=False)
            prev_cid = c["id"]

    for c in clips:
        if len(c["used_by_shots"]) >= MOVING_FROM_USES and c["framing"] in ARC_FRAMINGS and not c.get("audio_sync") and not c.get("lipsync_required"):
            c["camera_move"] = "orbit"

    ls_clips = [c for c in clips if c.get("lipsync_required")]
    planned_ls_frames = sum(
        (s["end_frame"] - s["start_frame"])
        for s in shots
        if s.get("clip_id") in {c["id"] for c in ls_clips}
    )
    vtl_regs = ((ctx or {}).get("vocal_timeline") or {}).get("regions") or []
    song_voc_s = round(sum(
        max(0.0, float(r.get("end") or 0) - float(r.get("start") or 0))
        for r in vtl_regs if r.get("state") in ("singing", "spoken", "whispered") and r.get("allow_singing_lips", True)
    ), 2)
    zero_reason = None
    if st.get("lipsync_enabled") and st.get("lipsync_vocal_share", 0) > 0 and not ls_clips:
        zero_reason = next(
            (cf.get("message_pl") for cf in conflicts if "lipsync" in (cf.get("kind") or "")),
            None,
        ) or (f"Brak kwalifikujących się ujęć zespołu w fragmentach wokalnych (wykluczone okna: {len(excluded_reasons)}).")
    ls_summary = {
        "enabled": bool(st.get("lipsync_enabled")),
        "engine": st.get("lipsync_engine", "ltx_a2v"),
        "vocal_gender_setting": st.get("lipsync_vocal_gender", "auto"),
        "resolved_gender": resolved_gender,
        "use_isolated_vocals": bool(st.get("lipsync_use_isolated_vocals", True)),
        "vocal_share_target": float(st.get("lipsync_vocal_share", 0.40)),
        "song_active_vocal_seconds": song_voc_s,
        "band_vocal_seconds": round(vocal_perf_frames / fps, 2),
        "active_vocal_band_seconds": round(vocal_perf_frames / fps, 2),
        "target_singing_seconds": round(target_ls_frames / fps, 2),
        "planned_singing_seconds": round(planned_ls_frames / fps, 2),
        "lipsync_clips_count": len(ls_clips),
        "lipsync_clip_ids": [c["id"] for c in ls_clips],
        "qualifying_windows": len(qualifying_vocal_wins),
        "excluded_windows": len(excluded_reasons),
        "excluded_reasons_sample": [f"okno#{k + 1}: {v}" for k, v in list(excluded_reasons.items())[:8]],
        **({"zero_reason_pl": zero_reason} if zero_reason else {}),
    }
    LH.log(
        "director.lipsync",
        "WARNING" if (st.get("lipsync_enabled") and st.get("lipsync_vocal_share", 0) > 0 and not ls_clips) else "INFO",
        f"Planowanie Lip-Sync: enabled={ls_summary['enabled']}, engine={ls_summary['engine']}, "
        f"gender={resolved_gender}, udział_zadany={100 * ls_summary['vocal_share_target']:.0f}%, "
        f"aktywny_wokal_zespołu={ls_summary['active_vocal_band_seconds']}s, "
        f"zaplanowany_śpiew={ls_summary['planned_singing_seconds']}s, klipy_lipsync={len(ls_clips)} "
        f"(wykluczone_okna={len(excluded_reasons)})",
    )
    if excluded_reasons and st.get("lipsync_enabled"):
        LH.log("director.lipsync", "DEBUG", "Wykluczone okna występu: " + "; ".join(ls_summary["excluded_reasons_sample"]))

    reused = sum(s["end_frame"] - s["start_frame"] for s in shots if s.get("shot_kind") != "narrative" and s.get("reuses_material"))
    info = {"takes": len(wins), "clips": len(clips), "reused_seconds": round(reused / fps, 3),
            "clips_by_kind": {k: sum(1 for c in clips if c["shot_kind"] == k) for k in KINDS if k != "narrative"},
            "framings": {c["id"]: c["framing"] for c in clips},
            "coverage": coverage_summary(clips, members),
            "lipsync": ls_summary}
    return clips, info, conflicts


MOVING_FROM_USES = 3
ARC_FRAMINGS = {"full_band", "single_musician", "drums", "vocalist_profile", "vocalist_mic", "backlit_silhouette"}


def coverage_plan(members, venue=None):
    """1.0.5: framing targets in order of priority for the actual line-up: the whole band, the vocalist, each
    instrumentalist (the drummer at the kit), instrument close-ups, then other camera positions (stage, audience /
    control room, backlight, hands, gear). Roles that are not in the band never get a framing."""
    singer = next((m for m in members if m.get("sings")), None)
    instr = [m for m in members if m.get("instrument_en") and not m.get("sings")]
    every = [m["id"] for m in members]
    plan = []
    if len(members) >= 2:
        plan.append(("full_band", every))
    if singer:
        plan.append(("vocalist_mic", [singer["id"]]))
    for m in instr:
        plan.append(("drums" if m.get("band_role") == "drummer" else "single_musician", [m["id"]]))
    for m in instr:
        plan.append(("instrument_closeup", [m["id"]]))
    if len(members) >= 2:
        plan.append(("crowd_pov" if venue == "performance_concert" else "control_room" if venue == "performance_studio"
                     else "stage_pov", every))
        plan.append(("stage_pov", every))
        plan.append(("backlit_silhouette", every))
    elif members:
        plan.append(("single_musician", every))
    for m in instr:
        plan.append(("hands", [m["id"]]))
    plan.append(("gear_detail", []))
    return plan


def plan_framing(win, ctx, members, st, state, force_no_vocals=False):
    """Framing + vocal_mode of one own take.

    1.0.6 rules:
    * Vocal activity from ``vocal_timeline`` (never raw subtitle absence) decides whether singing/spoken/whispered
      is allowed in this time window.
    * During instrumental/silence/uncertain sections or when ``force_no_vocals=True`` (reusable clip),
      ``vocal_mode`` is ``no_vocals`` and we prefer instrumentalists, instrument close-ups, full band playing
      without singing, or ``vocalist_silent`` (lips closed, waiting for vocal entry).
    * Singing/spoken/whispered appears ONLY during a matching vocal fragment.
    * If lip-sync is not confirmed, ``vocalist_mic`` degrades to ``vocalist_profile`` (no visible frontal lip-sync).
    Returns ``(framing, member_ids, vocal_mode)``.
    """
    if not members:
        return "gear_detail", [], "no_vocals"
    t0 = win["shots"][0]["start"]
    t1 = win["shots"][-1]["end"]
    mus = music_at(ctx, t0, t1)
    rec_mode = "no_vocals" if force_no_vocals else (mus.get("recommended_vocal_mode") or "no_vocals")
    allow_vocal = (not force_no_vocals) and bool(mus.get("allow_singing_lips")) and rec_mode in ("singing", "spoken", "whispered")

    solo = next((x for x in (ctx.get("_band_solos") or []) if x["start"] <= t0 < x["end"] and x.get("instrument")), None)
    if solo and not st.get("use_clip_bank"):
        feat = next((m for m in members if m.get("instrument_en") and solo["instrument"][:4] in (m.get("instrument_en") or "")), None)
        if feat:
            return "instrument_closeup", [feat["id"]], "no_vocals"
    plan = coverage_plan(members, win["kind"])
    if st.get("use_clip_bank"):
        from src.clipbank.store import DETAILS
        plan = [entry for entry in plan if entry[0] not in DETAILS] or [("full_band", [m["id"] for m in members])]
    roomy = state.get("n_own", 99) >= 2 * max(1, state.get("n_venues", 1))
    if win["kind"] not in state["venues"] and plan[0][0] == "full_band" and (not state["venues"] or roomy):
        state["venues"].add(win["kind"])
        # Full band shots are ALWAYS no_vocals (instrumental / silent vocalist) unless explicitly in a vocal window
        # AND not forced reusable — even in vocal windows, default full_band to no_vocals to avoid fake lip-sync!
        return "full_band", list(plan[0][1]), "no_vocals"
    state["venues"].add(win["kind"])
    rest = [p for p in plan if p[0] != "full_band"] or plan
    fr, who = rest[0]
    for _ in range(len(rest)):
        fr, who = rest[state["ptr"] % len(rest)]
        state["ptr"] += 1
        if fr == "vocalist_mic" and not allow_vocal:
            if len(rest) > 1:
                continue  # instrumental or uncertain: prefer instrumentalists / no visible lips
            fr = "vocalist_silent"
        break
    if fr == "vocalist_mic":
        if not allow_vocal:
            fr = "vocalist_silent"
            return fr, list(who), "no_vocals"
        if not st.get("band_lipsync_confirmed"):
            fr = "vocalist_profile"  # lip-sync not confirmed: profile / shadow / back view
        return fr, list(who), rec_mode
    if fr in ("vocalist_profile",):
        if not allow_vocal:
            return "vocalist_silent", list(who), "no_vocals"
        return fr, list(who), rec_mode
    # All instrumentalist / close-up / POV / silhouette / gear shots are strictly no_vocals
    return fr, list(who), "no_vocals"


ANGLES = {  # camera positions per venue (a take never repeats the angle of the previous take with the same framing)
    "performance_concert": ["eye level from the front edge of the stage", "low angle from the stage floor",
                            "side view from the stage wings", "high angle from the lighting truss",
                            "three-quarter view from the side of the stage"],
    "performance_studio": ["eye level in the live room", "low angle from the floor between the cables",
                           "side view along the acoustic panels", "high angle from above the drum kit",
                           "three-quarter view from the corner of the room"],
}
FIXED_ANGLE = {"stage_pov": "from the back of the stage over the shoulders of the band",
               "crowd_pov": "from the audience in front of the stage", "control_room": "through the control room window"}


def camera_angle(framing, kind, state):
    if framing in FIXED_ANGLE:
        return FIXED_ANGLE[framing]
    opts = ANGLES.get(kind) or ANGLES["performance_concert"]
    used = state["angles"].setdefault(kind, {"i": 0, "by_framing": {}})
    for _ in range(len(opts)):
        a = opts[used["i"] % len(opts)]
        used["i"] += 1
        if used["by_framing"].get(framing) != a:
            break
    used["by_framing"][framing] = a
    return a


def coverage_summary(clips, members):
    """What the band clips cover: whole band, each musician (by role), instrument close-ups, camera angles."""
    role = {m["id"]: m.get("band_role") for m in members}
    out = {"full_band": 0, "roles": {}, "instrument_closeups": 0, "angles": sorted({c.get("camera_angle") for c in clips
                                                                                    if c.get("camera_angle")})}
    for c in clips:
        if c["framing"] in ("full_band", "stage_pov", "crowd_pov", "control_room", "backlit_silhouette"):
            out["full_band"] += 1
        elif c["framing"] in ("instrument_closeup", "hands"):
            out["instrument_closeups"] += 1
        for mid in c.get("member_ids") or []:
            if c["framing"] not in ("full_band", "stage_pov", "crowd_pov", "control_room", "backlit_silhouette"):
                r = role.get(mid) or mid
                out["roles"][r] = out["roles"].get(r, 0) + 1
    return out


def _use(c, s, a, b, fps, reuse, synced):
    c["used_by_shots"].append(s["id"])
    c["uses"].append({"shot": s["id"], "source_in_frame": a, "source_out_frame": b})
    s.update({"clip_id": c["id"], "source_in_frame": a, "source_out_frame": b, "source_in": round(a / fps, 4),
              "source_out": round(b / fps, 4), "reuses_material": reuse, "audio_locked": bool(synced and not reuse)})


def music_at(ctx, t0, t1):
    from src.lyrics import vocal_timeline as VT
    seg = _seg_at(ctx, (t0 + t1) / 2) or {}
    inst = _overlap(t0, t1, ctx.get("instrumental_regions"))
    lines = [ln["id"] for ln in ctx.get("lines") or [] if ln.get("start") is not None and t0 - 0.05 <= ln["start"] < t1]
    vtl = ctx.get("vocal_timeline")
    if vtl and vtl.get("regions"):
        vq = VT.query_interval(vtl, t0, t1)
        return {
            "segment_id": seg.get("id"), "segment_type": seg.get("type"), "energy": seg.get("energy"),
            "instrumental_fraction": round(vq["fractions"].get("instrumental", 0.0) + vq["fractions"].get("silence", 0.0), 3),
            "line_ids": vq.get("line_ids") or lines,
            "vocals": bool(vq.get("has_vocals")),
            "vocal_state": vq.get("dominant_state"),
            "vocal_fractions": vq.get("fractions"),
            "allow_singing_lips": bool(vq.get("allow_singing_lips")),
            "recommended_vocal_mode": vq.get("recommended_vocal_mode"),
            "sync_confidence": vq.get("sync_confidence", 0.0),
        }
    seg_type = str(seg.get("type") or "").lower()
    in_inst_seg = seg_type in ("intro", "inst", "instrumental", "solo", "break", "outro", "silence")
    has_voc = bool(lines) or (not in_inst_seg and inst < 0.5)
    return {"segment_id": seg.get("id"), "segment_type": seg.get("type"), "energy": seg.get("energy"),
            "instrumental_fraction": round(1.0 if in_inst_seg and not lines else inst, 3), "line_ids": lines,
            "vocals": has_voc,
            "vocal_state": "singing" if has_voc else "instrumental",
            "allow_singing_lips": bool(has_voc),
            "recommended_vocal_mode": "singing" if has_voc else "no_vocals",
            "sync_confidence": 0.7 if lines else 0.5}


FRAMINGS = ["full_band", "single_musician", "instrument_closeup", "hands", "backlit_silhouette", "drums",
            "vocalist_mic", "vocalist_silent", "stage_pov", "gear_detail"]
FRAMING_PL = {"full_band": "cały zespół", "single_musician": "pojedynczy muzyk", "instrument_closeup": "instrument",
              "hands": "dłonie muzyka", "backlit_silhouette": "sylwetka pod światło", "drums": "perkusja",
              "vocalist_mic": "wokalista przy mikrofonie", "vocalist_profile": "wokalista z profilu / pod światło",
              "vocalist_silent": "wokalista przy mikrofonie (bez śpiewu)",
              "stage_pov": "kamera z perspektywy sceny", "gear_detail": "detale sprzętu",
              "crowd_pov": "kamera z widowni", "control_room": "przez szybę reżyserki"}
FRAMING_SHOT = {"full_band": "wide", "single_musician": "medium", "instrument_closeup": "close_up", "hands": "insert",
                "backlit_silhouette": "medium_wide", "drums": "medium", "vocalist_mic": "medium_close",
                "vocalist_profile": "medium_close", "vocalist_silent": "medium", "stage_pov": "wide",
                "gear_detail": "insert", "crowd_pov": "wide", "control_room": "medium_wide"}
FRAMING_CAM = {"full_band": "dolly_in", "single_musician": "orbit", "instrument_closeup": "static", "hands": "static",
               "backlit_silhouette": "static", "drums": "handheld", "vocalist_mic": "dolly_in", "vocalist_profile": "static",
               "vocalist_silent": "static", "stage_pov": "dolly_out", "gear_detail": "static",
               "crowd_pov": "static", "control_room": "static"}


def choose_framing(win, ctx, members, st, state):
    """Rotation of varied framings fitting the musicians and the music at the take; returns (framing, member ids)."""
    t0 = win["shots"][0]["start"]
    t1 = win["shots"][-1]["end"]
    mus = music_at(ctx, t0, t1)
    roles = {(m.get("band_role") or m.get("role")): m for m in members}
    instr = [m for m in members if m.get("instrument_en")]
    singer = next((m for m in members if m.get("sings")), None)
    solo = next((x for x in (ctx.get("_band_solos") or []) if x["start"] <= t0 < x["end"] and x.get("instrument")), None)
    opts = list(FRAMINGS)
    if "drummer" not in roles:
        opts.remove("drums")
    if not instr:
        for f in ("instrument_closeup", "hands"):
            opts.remove(f)
    if not singer or not mus["vocals"]:
        opts.remove("vocalist_mic")
    if len(members) < 2:
        opts.remove("full_band")
    if solo:  # the analysis names the soloing instrument: feature it
        feat = next((m for m in instr if solo["instrument"] and solo["instrument"][:4] in (m.get("instrument_en") or "")), None)
        if feat:
            state["prev"] = "instrument_closeup"
            return "instrument_closeup", [feat["id"]]
    i = state["i"]
    for _ in range(len(opts)):
        f = opts[i % len(opts)]
        i += 1
        if f != state["prev"]:
            break
    state["i"], state["prev"] = i, f
    if f == "vocalist_mic" and not st.get("band_lipsync_confirmed"):
        f = "vocalist_profile"  # lip-sync not confirmed: no long frontal close-up of the singing vocalist
    if f in ("full_band", "stage_pov", "backlit_silhouette"):
        who = [m["id"] for m in members]
    elif f == "drums":
        who = [roles["drummer"]["id"]]
    elif f in ("vocalist_mic", "vocalist_profile"):
        who = [singer["id"]]
    elif f in ("instrument_closeup", "hands"):
        who = [instr[(i // 2) % len(instr)]["id"]]
    elif f == "single_musician":
        pool = [m for m in members if not m.get("sings")] or members
        who = [pool[(i // 3) % len(pool)]["id"]]
    else:
        who = []
    return f, who


# ------------------------------------------------------------------ prompts (deterministic fallback; LLM may refine)
def _traits(c):
    return ", ".join((c.get("invariant_traits_en") or [])[:3])


NO_VOCALS_CUE_INTRO = (
    "The band performs an instrumental introduction. The vocalist remains silent, lips closed, "
    "waiting for the vocal entry. No singing, no speaking, no lip movement."
)
NO_VOCALS_CUE_SECTION = (
    "The band performs an instrumental section. The vocalist remains silent, lips closed, "
    "no singing, no speaking, no lip movement."
)


def member_text(m, instruments=None, vocal_mode="no_vocals"):
    ins = next((i for i in instruments or [] if i.get("member_id") == m.get("id")), None)
    if m.get("instrument_en"):
        detail = ((ins or {}).get("invariant_traits_en") or [None])[0] if ins and m.get("band_role") != "vocalist" else None
        instr = f" playing the {m['instrument_en']}" + (f" ({detail})" if detail and detail not in m["instrument_en"] else "")
    elif m.get("sings"):
        if vocal_mode == "singing":
            instr = " singing at the microphone"
        elif vocal_mode == "spoken":
            instr = " speaking calmly into the microphone"
        elif vocal_mode == "whispered":
            instr = " whispering softly near the microphone"
        else:
            instr = " standing silently at the microphone with lips closed, waiting"
    else:
        instr = ""
    return f"the {ROLE_EN.get(m.get('band_role'), 'musician')} ({_traits(m)}){instr}"


def _instrument_of(m, instruments):
    ins = next((i for i in instruments or [] if i.get("member_id") == m.get("id")), None)
    return (ins or {}).get("description_en") or m.get("instrument_en") or "instrument"


def template_prompt(clip, bible_data, style_en=""):
    """A complete, valid clip prompt (validate.clip_prompt rules) without the LLM."""
    members = {m["id"]: m for m in band_members(bible_data)}
    who = [members[i] for i in clip.get("member_ids") or [] if i in members]
    loc = venue_location(bible_data, clip["shot_kind"]) or {}
    meta = (bible_data or {}).get("band") or {}
    instruments = meta.get("instruments") or []
    light = meta.get("performance_lighting_en") or loc.get("lighting_en") or "stage light"
    place = ("on the concert stage" if clip["shot_kind"] == "performance_concert" else "in the recording studio")
    fr = clip["framing"]
    vmode = clip.get("vocal_mode") or ("singing" if fr in ("vocalist_mic", "vocalist_profile") else "no_vocals")
    seg_type = str((clip.get("music") or {}).get("segment_type") or "").lower()
    has_singer_in_frame = any(m.get("sings") for m in who)
    names = "; ".join(member_text(m, instruments, vocal_mode=vmode) for m in who)
    look = (bible_data or {}).get("lens_and_texture_en") or ""
    gear = _instrument_of(who[0], instruments) if who else "instrument"
    img = {
        "full_band": f"Wide shot of the whole band {place}: {names}.",
        "single_musician": f"Medium shot of {names} {place}.",
        "instrument_closeup": f"Close-up of the {gear} played by {names} {place}, the instrument and hands in sharp focus.",
        "hands": f"Insert shot of the hands of {names} on the {gear} {place}.",
        "backlit_silhouette": f"Backlit silhouettes of the band {place}, strong light behind them: {names}.",
        "drums": f"Medium shot of {names} behind the drum kit {place}, cymbals catching the light.",
        "vocalist_mic": f"Medium close-up of {names} at the microphone {place}.",
        "vocalist_profile": f"Side profile medium close-up of {names} at the microphone {place}, face partly in shadow.",
        "vocalist_silent": f"Medium shot of {names} {place}, standing still with lips closed, waiting.",
        "stage_pov": f"Wide view from the back of the stage over the shoulders of the band towards the lights: {names}.",
        "crowd_pov": f"Wide view from the audience toward the stage, silhouettes of raised hands in the foreground: {names}.",
        "control_room": f"View through the control room window into the live room of the recording studio, mixing console "
                        f"faders in the foreground: {names}.",
        "gear_detail": f"Insert shot of music gear {place}: amplifier knobs, cables and pedals in shallow focus.",
    }[fr]
    no_voc_cue = NO_VOCALS_CUE_INTRO if seg_type == "intro" else NO_VOCALS_CUE_SECTION
    if clip.get("lipsync_required"):
        g = clip.get("vocalist_gender") or (who[0].get("gender") if who else None)
        g_adj = "female " if g == "female" else ("male " if g == "male" else "")
        singer_txt = names or f"the {g_adj}lead vocalist"
        if g_adj and g_adj.strip() not in singer_txt.lower() and ("woman" not in singer_txt.lower() and "man" not in singer_txt.lower()):
            singer_txt = f"the {g_adj}singer ({singer_txt})"
        img = (f"Medium close-up portrait of {singer_txt} at the microphone {place}, "
               f"{LIPSYNC_PROMPT_RULES_EN}.")
    if vmode in ("no_vocals", "unknown") and (has_singer_in_frame or fr in ("full_band", "vocalist_silent", "stage_pov", "crowd_pov", "control_room")):
        img += f" {no_voc_cue}"
    angle = clip.get("camera_angle")
    if angle and fr not in FIXED_ANGLE:
        img += f" Camera position: {angle}."
    img += f" {light}. {(loc.get('reference_prompt_en') or '')[:160]} {look}".rstrip()
    vocal_motion = {
        "singing": ("The vocalist sings into the microphone with expressive gestures while the camera slowly dollies in.",
                    "The vocalist sings in side profile with eyes half closed, head moving gently with the melody; the camera stays static."),
        "spoken": ("The vocalist speaks calmly into the microphone with subtle gestures while the camera slowly dollies in.",
                   "The vocalist speaks in side profile near the microphone, face partly in shadow; the camera stays static."),
        "whispered": ("The vocalist leans close to the microphone, whispering softly with minimal movement; the camera slowly dollies in.",
                      "The vocalist leans in side profile near the microphone, whispering softly in dim light; the camera stays static."),
    }.get(vmode, (
        "The vocalist stands silently at the microphone with lips closed, waiting for the vocal entry; no singing, no lip movement; static camera.",
        "The vocalist stands silently in side profile at the microphone with lips closed; no singing, no lip movement; static camera.",
    ))
    motion = {
        "full_band": (
            f"The band plays energetically, heads nodding to the beat, while the camera slowly dollies in toward the stage. {no_voc_cue}"
            if vmode in ("no_vocals", "unknown")
            else "The band plays energetically, heads nodding to the beat, while the camera slowly dollies in toward the stage."
        ),
        "single_musician": "The musician plays with focused intensity and sways to the rhythm as the camera orbits slowly around them.",
        "instrument_closeup": "Fingers move quickly over the instrument in rhythm, light flickers softly over it; the camera stays static.",
        "hands": "The hands play the rhythm with steady motion, small vibrations visible; the camera stays static.",
        "backlit_silhouette": "The silhouettes move to the music while the backlight pulses and haze drifts slowly; static camera.",
        "drums": "The drummer hits the snare and cymbals in a driving rhythm, sticks blurring with speed, handheld camera shakes slightly.",
        "vocalist_mic": vocal_motion[0],
        "vocalist_profile": vocal_motion[1],
        "vocalist_silent": f"The vocalist stands composed at the microphone, nodding subtly to the rhythm with lips closed; static camera. {no_voc_cue}",
        "stage_pov": "The band plays toward the lights while the camera pulls back slowly across the stage.",
        "crowd_pov": "The band plays hard toward the audience, raised hands sway in the foreground and the lights pulse; "
                     "the camera stays static.",
        "control_room": "The musicians play in the live room behind the glass, the meters on the console flicker with the "
                        "music; the camera stays static.",
        "gear_detail": "Indicator lights flicker and cables vibrate gently with the bass; the camera stays static.",
    }[fr]
    cam = FRAMING_CAM.get(fr, "static")
    if clip.get("lipsync_required"):
        motion = ("The lead vocalist sings expressively with natural subtle head and torso movement, frontal or slight "
                  "three-quarter face remaining clearly visible and well-lit, microphone staying below the lips without "
                  "obscuring the mouth; moderate steady camera.")
        cam = "static"
    elif clip.get("camera_move") == "orbit":  # 1.0.5: a clip used in many shots — every part shows another side
        motion = {"full_band": f"The band plays energetically, heads nodding to the beat, while the camera arcs slowly around "
                               f"the {'stage' if clip['shot_kind'] == 'performance_concert' else 'recording studio'}, revealing each musician from a new side."
                               + (f" {no_voc_cue}" if vmode in ("no_vocals", "unknown") else ""),
                  "drums": "The drummer drives the rhythm on the snare and cymbals while the camera arcs slowly around the "
                           "drum kit.",
                  "backlit_silhouette": "The silhouettes move to the music in the pulsing backlight while the camera arcs "
                                        "slowly around the band through the haze."}.get(
            fr, "The musician plays with focused intensity, swaying to the rhythm, while the camera arcs slowly around them.")
        cam = "orbit"
    pres = [{"character_id": m["id"], "presence": "silhouette" if fr == "backlit_silhouette" else "physical",
             "face_visible": fr not in ("backlit_silhouette", "hands", "instrument_closeup", "stage_pov", "crowd_pov",
                                        "control_room")} for m in who]
    vmode_pl = {"no_vocals": "bez śpiewu", "singing": "śpiew", "spoken": "mowa", "whispered": "szept", "unknown": "niepewny"}.get(vmode, vmode)
    neg = "extra fingers, deformed hands, deformed instrument, extra limbs, text, watermark, flicker, blurry face"
    if vmode in ("no_vocals", "unknown") and has_singer_in_frame:
        neg += ", singing, open mouth, speaking, lip movement"
    return {"clip_id": clip["id"], "description_pl": f"{KIND_PL[clip['shot_kind']]}: {FRAMING_PL.get(fr, fr)} ({vmode_pl})"
                                                     + (" (kamera okrąża)" if cam == "orbit" else ""),
            "image_prompt_en": re.sub(r"\s+", " ", img).strip(), "video_prompt_en": re.sub(r"\s+", " ", motion).strip(),
            "negative_prompt_en": neg,
            "character_ids": [m["id"] for m in who], "location_id": loc.get("id"), "prop_ids": [],
            "shot_type": FRAMING_SHOT.get(fr, "medium"),
            "camera_position_en": FIXED_ANGLE.get(fr) or angle or "eye level at the stage edge",
            "camera_movement": cam,
            "character_motion_en": "playing music in rhythm without singing" if (who and vmode == "no_vocals") else ("playing music in rhythm" if who else ""),
            "lighting_en": light, "color_en": "consistent with the video palette",
            "action_start_en": "The music is already playing.", "action_end_en": "The music continues.",
            "continuity_en": [f"same musicians as in every performance shot ({', '.join(m['id'] for m in who)})"] if who else [],
            "character_presence": pres, "material": "generated", "shot_kind": clip["shot_kind"],
            "performance_venue": clip.get("performance_venue") or ("concert" if clip["shot_kind"] == "performance_concert" else "studio"),
            "framing": fr, "vocal_mode": vmode,
            "vocalist_mouth_visible": bool(clip.get("vocalist_mouth_visible", False)),
            "lipsync_required": bool(clip.get("lipsync_required", False)),
            "lipsync_engine": clip.get("lipsync_engine"),
            "vocalist_id": clip.get("vocalist_id"),
            "audio_binding": clip.get("audio_binding"),
            "required_frame_range": clip.get("required_frame_range"),
            "song_id": clip.get("song_id"),
            "production_status": clip.get("production_status"),
            "sync_confidence": float(clip.get("sync_confidence") or 0.0),
            "source": "template"}


# ------------------------------------------------------------------ stable clip ids (reuse of generated material)
def signature(clip):
    if (clip.get("shot_kind") or "narrative") == "narrative":
        return ("narrative", clip.get("scene_id"), clip.get("_ordinal", 0))
    sync = clip.get("audio_sync") or (clip.get("audio_binding") if clip.get("lipsync_required") else None)
    return (clip["shot_kind"], clip.get("framing"), bool(clip.get("lipsync_required")),
            tuple(clip.get("member_ids") or []),
            round(float(sync["start_s"]), 2) if sync else None, clip.get("_ordinal", 0))


def stable_ids(clips, shots, prev_clips):
    """Give every new clip the id of an earlier clip with the same signature (same scene and position in it for the story;
    same venue, framing and musicians for the band); new clips get ids above every earlier one. Returns {new: old}."""
    new_sig = signatures(clips)
    old = {}
    for cid, sg in signatures(prev_clips or []).items():
        old.setdefault(sg, cid)
    used = set()
    mapping = {}
    for c in clips:
        oid = old.get(new_sig[c["id"]])
        if oid and oid not in used:
            mapping[c["id"]] = oid
            used.add(oid)

    def num(x):
        m = re.search(r"(\d+)$", x or "")
        return int(m.group(1)) if m else 0
    nxt = max([num(c["id"]) for c in prev_clips or []] + [0]) + 1
    taken = set(mapping.values())
    for c in clips:
        if c["id"] in mapping:
            continue
        while f"CLIP_{nxt:03d}" in taken:
            nxt += 1
        mapping[c["id"]] = f"CLIP_{nxt:03d}"
        taken.add(mapping[c["id"]])
        nxt += 1
    for c in clips:
        c["id"] = mapping[c["id"]]
    for s in shots:
        if s.get("clip_id") in mapping:
            s["clip_id"] = mapping[s["clip_id"]]
    clips.sort(key=lambda c: num(c["id"]))
    return mapping


def signatures(clips) -> dict:
    """{clip id: signature text} with ordinals inside a signature group (stable across montages)."""
    out, cnt = {}, {}
    for c in clips or []:
        base = signature({**c, "_ordinal": 0})
        o = cnt.get(base, 0)
        cnt[base] = o + 1
        out[c["id"]] = repr(signature({**c, "_ordinal": o}))
    return out


# ------------------------------------------------------------------ LLM band description → bible items
def _english(t):
    t = t or ""
    return bool(t.strip()) and sum(1 for ch in t if ch.isascii()) / max(1, len(t)) >= 0.97


def merge_llm(members, venues, got):
    """LLM descriptions over the deterministic line-up: id, role, instrument and singing stay deterministic; an invalid
    item (non-English prompt, < 3 invariant traits) keeps its fallback. Returns (members, venues, meta, validation)."""
    val = {"errors": [], "fallback_items": []}
    by_role = {}
    for x in (got or {}).get("members") or []:
        by_role.setdefault(x.get("role") or x.get("id"), x)
    out = []
    for i, m in enumerate(members):
        x = by_role.get(m["band_role"]) or by_role.get(m["id"]) or (((got or {}).get("members") or [None] * (i + 1))[i]
                                                                       if i < len((got or {}).get("members") or []) else None)
        ok = bool(x) and _english(x.get("reference_prompt_en")) and len([t for t in x.get("invariant_traits_en") or [] if t]) >= 3
        if not ok:
            val["fallback_items"].append(m["id"])
            out.append(m)
            continue
        item = dict(m)
        for k in ("name_pl", "age_range", "face_en", "build_en", "hair_en", "wardrobe_en", "distinctive_features_en",
                  "personality_pl", "reference_prompt_en"):
            if x.get(k):
                item[k] = x[k]
        item["invariant_traits_en"] = [t for t in x["invariant_traits_en"] if t][:6]
        out.append(item)
    vout = []
    for v in venues:
        key = "concert_stage" if v["performance_venue"] == "concert" else "studio"
        x = (got or {}).get(key) or {}
        if _english(x.get("reference_prompt_en")):
            item = dict(v)
            for k in ("name_pl", "architecture_en", "era_en", "time_of_day_en", "weather_en", "lighting_en", "reference_prompt_en"):
                if x.get(k):
                    item[k] = x[k]
            if x.get("key_elements_en"):
                item["key_elements_en"] = list(x["key_elements_en"])[:8]
            vout.append(item)
        else:
            val["fallback_items"].append(v["id"])
            vout.append(v)
    meta = {k: (got or {}).get(k) for k in ("performance_lighting_en", "performance_style_en", "band_link_pl")
            if _english((got or {}).get(k)) or k.endswith("_pl")}
    return out, vout, meta, val
