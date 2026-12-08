"""P3 corrections used by validation, export and P4 (0.4.0).

* camera_movement vs. the video prompt: the declared move must not
  contradict the camera motion described in ``video_prompt_en``;
* character presence: a character can appear physically, only as a shadow,
  a reflection, on a photograph or as a drawing; only a physical presence
  needs the invariant traits in the image prompt and a face/identity
  reference in P4 (``face_visible`` tells whether the face is shown);
* procedural material: a black screen, a solid colour, a title / text card
  is produced procedurally (no AI model).
"""
import re

from src.director.validate import _strip_negations

PRESENCE = ["physical", "shadow", "reflection", "photo", "drawing", "silhouette"]
PRESENCE_PL = {"physical": "postać w kadrze", "shadow": "tylko cień", "reflection": "odbicie", "photo": "fotografia",
               "drawing": "rysunek / obraz", "silhouette": "sylwetka (bez rysów twarzy)"}
MATERIAL = ["generated", "black_screen", "solid_color", "title_card"]

# --------------------------------------------------------------- camera movement
_CAM = r"(?:camera|shot|lens|view|frame|we)\b[^.;]{0,40}?"
CAMERA_PATTERNS = {
    "static": r"\b(static (?:camera|shot|frame)|locked[- ]off|fixed camera|camera (?:remains|stays|is) (?:still|static|fixed)|"
              r"camera does not move|no camera movement|tripod)\b",
    "pan_left": r"\bpans? (?:slowly |gently |quickly )?(?:to the )?left\b|\bpanning (?:to the )?left\b",
    "pan_right": r"\bpans? (?:slowly |gently |quickly )?(?:to the )?right\b|\bpanning (?:to the )?right\b",
    "tilt_up": r"\btilts? (?:slowly |gently )?up(?:ward)?s?\b|\btilting up\b",
    "tilt_down": r"\btilts? (?:slowly |gently )?down(?:ward)?s?\b|\btilting down\b",
    "dolly_in": r"\b(dolly(?:ing)? in|dollies in|dolly forward|push(?:es|ing)?[- ]in|pushes (?:slowly )?(?:forward|closer|toward)|"
                r"camera (?:slowly )?(?:moves|glides|creeps|advances) (?:forward|closer|toward|in)|slow push)\b",
    "dolly_out": r"\b(dolly(?:ing)? out|dollies out|dolly back(?:ward)?|pull(?:s|ing)? (?:back|out|away)|"
                 r"camera (?:slowly )?(?:moves|glides|retreats|draws) (?:back|backward|away|out)|backward dolly)\b",
    "truck_left": r"\btruck(?:s|ing)? (?:to the )?left\b|\bcamera (?:slides|glides|moves) (?:sideways )?(?:to the )?left\b",
    "truck_right": r"\btruck(?:s|ing)? (?:to the )?right\b|\bcamera (?:slides|glides|moves) (?:sideways )?(?:to the )?right\b",
    "crane_up": r"\b(cranes? up|craning up|camera (?:rises|ascends|lifts|cranes upward)|rising crane)\b",
    "crane_down": r"\b(cranes? down|craning down|camera (?:descends|lowers|drops|sinks))\b",
    "handheld": r"\b(hand[- ]?held|shaky cam(?:era)?|camera shakes|unsteady camera)\b",
    "orbit": r"\b(orbits?|orbiting|circles? around|arcs? around|camera circles|360[- ]degree)\b",
    "zoom_in": r"\b(zoom(?:s|ing)? in|slow zoom toward|crash zoom)\b",
    "zoom_out": r"\b(zoom(?:s|ing)? out)\b",
    "tracking": r"\b(tracking shot|tracks? (?:alongside|behind|with)|camera follows|follows (?:her|him|them|the \w+) (?:from|as|through)|"
                r"camera tracks|steadicam follows)\b",
}
CAMERA_RE = {k: re.compile(v, re.I) for k, v in CAMERA_PATTERNS.items()}
# moves that may co-occur with the declared one without a contradiction
COMPATIBLE = {
    "tracking": {"truck_left", "truck_right", "dolly_in", "dolly_out", "handheld"},
    "handheld": {"tracking", "dolly_in", "dolly_out", "pan_left", "pan_right"},
    "dolly_in": {"zoom_in", "handheld", "tracking"}, "zoom_in": {"dolly_in"},
    "dolly_out": {"zoom_out", "handheld", "tracking", "crane_up"}, "zoom_out": {"dolly_out"},
    "crane_up": {"tilt_down", "dolly_out"}, "crane_down": {"tilt_up", "dolly_in"},
    "orbit": {"tracking", "handheld"},
}


