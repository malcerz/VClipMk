"""1.0.5: band part of the Visual Bible — independent sections, validation, repetition of material.

The Visual Bible keeps one list of characters and one of locations (every consumer — storyboard, references, QC —
reads them), but the band part is defined independently of the story:

* story characters  — ``characters`` without ``performer``;
* musicians         — ``characters`` with ``performer`` (CHAR_81..), never a story character (the narrator of the song
                      is NOT the vocalist unless the user says so), always visible, each with an instrument;
* story locations   — ``locations`` without ``performance_venue``;
* concert stage     — a real performance space (stage, amplifiers, lights), never a story location;
* recording studio  — a real studio / rehearsal room (microphones, acoustic panels, console);
* instruments       — ``band.instruments``: one definition per instrument, bound to its musician.

The same musicians play on the concert stage and in the studio. ``check_*`` return errors per item id so only the
faulty definition (and the prompts that depend on it) is regenerated — never the analysis (P1/P2) or the story.
"""
from __future__ import annotations

import math
import re

# ------------------------------------------------------------------ instruments of the roles
ROLE_KEYS = {  # what the musician's own definition must show (regex on its prompt / instrument)
    "guitarist": r"guitar",
    "bassist": r"\bbass\b|bass guitar|double bass|upright bass",
    "drummer": r"drum|cymbal|snare",
    "keyboardist": r"keyboard|piano|organ|rhodes|wurlitzer|keys\b",
    "synth_player": r"synth|keyboard|sequencer",
    "producer": r"synth|sampler|pads?\b|controller|turntable|laptop|mixer|keyboard",
    "violinist": r"violin|fiddle",
    "cellist": r"cello",
    "saxophonist": r"sax",
    "trumpeter": r"trumpet|horn|brass",
    "vocalist": r"microphone|\bmic\b|sing|vocal",
}
INSTRUMENTS = {  # role → (name_pl, description_en, invariant traits)
    "guitarist": ("Gitara elektryczna", "six-string electric guitar with a dark sunburst body, black pickguard and a worn "
                  "leather strap", ["six-string electric guitar", "dark sunburst body", "black pickguard"]),
    "bassist": ("Gitara basowa", "four-string electric bass guitar with a natural wood body, long neck and a black strap",
                ["four-string bass guitar", "natural wood body", "long bass neck"]),
    "drummer": ("Perkusja", "five-piece drum kit with a black bass drum, snare, three toms, hi-hat and two brass crash cymbals",
                ["black bass drum", "brass cymbals", "five-piece drum kit"]),
    "keyboardist": ("Klawisze", "black stage piano keyboard on a steel X-stand", ["black stage keyboard", "steel X-stand",
                                                                                    "white and black keys"]),
    "synth_player": ("Syntezator", "analog synthesizer with rows of knobs and a small keyboard", ["analog synthesizer",
                                                                                                  "rows of knobs", "small keyboard"]),
    "producer": ("Syntezatory i pady", "table with synthesizers, a sampler and a grid of glowing drum pads",
                 ["synthesizers on a table", "glowing drum pads", "sampler"]),
    "violinist": ("Skrzypce", "dark varnished violin with a bow", ["dark varnished violin", "violin bow", "chin rest"]),
    "cellist": ("Wiolonczela", "honey-brown cello on an endpin with a bow", ["honey-brown cello", "cello bow", "endpin"]),
    "saxophonist": ("Saksofon", "brass alto saxophone", ["brass alto saxophone", "curved neck", "pearl keys"]),
    "trumpeter": ("Trąbka", "polished brass trumpet", ["polished brass trumpet", "three valves", "flared bell"]),
    "vocalist": ("Mikrofon", "black dynamic microphone on a chrome stand", ["black dynamic microphone", "chrome microphone stand",
                                                                            "coiled cable"]),
}
INSTR_ID0 = 81
SAME_LOOK = 0.40  # word overlap from which a musician / venue repeats a story character / location

INVISIBLE = re.compile(r"\b(not visible|invisible|never (?:appears?|seen|shown|visible)|voice only|only (?:a |the )?voice|"
                       r"off[- ]?screen|unseen|empty frame|no (?:person|people|human|figure|musician)s?|disembodied|"
                       r"absent from (?:the )?(?:frame|image)|hidden from view)\b"
                       r"|niewidoczn|tylko głos|nie pojawia się|poza kadrem", re.I)
