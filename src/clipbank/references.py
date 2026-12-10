"""1.0.9: band reference images kept globally in ClipBank (shared by 16:9 and 9:16).

A band may hold reference pictures of its musicians and places. They define *who* plays in newly generated
performance shots, so missing footage is generated with the same people instead of new random musicians.
No reference is mandatory: a production asks only for the ones its missing shots need.
"""
from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path

from src import paths

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

# slot -> (Polish label, kind, band role, gender, instrument)
SLOTS: dict[str, tuple] = {
    "vocalist_male": ("Wokalista", "member", "vocalist", "male", None),
    "vocalist_female": ("Wokalistka", "member", "vocalist", "female", None),
    "guitarist": ("Gitarzysta", "member", "guitarist", None, "electric guitar"),
    "bassist": ("Basista", "member", "bassist", None, "bass guitar"),
    "drummer": ("Perkusista", "member", "drummer", None, "drum kit"),
    "other_musician": ("Inni muzycy", "member", None, None, None),
    "full_band": ("Cały zespół", "group", None, None, None),
    "concert_stage": ("Scena koncertowa", "venue", "concert", None, None),
    "recording_studio": ("Studio nagraniowe", "venue", "studio", None, None),
}
MULTI_SLOTS = {"other_musician", "full_band"}
MEMBER_SLOTS = [k for k, v in SLOTS.items() if v[1] == "member"]
VENUE_SLOT = {"concert": "concert_stage", "studio": "recording_studio"}
ROLE_SLOT = {"guitarist": "guitarist", "bassist": "bassist", "drummer": "drummer"}

# order matters: the first matching rule wins ("03_bass_guitarist" is a bassist, "01_female_vocalist" a vocalist)
_RULES = [
    ("recording_studio", r"studio|recording|nagran"),
    ("concert_stage", r"stage|concert|scena|scen[ay]_|koncert|venue"),
    ("full_band", r"full[_ -]?band|whole[_ -]?band|band[_ -]?(photo|group|full)|group|caly[_ -]?zespol|zespol|^band$"),
    ("vocalist_female", r"female[_ -]?(vocal|singer)|woman[_ -]?(vocal|singer)|(vocal|singer)\w*[_ -]?(female|woman)|"
                        r"wokalistk|piosenkark|singer[_ -]?f\b|vocalist[_ -]?f\b"),
    ("vocalist_male", r"male[_ -]?(vocal|singer)|(vocal|singer)\w*[_ -]?male|wokalist|vocal|singer|frontm|piosenkarz"),
    ("bassist", r"bass|basist|basista"),
    ("drummer", r"drum|perkus|percussion"),
    ("guitarist", r"guitar|gitar"),
    ("other_musician", r"key(board|s)|synth|piano|organ|violin|cello|sax|trumpet|klawisz|skrzyp|musician|muzyk|player"),
]
_OTHER_INSTR = [
    (r"key(board|s)|klawisz|piano|organ", "keyboardist", "keyboard"),
    (r"synth", "synth_player", "analog synthesizer"),
    (r"violin|skrzyp", "violinist", "violin"),
    (r"cello|wiolonczel", "cellist", "cello"),
    (r"sax", "saxophonist", "saxophone"),
    (r"trumpet|trab", "trumpeter", "trumpet"),
]

_PL = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")


def _norm(name: str) -> str:
    stem = Path(name).stem.translate(_PL).lower()
    stem = re.sub(r"^[\d\s._-]+", "", stem)  # leading "01_"
    return re.sub(r"[\s.-]+", "_", stem)


def classify(name: str) -> str | None:
    """Reference slot of a file name (``01_female_vocalist.png`` -> ``vocalist_female``) or None."""
    s = _norm(name)
    if not s:
        return None
    for slot, rx in _RULES:
        if re.search(rx, s):
            return slot
    return None


def other_instrument(name: str) -> tuple[str, str]:
    s = _norm(name)
    for rx, role, instr in _OTHER_INSTR:
        if re.search(rx, s):
            return role, instr
    return "musician", "instrument"