def camera_moves(text):
    t = _strip_negations(text or "")
    return sorted(k for k, rx in CAMERA_RE.items() if rx.search(t))


def check_camera(clip):
    """Errors when the declared camera_movement contradicts the video prompt,
    warnings when a non-static move is declared but not described."""
    declared = clip.get("camera_movement") or "static"
    found = camera_moves(clip.get("video_prompt_en"))
    moving = [m for m in found if m != "static"]
    cid = clip.get("clip_id")
    err, warn = [], []
    if declared == "static":
        if moving:
            err.append(f"{cid}.camera_movement: 'static', a video_prompt_en opisuje ruch kamery ({', '.join(moving)}) — "
                       f"ustaw camera_movement zgodnie z opisem albo usuń ruch kamery z promptu")
        return err, warn
    if "static" in found and not moving:
        err.append(f"{cid}.camera_movement: '{declared}', a video_prompt_en opisuje nieruchomą kamerę")
        return err, warn
    if not moving:
        warn.append(f"{cid}: camera_movement '{declared}' nie jest opisany w video_prompt_en")
        return err, warn
    if declared not in moving:
        ok = COMPATIBLE.get(declared, set())
        if not all(m in ok for m in moving):
            err.append(f"{cid}.camera_movement: '{declared}', a video_prompt_en opisuje {', '.join(moving)} — "
                       f"popraw pole albo opis ruchu kamery")
    return err, warn


# --------------------------------------------------------------- character presence
SHADOW = re.compile(r"\b(shadow|silhouetted shadow|cast shadow)\b", re.I)
REFLECTION = re.compile(r"\b(reflection|reflected|mirror image|in the mirror|mirrored)\b", re.I)
PHOTO = re.compile(r"\b(photograph|photo|polaroid|snapshot|portrait photo|picture frame|framed picture)\b", re.I)
DRAWING = re.compile(r"\b(drawing|sketch|sketched|painting|painted portrait|illustration|mural|graffiti portrait|doodle)\b", re.I)
BACK_VIEW = re.compile(r"\b(from behind|back view|seen from the back|back of (?:her|his|their) head|rear view|"
                       r"(?:her|his|their) back (?:to|turned)|walking away from (?:the )?camera)\b", re.I)
SILHOUETTE = re.compile(r"\b(silhouette|silhouetted|backlit figure|dark outline)\b", re.I)
FACE_HIDDEN = re.compile(r"\b(face (?:hidden|obscured|covered|in shadow|not visible)|faceless|masked|hood(?:ed)? over)\b", re.I)
FACE_SHOTS = {"medium", "medium_close", "close_up", "extreme_close_up", "over_shoulder"}
NO_FACE_SHOTS = {"insert", "extreme_wide", "aerial"}


def _near(text, rx, key, window=120):
    """``rx`` occurs within ``window`` characters of ``key`` (a character mention)."""
    for m in re.finditer(re.escape(key), text, re.I):
        a, b = max(0, m.start() - window), m.end() + window
        if rx.search(text[a:b]):
            return True
    return False