PERSON = re.compile(r"\b(man|woman|men|women|person|musician|guitarist|bassist|drummer|singer|vocalist|player|producer|"
                    r"violinist|cellist|saxophonist|trumpeter|keyboardist|portrait|he|she|boy|girl)\b", re.I)
PEOPLE_IN_VENUE = re.compile(r"\b(elderly|old man|old woman|a man|a woman|the man|the woman|person|people sitting|sitting alone|"
                             r"his|her|hands?|fingers?|plucking|holding|face|narrator)\b", re.I)
# 1.0.5: performers anywhere in a venue description (reference prompt, key elements, lighting) put people into the
# reference image of the place ("Four musicians are visible…", "mist around the legs of the musicians")
PERFORMERS_IN_VENUE = re.compile(r"\b(musicians?|band members?|performers?|guitarists?|bassists?|drummers?|singers?|vocalists?|"
                                 r"players?|audience members?|skin)\b", re.I)
ABSTRACT = re.compile(r"\b(abstract|dreamlike void|symbolic space|metaphorical)\b", re.I)
CONCERT_WORDS = {
    "stage": r"\bstage\b", "concert": r"concert", "amplifier": r"amplifier|\bamps?\b|speaker stack|\bpa\b|speakers?\b",
    "riser": r"riser", "truss": r"truss|lighting rig|light rig", "spotlight": r"spotlight|stage light|follow ?spot|moving head|strobe",
    "audience": r"audience|crowd|pit\b", "venue": r"\bclub\b|venue|arena|festival|hall\b|theat(?:er|re)",
    "mic_stand": r"microphone stand|mic stand", "monitor": r"monitor wedge|stage monitor|wedges?\b", "haze": r"haze|fog machine",
}
STUDIO_WORDS = {
    "studio": r"studio", "recording": r"recording", "console": r"console|mixing desk|mixer|faders?",
    "panels": r"acoustic (?:panels?|foam|treatment)|diffuser|absorber|bass trap", "mic": r"microphone|\bmics?\b|pop filter",
    "headphones": r"headphones?", "monitors": r"studio monitors?|monitor speakers?", "booth": r"booth|control room|live room",
    "rehearsal": r"rehearsal", "cables": r"cables?|patch bay", "amplifier": r"amplifier|\bamps?\b",
}
GENERIC = {  # words of every prompt (format, camera, style) — never evidence of the same person / place
    "vertical", "composition", "subject", "centred", "centered", "full", "figure", "fits", "tall", "frame", "framed",
    "portrait", "wearing", "cinematic", "light", "lighting", "soft", "shot", "wide", "close", "medium", "style", "photo",
    "realistic", "detailed", "high", "quality", "with", "from", "that", "this", "their", "into", "over", "under", "behind",
    "film", "grain", "texture", "lens", "color", "colour", "palette", "tones", "mood", "atmosphere", "atmospheric", "scene",
    "image", "view", "background", "foreground", "sharp", "focus", "depth", "field", "contemporary", "night", "dark",
}


def _words(*texts):
    t = " ".join(str(x or "") for x in texts).lower()
    return {w for w in re.findall(r"[a-z]{4,}", t) if w not in GENERIC}