def scan_source(source: str | Path) -> dict:
    """Images of a folder or ZIP grouped by slot: {"assignments": {slot: [Path]}, "unrecognized": [names]}.

    A ZIP is unpacked to the project temp folder on J: (``paths.TEMP``); the caller copies the files into the bank."""
    src = Path(source)
    if not src.exists():
        raise FileNotFoundError(f"Nie znaleziono: {src}")
    if src.is_file() and src.suffix.lower() == ".zip":
        out = paths.ensure_inside(paths.TEMP / "band_refs" / f"{src.stem[:40]}_{abs(hash(str(src))) % 10**8:08d}",
                                  "rozpakowane referencje zespołu")
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        with zipfile.ZipFile(src) as zf:
            for info in zf.infolist():
                name = Path(info.filename)
                if info.is_dir() or name.suffix.lower() not in IMAGE_EXT or name.name.startswith(("._", ".")):
                    continue
                if any(p in ("..", "__MACOSX") for p in name.parts):
                    continue
                dest = out / f"{len(list(out.iterdir())):03d}__{name.name}"
                with zf.open(info) as fh, open(dest, "wb") as w:
                    shutil.copyfileobj(fh, w)
        files = sorted(out.iterdir())
    elif src.is_dir():
        files = sorted(p for p in src.rglob("*") if p.is_file())
    elif src.is_file():
        files = [src]
    else:
        files = []
    assignments: dict[str, list[Path]] = {}
    unrecognized = []
    for p in files:
        if p.suffix.lower() not in IMAGE_EXT:
            continue
        shown = p.name.split("__", 1)[-1]
        slot = classify(shown)
        if slot is None:
            unrecognized.append(shown)
            continue
        assignments.setdefault(slot, []).append(p)
    return {"assignments": assignments, "unrecognized": unrecognized}


# ------------------------------------------------------------------ derived line-up
def _member(mid: str, role: str, gender, instrument, label_pl: str, style: str) -> dict:
    """A performer defined only by its reference picture — the image is the identity, the text never invents a face."""
    from src.director import performance as PERF
    sings = role == "vocalist"
    who = {"female": "woman", "male": "man"}.get(gender or "", "musician")
    role_en = PERF.ROLE_EN.get(role, "musician")
    trait = "appearance exactly as in the band reference image"
    act = " singing at a microphone, no instrument" if sings else (f" playing the {instrument}" if instrument else "")
    return {"id": mid, "name_pl": label_pl, "role": role, "band_role": role, "role_pl": label_pl, "role_en": role_en,
            "instrument_en": None if sings else instrument, "sings": sings, "gender": gender if sings else None,
            "age_range": "", "face_en": trait, "build_en": "", "hair_en": "", "wardrobe_en": "as in the reference image",
            "distinctive_features_en": trait, "performer": True, "visible": True, "story_character": False,
            "personality_pl": "", "story_role_pl": f"muzyk zespołu — {label_pl.lower()}",
            "reference_prompt_en": f"Portrait of a {who}, {role_en}{act}, {trait}. {style}".strip(),
            "invariant_traits_en": [trait], "from_references": True}