def infer_presence(clip, bible_data):
    """Presence of each character for clips without ``character_presence``
    (P3 0.3.0 exports). Heuristic, conservative: physical unless the prompt
    says shadow / reflection / photo / drawing and no physical person."""
    img = clip.get("image_prompt_en") or ""
    chars = {c["id"]: c for c in bible_data.get("characters") or []}
    out = []
    for cid in clip.get("character_ids") or []:
        ch = chars.get(cid) or {}
        keys = [w for w in re.findall(r"[A-Za-z]{4,}", (ch.get("hair_en") or "") + " " + (ch.get("wardrobe_en") or ""))][:3]
        presence = "physical"
        only = lambda rx: rx.search(img) and not re.search(r"\b(stands?|sits?|walks?|standing|sitting|walking|looks?|holding|"
                                                           r"woman|man|person|figure|girl|boy)\b", SHADOW.sub("", img), re.I)
        if only(SHADOW):
            presence = "shadow"
        elif REFLECTION.search(img) and not any(_near(img, re.compile(r"\b(stands?|sits?|standing|sitting)\b", re.I), k) for k in keys):
            presence = "reflection" if (re.search(r"\bonly (?:her|his|their) reflection\b|\breflection of\b", img, re.I)
                                        or only(REFLECTION)) else "physical"
        elif PHOTO.search(img) and re.search(r"\b(photograph|photo|polaroid|picture) of\b", img, re.I):
            presence = "photo"
        elif DRAWING.search(img) and re.search(r"\b(drawing|sketch|painting|illustration|mural) of\b", img, re.I):
            presence = "drawing"
        elif SILHOUETTE.search(img):
            presence = "silhouette"
        out.append({"character_id": cid, "presence": presence, "face_visible": face_visible(clip, presence, img)})
    return out


def _words(text):
    return re.findall(r"[a-z]+", (text or "").lower())


def implied_characters(clip, bible_data, min_words=10):
    """Characters the image prompt describes but ``character_ids`` omits.

    A character counts as described when the prompt contains a run of at least
    ``min_words`` consecutive words of its reference prompt or look fields (the
    prompt rules copy them verbatim). Such a clip shows the person, so P4 must
    give it the character's reference instead of an unrelated text-to-image face.
    """
    img = _words(_strip_negations(clip.get("image_prompt_en") or ""))
    if len(img) < min_words:
        return []
    grams = {tuple(img[i:i + min_words]) for i in range(len(img) - min_words + 1)}
    have = set(clip.get("character_ids") or [])
    chars = bible_data.get("characters") or []

    def ngrams(text):
        w = _words(text)
        return {tuple(w[i:i + min_words]) for i in range(len(w) - min_words + 1)}
    own = {ch.get("id"): set().union(*[ngrams(ch.get(f)) for f in CHAR_TEXT_FIELDS]) for ch in chars}
    # 1.0.4: only runs specific to ONE character count. Shared wording (the 9:16 composition sentence every prompt and
    # every reference prompt starts with, a common style line, a location described with the same person) used to
    # "imply" every character in every clip: wrong references and needless dependencies on their derived views.
    common = set().union(*[ngrams(x) for x in COMMON_TEXT])
    for x in (bible_data.get("locations") or []) + (bible_data.get("props") or []):
        common |= set().union(*[ngrams(v) for v in x.values() if isinstance(v, str)])
    out = []
    for ch in chars:
        if ch.get("id") in have:
            continue
        others = set().union(*[g for cid, g in own.items() if cid != ch.get("id")]) if len(own) > 1 else set()
        if own.get(ch.get("id"), set()) - others - common & grams:
            out.append(ch["id"])
    return out


CHAR_TEXT_FIELDS = ("reference_prompt_en", "face_en", "hair_en", "wardrobe_en", "build_en", "distinctive_features_en")
# composition sentences the format rules put into every prompt (src/production/formats.py) — never character-specific
COMMON_TEXT = ("Vertical 9:16 composition, subject centred, full figure fits the tall frame.",
               "Vertical 9:16 portrait composition, subject centred in the tall frame, nothing important cut off at the top "
               "or bottom.")