def overlap(a: set, b: set) -> float:
    """Share of the smaller set present in the other one (robust to long / short descriptions)."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _char_text(c):
    return " ".join(str(c.get(k) or "") for k in ("reference_prompt_en", "face_en", "hair_en", "build_en", "wardrobe_en",
                                                  "distinctive_features_en")) + " " + " ".join(c.get("invariant_traits_en") or [])


def _loc_text(l):
    return " ".join(str(l.get(k) or "") for k in ("reference_prompt_en", "architecture_en", "lighting_en", "weather_en")) \
        + " " + " ".join(l.get("key_elements_en") or [])


# ------------------------------------------------------------------ sections
def sections(bible_data: dict) -> dict:
    """The six independent definitions of the Visual Bible."""
    b = bible_data or {}
    ch, lo = b.get("characters") or [], b.get("locations") or []
    venue = lambda k: next((l for l in lo if l.get("performance_venue") == k), None)  # noqa: E731
    return {"story_characters": [c for c in ch if not c.get("performer")],
            "musicians": [c for c in ch if c.get("performer")],
            "story_locations": [l for l in lo if not l.get("performance_venue")],
            "concert_stage": venue("concert"), "studio": venue("studio"),
            "instruments": list((b.get("band") or {}).get("instruments") or [])}


SECTIONS_PL = {"story_characters": "Postacie fabularne", "musicians": "Muzycy", "story_locations": "Lokalizacje fabularne",
               "concert_stage": "Scena koncertowa", "studio": "Studio nagraniowe", "instruments": "Instrumenty"}


def instrument_items(members: list[dict]) -> list[dict]:
    """One definition per instrument (the vocalist's microphone included), bound to its musician."""
    out = []
    for i, m in enumerate(members):
        role = m.get("band_role") or m.get("role")
        name_pl, desc, traits = INSTRUMENTS.get(role, (m.get("instrument_en") or "instrument", m.get("instrument_en") or "instrument",
                                                       [m.get("instrument_en") or "instrument"]))
        if role == "vocalist" and m.get("instrument_en"):  # a singer-songwriter plays an instrument too
            desc = f"{m['instrument_en']} and {desc}"
            traits = [m["instrument_en"]] + traits[:2]
        out.append({"id": f"INSTR_{INSTR_ID0 + i:02d}", "member_id": m["id"], "role": role, "name_pl": name_pl,
                    "description_en": desc, "invariant_traits_en": list(traits)})
    return out


# ------------------------------------------------------------------ checks of the definitions
def check_member(m: dict, story_chars=(), instruments=()) -> list[str]:
    """Errors of one musician's definition (Polish, without the id prefix)."""
    err = []
    role = m.get("band_role") or m.get("role")
    txt = _char_text(m)
    ref = m.get("reference_prompt_en") or ""
    if not m.get("performer"):
        err.append("muzyk nie jest oznaczony jako wykonawca (performer)")
    if not role:
        err.append("brak roli w zespole")
    if INVISIBLE.search(ref + " " + str(m.get("story_role_pl") or "") + " " + str(m.get("distinctive_features_en") or "")):
        err.append("muzyk jest widoczny na scenie i w studiu, a opis mówi, że jest niewidoczny / tylko głos")
    if not PERSON.search(ref):
        err.append("prompt referencyjny nie opisuje osoby (portret muzyka)")
    key = ROLE_KEYS.get(role)
    if key and role != "vocalist":
        if not re.search(key, str(m.get("instrument_en") or ""), re.I):
            err.append(f"instrument {m.get('instrument_en')!r} nie pasuje do roli {role}")
        if not re.search(key, ref, re.I):
            err.append(f"prompt referencyjny nie pokazuje instrumentu muzyka ({m.get('instrument_en')})")
    if role == "vocalist" and not re.search(ROLE_KEYS["vocalist"] + r"|singer|vocalist", ref, re.I):
        err.append("prompt referencyjny wokalisty nie pokazuje śpiewu / mikrofonu")
    if len([t for t in m.get("invariant_traits_en") or [] if t]) < 3:
        err.append("co najmniej 3 niezmienne cechy wyglądu")
    if not m.get("vocalist_is_story_character"):
        mw = _words(txt)
        for c in story_chars:
            if overlap(mw, _words(_char_text(c))) >= SAME_LOOK:
                err.append(f"wygląd muzyka powtarza postać fabularną {c.get('id')} — muzyk nie jest postacią z historii")
                break
    if instruments and role and not any(i.get("member_id") == m.get("id") for i in instruments):
        err.append("brak definicji instrumentu muzyka")
    return err


def check_venue(v: dict, purpose: str, story_locs=()) -> list[str]:
    """Errors of the concert stage / studio definition."""
    err = []
    txt = _loc_text(v).lower()
    ref = v.get("reference_prompt_en") or ""
    words = CONCERT_WORDS if purpose == "concert" else STUDIO_WORDS
    hits = sorted(k for k, rx in words.items() if re.search(rx, txt, re.I))
    if len(hits) < 2:
        err.append(("scena koncertowa musi być rzeczywistą przestrzenią występu (scena, nagłośnienie, oświetlenie sceniczne)"
                    if purpose == "concert" else
                    "studio musi być rzeczywistym studiem nagraniowym / salą prób (mikrofony, panele akustyczne, konsola)")
                   + f" — rozpoznano tylko: {', '.join(hits) or 'nic'}")
    if PEOPLE_IN_VENUE.search(ref):
        err.append(f"lokalizacja występu opisuje osobę / akcję ({PEOPLE_IN_VENUE.search(ref).group(0)}) — ma to być puste miejsce")
    elif PERFORMERS_IN_VENUE.search(txt):
        err.append(f"opis miejsca występu zawiera wykonawców ({PERFORMERS_IN_VENUE.search(txt).group(0)}) — referencja miejsca "
                   "ma być pusta, muzycy pochodzą z własnych referencji")
    if ABSTRACT.search(ref):
        err.append("lokalizacja występu jest abstrakcyjna — ma to być realne miejsce")
    vw = _words(txt)
    for l in story_locs:
        if overlap(vw, _words(_loc_text(l))) >= SAME_LOOK:
            err.append(f"lokalizacja występu powtarza lokalizację fabularną {l.get('id')}")
            break
    other = "recording studio" if purpose == "concert" else "concert stage"
    if other in txt:
        err.append(f"opis miesza przeznaczenie miejsca ({other})")
    return err


def check_definitions(bible_data: dict) -> dict:
    """{item_id: [errors]} of the band part (musicians, concert stage, studio, instruments). Empty = valid."""
    s = sections(bible_data)
    if not s["musicians"] and not s["concert_stage"] and not s["studio"]:
        return {}
    out = {}
    narrator_ok = bool(((bible_data or {}).get("band") or {}).get("vocalist_is_story_character"))
    roles = [m.get("band_role") for m in s["musicians"]]
    for m in s["musicians"]:
        e = check_member({**m, "vocalist_is_story_character": narrator_ok and m.get("sings")}, s["story_characters"],
                         s["instruments"])
        if e:
            out[m["id"]] = e
    if len(set(roles)) != len(roles):
        out.setdefault("band", []).append(f"zdublowane role w składzie: {roles}")
    if s["musicians"] and not s["instruments"]:
        out.setdefault("band", []).append("brak definicji instrumentów zespołu")
    missing = missing_roles(bible_data)
    if missing:
        out.setdefault("band", []).append("skład nie pasuje do muzyki — brakuje: " + ", ".join(missing))
    for key, purpose in (("concert_stage", "concert"), ("studio", "studio")):
        v = s[key]
        if v is None:
            continue
        e = check_venue(v, purpose, s["story_locations"])
        if e:
            out[v["id"]] = e
    for ins in s["instruments"]:
        key = ROLE_KEYS.get(ins.get("role"))
        if key and not re.search(key, ins.get("description_en") or "", re.I):
            out.setdefault(ins["id"], []).append(f"opis instrumentu nie pasuje do roli {ins.get('role')}")
    return out


def missing_roles(bible_data: dict) -> list[str]:
    """Roles the music needs (line-up rule of this version) that the defined band does not have."""
    from src.director import performance as PERF
    meta = (bible_data or {}).get("band") or {}
    prof = meta.get("music_profile")
    if not prof:
        return []
    want = [m["role"] for m in PERF.lineup(PERF.complete_profile(prof))]
    have = {m.get("band_role") for m in sections(bible_data)["musicians"]}
    return [r for r in want if r not in have]


def flat(problems: dict) -> list[str]:
    return [f"{k}: {e}" for k, es in problems.items() for e in es]


# ------------------------------------------------------------------ checks of the prompts
NO_PEOPLE = re.compile(r"\b(empty (?:stage|studio|room|frame)|no (?:people|person|musicians?|one)|nobody|unoccupied)\b", re.I)
# 1.0.6: venue & story-weather & vocal-mode contradiction checks
STUDIO_IN_CONCERT_RE = re.compile(
    r"\b(recording studio|live room|control room|mixing console|acoustic panels?|acoustic foam|rehearsal room|pop filter)\b"
    r"|studio nagraniow|sala prób|reżyserk|konsola miksersk",
    re.I,
)
CONCERT_IN_STUDIO_RE = re.compile(
    r"\b(concert stage|audience|crowd|lighting truss|festival stage|arena stage|stage wings|mosh pit)\b"
    r"|scena koncertow|publiczność|widownia",
    re.I,
)
STORY_WEATHER_IN_INDOOR_RE = re.compile(
    r"\b(rain(?:ing|drops|fall|storm)?|downpour|drizzle|puddles?|thunderstorm|snow(?:ing|fall)?|"
    r"lakeside|lake\s+shore|ocean|seashore|beach|forest|woods|meadow)\b"
    r"|deszcz|ulew|jezior|śnieg|las\b",
    re.I,
)
ACTIVE_SINGING_RE = re.compile(
    r"(?<!no\s)(?<!not\s)(?<!without\s)\b(singing\s+at\s+(?:the\s+)?mic|sings?\s+(?:into|at)\s+(?:the\s+)?mic|"
    r"sings?\s+with|lead\s+vocalist\s+singing|singer\s+singing|mouth\s+open\s+singing|belting\s+out|screaming\s+into\s+(?:the\s+)?mic)\b"
    r"|(?<!bez\s)(?<!nie\s)\bśpiewa\b",
    re.I,
)


def check_prompt(p: dict, bible_data: dict, kind: str) -> list[str]:
    """Errors of one clip prompt against the separated bible: right references, venue consistency, vocal mode,
    and no story-weather or visibility contradictions."""
    s = sections(bible_data)
    mus = {m["id"]: m for m in s["musicians"]}
    story = {c["id"] for c in s["story_characters"]}
    venue_ids = {k: (s[k] or {}).get("id") for k in ("concert_stage", "studio")}
    cid = p.get("clip_id")
    ids = list(p.get("character_ids") or [])
    err = []
    if kind == "narrative":
        bad = [x for x in ids if x in mus]
        if bad:
            err.append(f"{cid}: ujęcie fabularne z muzykami {bad} — muzycy nie są postaciami historii")
        if p.get("location_id") in {v for v in venue_ids.values() if v}:
            err.append(f"{cid}: ujęcie fabularne w lokalizacji występu {p.get('location_id')}")
        return err
    want = venue_ids["concert_stage" if kind == "performance_concert" else "studio"]
    if want and p.get("location_id") != want:
        err.append(f"{cid}: ujęcie zespołu ({kind}) w lokalizacji {p.get('location_id')} zamiast {want}")
    bad = [x for x in ids if x not in mus]
    if bad:
        err.append(f"{cid}: ujęcie zespołu z postaciami spoza zespołu {bad}" + (" (postać fabularna)" if set(bad) & story else ""))
    img = p.get("image_prompt_en") or ""
    vid = p.get("video_prompt_en") or ""
    desc = p.get("description_pl") or ""
    all_txt = f"{img} {vid} {desc}"
    if ids and NO_PEOPLE.search(img):
        err.append(f"{cid}.image_prompt_en: sprzeczność — muzycy w kadrze i „{NO_PEOPLE.search(img).group(0)}”")
    if INVISIBLE.search(img + " " + vid):
        err.append(f"{cid}: sprzeczność — muzyk w kadrze opisany jako niewidoczny")
    # 1.0.6: venue consistency across clip kind, location_id, image_prompt, video_prompt, description_pl
    if kind == "performance_concert":
        m = STUDIO_IN_CONCERT_RE.search(all_txt)
        if m:
            err.append(f"{cid}: niezgodność miejsca — ujęcie koncertowe ({want}) opisuje studio („{m.group(0)}”)")
    elif kind == "performance_studio":
        m = CONCERT_IN_STUDIO_RE.search(all_txt)
        if m:
            err.append(f"{cid}: niezgodność miejsca — ujęcie studyjne ({want}) opisuje scenę koncertową („{m.group(0)}”)")
    # 1.0.6: no story weather / outdoor story elements leaking into indoor studio or indoor concert stage
    venue_obj = s["concert_stage"] if kind == "performance_concert" else s["studio"]
    weather_v = str((venue_obj or {}).get("weather_en") or "indoor").lower()
    if "outdoor" not in weather_v and "open air" not in weather_v:
        wm = STORY_WEATHER_IN_INDOOR_RE.search(img + " " + vid)
        if wm:
            err.append(f"{cid}: element fabularny/pogodowy („{wm.group(0)}”) przeniesiony do wnętrza występu zespołu")
    # 1.0.6: vocal_mode consistency — no singing in no_vocals/unknown prompts
    vmode = p.get("vocal_mode")
    if vmode in ("no_vocals", "unknown"):
        sm = ACTIVE_SINGING_RE.search(img + " " + vid)
        if sm:
            err.append(f"{cid}: sprzeczność wokalna — vocal_mode={vmode}, a prompt opisuje śpiew („{sm.group(0)}”)")
    fr = p.get("framing")
    roles = {mus[x].get("band_role") for x in ids if x in mus}
    if fr == "drums" and "drummer" not in roles:
        err.append(f"{cid}: plan „perkusja” bez perkusisty")
    if fr in ("vocalist_mic", "vocalist_profile", "vocalist_silent") and not any(mus[x].get("sings") for x in ids if x in mus):
        err.append(f"{cid}: plan wokalisty bez wokalisty")
    if fr not in ("backlit_silhouette", "gear_detail", "stage_pov", "crowd_pov"):
        low = img.lower()
        for x in ids:
            m = mus.get(x) or {}
            key = ROLE_KEYS.get(m.get("band_role"))
            if key and m.get("band_role") != "vocalist" and not re.search(key, low, re.I):
                err.append(f"{cid}.image_prompt_en: {x} ({m.get('band_role')}) bez swojego instrumentu")
    return err


# ------------------------------------------------------------------ repetition of material (clip budget)
REPEAT_OK = 3    # uses of one clip that still look varied (different parts of a moving shot)
REPEAT_WARN = 5  # from this many uses one clip is visibly repeated
KIND_PL = {"narrative": "Fabuła", "performance_concert": "Koncert", "performance_studio": "Studio"}


def repetition(shots: list[dict], clips: list[dict], max_clips=None) -> dict:
    """Predicted repetition of the generated material: per kind and in total — unique clips, montage shots, average and
    maximum uses of one clip and the budget that keeps every clip at ≤ REPEAT_OK uses. Never changes the budget."""
    kinds = {(c.get("id") or c.get("clip_id")): c.get("shot_kind") or "narrative" for c in clips or []}
    uses = {}
    for s in shots or []:
        c = s.get("clip_id")
        if c:
            uses[c] = uses.get(c, 0) + 1
            kinds.setdefault(c, s.get("shot_kind") or "narrative")
    rows = {}
    for k in ("narrative", "performance_concert", "performance_studio", "all"):
        ids = [c for c in kinds if k == "all" or kinds[c] == k]
        n_sh = sum(uses.get(c, 0) for c in ids)
        mx = max(((uses.get(c, 0), c) for c in ids), default=(0, None))
        rec = max(len(ids), math.ceil(n_sh / REPEAT_OK)) if n_sh else len(ids)
        rows[k] = {"unique_clips": len(ids), "montage_shots": n_sh, "avg_uses": round(n_sh / len(ids), 2) if ids else 0.0,
                   "max_uses": mx[0], "max_clip": mx[1], "recommended_clips": min(rec, n_sh) if n_sh else len(ids)}
    rows["all"]["recommended_clips"] = sum(rows[k]["recommended_clips"] for k in ("narrative", "performance_concert",
                                                                                    "performance_studio"))
    warnings = []
    for c, n in sorted(uses.items(), key=lambda x: -x[1]):
        if n >= REPEAT_WARN:
            warnings.append(f"Klip {c} ({KIND_PL.get(kinds.get(c), kinds.get(c))}) zostanie użyty {n}× — mała różnorodność "
                            "materiału (te same kadry wracają w montażu).")
    rec = rows["all"]["recommended_clips"]
    note = None
    if warnings and max_clips is not None and rec > int(max_clips):
        note = (f"Rekomendowany budżet: {rec} klipów AI (obecnie {max_clips}), aby żaden klip nie był użyty więcej niż "
                f"{REPEAT_OK}×. Budżet nie jest zwiększany automatycznie — zmień „Maks. klipów AI” albo zmniejsz udział zespołu.")
    return {"by_kind": rows, "max_clips": max_clips, "recommended_budget": rec, "low_variety": bool(warnings),
            "warnings_pl": warnings, "recommendation_pl": note, "repeat_ok": REPEAT_OK, "repeat_warn": REPEAT_WARN}