def derive_definition(band: dict, references: dict[str, list[str]]) -> dict:
    """New ``lineup`` / ``venues`` / ``refs`` of a band after its references changed.

    Existing members keep their ids and descriptions (a reference replaces only their picture); a role without a member
    gets a new performer ``CHAR_8x`` (never a story character id). Vocalists never hold an instrument."""
    from src.director import performance as PERF
    lineup = [dict(m) for m in band.get("lineup") or []]
    refs = {k: v for k, v in (band.get("refs") or {}).items() if not str(k).startswith("refset:")}
    venues = dict(band.get("venues") or {})
    style = band.get("style") or ""
    # members created from references earlier are rebuilt from the current references
    derived_ids = {m["id"] for m in lineup if m.get("from_references")}
    lineup = [m for m in lineup if not m.get("from_references")]
    derived_ids |= {v.get("id") for v in venues.values() if isinstance(v, dict) and v.get("from_references")}
    for k in list(refs):
        if any(k == d or k.startswith(d + "_") or k.startswith(d + ":") for d in derived_ids if d):
            refs.pop(k)
    used = {m["id"] for m in lineup}
    old_by_role = {}
    for m in band.get("lineup") or []:
        if m.get("from_references"):
            old_by_role.setdefault((m.get("band_role"), m.get("gender"), m.get("instrument_en")), []).append(m["id"])

    def new_id(key):
        for mid in old_by_role.get(key) or []:
            if mid not in used:
                old_by_role[key].remove(mid)
                used.add(mid)
                return mid
        n = PERF.BAND_ID0
        while f"CHAR_{n:02d}" in used:
            n += 1
        used.add(f"CHAR_{n:02d}")
        return f"CHAR_{n:02d}"

    for slot in MEMBER_SLOTS:
        label, _, role, gender, instr = SLOTS[slot]
        for i, rel in enumerate(references.get(slot) or []):
            r, ins = (role, instr)
            if slot == "other_musician":
                r, ins = other_instrument(rel)
            existing = next((m for m in lineup if m.get("band_role") == r and not m.get("_ref_taken")
                             and (r != "vocalist" or not gender or not m.get("gender") or m.get("gender") == gender)), None)
            if existing:
                existing["_ref_taken"] = True
                refs[existing["id"]] = rel
                if r == "vocalist":  # a singer never plays an instrument in the bank definition
                    existing.update(instrument_en=None, sings=True)
                continue
            mid = new_id((r, gender if r == "vocalist" else None, None if r == "vocalist" else ins))
            name = label if slot != "other_musician" else PERF.ROLE_PL.get(r, "Muzyk")
            if len(references.get(slot) or []) > 1:
                name = f"{name} {i + 1}"
            m = _member(mid, r, gender, ins, name, style)
            m["_ref_taken"] = True
            lineup.append(m)
            refs[mid] = rel
    for m in lineup:
        m.pop("_ref_taken", None)
    fallback = {v["performance_venue"]: v for v in PERF.fallback_venues(style)}
    for kind, slot in VENUE_SLOT.items():
        key = "concert_stage" if kind == "concert" else "studio"
        files = references.get(slot) or []
        if not files:
            continue
        v = venues.get(key) or {k: x for k, x in fallback[kind].items() if k != "performance_venue"}
        v = {**v, "from_references": True}
        venues[key] = v
        refs[v["id"]] = files[0]
        for j, rel in enumerate(files[1:], 1):
            refs[f"{v['id']}_alt{j}"] = rel
    for i, rel in enumerate(references.get("full_band") or []):
        refs[f"refset:full_band:{i}"] = rel
    from src.director import bandcheck as BC
    instruments = BC.instrument_items(lineup) if lineup else []
    return {"lineup": lineup, "venues": venues, "refs": refs, "instruments": instruments}


def status(band: dict | None, root: str | Path | None = None) -> dict:
    """What the band can do with its references: slot -> number of files, members with a picture, venues with a picture."""
    band = band or {}
    refs = band.get("refs") or {}
    root = Path(root) if root else paths.CLIP_BANK
    have = {k: len(v) for k, v in (band.get("references") or {}).items() if v}

    def exists(rel):
        try:
            return (root / rel).is_file()
        except OSError:
            return False

    members = []
    for m in band.get("lineup") or []:
        pic = any((k == m["id"] or k.startswith(m["id"] + ":") or k.startswith(m["id"] + "_")) and exists(rel)
                  for k, rel in refs.items())
        members.append({"id": m["id"], "role": m.get("band_role") or m.get("role"), "sings": bool(m.get("sings")),
                        "instrument_en": m.get("instrument_en"), "gender": m.get("gender"), "has_reference": pic,
                        "name_pl": m.get("name_pl") or m.get("role_pl")})
    venues = {}
    for kind, key in (("concert", "concert_stage"), ("studio", "studio")):
        v = (band.get("venues") or {}).get(key)
        venues[kind] = bool(v and any((k == v.get("id") or k.startswith(f"{v.get('id')}_")) and exists(rel)
                                      for k, rel in refs.items()))
    return {"slots": have, "members": members, "venues": venues,
            "complete_members": bool(members) and all(m["has_reference"] for m in members)}