# a person shown in the frame, described generically ("a young adult with messy hair …")
PERSON = re.compile(r"\b(?:young (?:adult|man|woman|person)|(?:wo)?man|person|girl|boy|teenager|figure|lady|guy|"
                    r"protagonist|narrator|singer)\b", re.I)
NOT_BODY = re.compile(r"\b(?:shadow|silhouette|reflection|photo(?:graph)?|picture|drawing|poster|statue|no|without|empty)\s+"
                      r"(?:\w+\s+){0,2}$", re.I)


def implied_sole_character(clip, bible_data):
    """The only character of the bible, when the prompt shows an unnamed person.

    With one character in the Visual Bible a generically described person
    ("a young adult …") can only be that character; generating it from text
    alone gives an unrelated face. With several characters it stays ambiguous
    (warning only). Shadows, reflections, photos, drawings and "no people" do
    not count.
    """
    chars = bible_data.get("characters") or []
    if len(chars) != 1 or clip.get("character_ids") or clip.get("character_presence"):
        return []
    img = _strip_negations(clip.get("image_prompt_en") or "")
    for m in PERSON.finditer(img):
        if not NOT_BODY.search(img[max(0, m.start() - 40):m.start()]):
            return [chars[0]["id"]]
    return []


def describes_unnamed_person(clip, bible_data):
    """A person in the prompt while character_ids is empty (any bible size)."""
    if clip.get("character_ids"):
        return False
    img = _strip_negations(clip.get("image_prompt_en") or "")
    return any(not NOT_BODY.search(img[max(0, m.start() - 40):m.start()]) for m in PERSON.finditer(img))


# a caption / lyric line the prompt asks to be written into the picture (image models garble text)
QUOTED_TEXT = re.compile(r"\b(?:text|words?|letters|lettering|caption|title|inscription|slogan|reads?|reading|written|"
                         r"writes?|says?|spelling|spells?)\b[^.]{0,40}?(?:^|[\s:(])"
                         "['\"\u201c\u201e\u2018]([^'\"\u201c\u201d\u2018\u2019]{2,80})['\"\u201d\u2019]", re.I)


def requested_text(prompt):
    """Quoted text the image prompt asks to render in the frame."""
    return [m.group(1) for m in QUOTED_TEXT.finditer(_strip_negations(prompt or ""))]


def without_requested_text(prompt):
    """(prompt for the image model, texts) — sentences asking for a quoted
    caption are removed and the frame is asked to stay free of lettering; the
    caption is rendered procedurally later (montage overlay), never by the model."""
    texts = requested_text(prompt)
    if not texts:
        return prompt, []
    parts = re.split(r"(?<=[.!?])\s+", prompt.strip())
    keep = [s for s in parts if not requested_text(s)]
    clean = " ".join(keep).strip()
    clean = (clean + " " if clean else "") + "Leave the area free for a caption: no text, no letters, no writing."
    return clean, texts


def face_visible(clip, presence, img=None):
    img = img if img is not None else clip.get("image_prompt_en") or ""
    if presence in ("shadow", "silhouette"):
        return False
    if BACK_VIEW.search(img) or FACE_HIDDEN.search(img):
        return False
    if clip.get("shot_type") in NO_FACE_SHOTS:
        return False
    if clip.get("shot_type") in FACE_SHOTS or re.search(r"\b(face|eyes|expression|portrait|gaze)\b", img, re.I):
        return True
    return clip.get("shot_type") in ("medium_wide", "wide", "pov")


def presence_of(clip, bible_data):
    """Declared presence (0.4.0 prompts) or inferred one (older exports)."""
    decl = clip.get("character_presence")
    if decl:
        known = set(clip.get("character_ids") or [])
        out = [dict(p) for p in decl if p.get("character_id")]
        for p in out:
            if p.get("presence") not in PRESENCE:
                p["presence"] = "physical"
            if "face_visible" not in p:
                p["face_visible"] = face_visible(clip, p["presence"])
        have = {p["character_id"] for p in out}
        out += [p for p in infer_presence(clip, bible_data) if p["character_id"] in known - have]
        return out
    return infer_presence(clip, bible_data)


def physical_ids(clip, bible_data):
    return [p["character_id"] for p in presence_of(clip, bible_data) if p["presence"] in ("physical", "silhouette")]


def check_presence(clip, bible_data):
    err = []
    cid = clip.get("clip_id")
    ids = set(clip.get("character_ids") or [])
    for p in clip.get("character_presence") or []:
        if p.get("character_id") not in ids:
            err.append(f"{cid}.character_presence: {p.get('character_id')} nie ma w character_ids")
        if p.get("presence") not in PRESENCE:
            err.append(f"{cid}.character_presence: nieznany typ obecności {p.get('presence')!r} ({'/'.join(PRESENCE)})")
    return err


# --------------------------------------------------------------- procedural material
BLACK = re.compile(r"\b(black screen|pure black|complete darkness|total darkness|black frame|blank black|screen (?:is |goes )?black|"
                   r"solid black|fade(?:s|d)? (?:in )?(?:from|to) black|pitch[- ]black (?:screen|frame))\b", re.I)
SOLID = re.compile(r"\b(solid|flat|plain|uniform|blank) (?:white|red|blue|grey|gray|green|yellow|orange|purple|pink|"
                   r"#[0-9a-f]{6}|\w+ )?(?:colou?r(?:ed)? )?(?:screen|frame|background|field|card)\b|\bwhite screen\b", re.I)
TITLE = re.compile(r"\b(title card|text card|intertitle|end card|credits? card|caption card|typography (?:card|screen)|"
                   r"kinetic typography on (?:a )?(?:plain|solid|black))\b", re.I)
SCENE_WORDS = re.compile(r"\b(woman|man|person|figure|girl|boy|street|room|city|forest|sea|wall|window|car|hand|face|sky|"
                         r"corridor|interior|landscape|building|crowd|tree|door|floor|stage)\b", re.I)
COLOR_WORDS = {"black": "#000000", "white": "#FFFFFF", "red": "#B00000", "blue": "#0A2A8A", "grey": "#808080", "gray": "#808080",
               "green": "#0A6A2A", "yellow": "#E0C000", "orange": "#E06A00", "purple": "#5A1A7A", "pink": "#E07AA0"}


def material_of(clip):
    """('generated' | 'black_screen' | 'solid_color' | 'title_card', details)."""
    decl = clip.get("material")
    img = clip.get("image_prompt_en") or ""
    text = img + " " + (clip.get("description_pl") or "")
    if decl in MATERIAL and decl != "generated":
        kind = decl
    elif clip.get("character_ids") or SCENE_WORDS.search(_strip_negations(img)):
        return "generated", {}
    elif BLACK.search(text) or re.search(r"\bczarn\w* ekran\w*|\bciemność\b", text, re.I):
        kind = "black_screen"
    elif TITLE.search(text) or re.search(r"\bplansz\w*|\bnapis\w* na (?:czarnym|jednolitym)", text, re.I):
        kind = "title_card"
    elif SOLID.search(text):
        kind = "solid_color"
    else:
        return "generated", {}
    color = "#000000"
    if kind != "black_screen":
        m = re.search(r"#[0-9A-Fa-f]{6}", img)
        if m:
            color = m.group(0).upper()
        else:
            for w, hx in COLOR_WORDS.items():
                if re.search(rf"\b{w}\b", img, re.I):
                    color = hx
                    break
    return kind, {"color": color, "note_pl": "materiał proceduralny — bez modelu AI (P4 renderuje go bezpośrednio)"}


def is_procedural(clip):
    return material_of(clip)[0] != "generated"
