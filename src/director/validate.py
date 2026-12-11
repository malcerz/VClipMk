"""Validation of every director stage (P3): JSON shape is enforced by the
schema; these checks cover IDs, links, language, prompt roles and visual
contradictions. Each function returns ``(errors, warnings)``; errors are
sent back to the LLM for a retry of the failing fragment only."""
import re

from src.director import schemas

HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
PL_CHARS = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
IMAGE_MOTION = re.compile(r"\b(pans?|panning|dolly|dollies|zooms?|zooming|tilts?|tracking shot|camera moves?|moves? toward|"
                          r"walks? (?:in|out|away|toward)|starts? to|begins? to|then)\b", re.I)
VIDEO_MOTION = re.compile(r"\b(mov|walk|run|turn|ris|rose|fall|fell|pan|dolly|zoom|tilt|track|drift|slow|gradual|lift|rais|open|clos|"
                          r"reach|step|look|spin|flow|sway|flicker|push|pull|orbit|follow|approach|lean|glanc|breath|blow|shift|"
                          r"crawl|float|descend|ascend|emerg|intensif|fill|flood|appear|disappear|fad|dim|glow|puls|flash|shak|"
                          r"swirl|distort|fractur|shatter|explod|dissolv|morph|transform|grow|shrink|spread|scatter|collaps|crumbl|"
                          r"burst|flutter|rippl|drip|rain|scroll|glitch|accelerat|decelerat|expand|contract|dodg|jump|danc|sing|"
                          r"scream|shout|clench|lower|nod|blink|smil|cr[iy]|sit|stand|kneel|rotat|slid|roll|creep|sweep|reveal|"
                          r"rush|swing|wav|fly|flie|chas|grab|throw|hold|press|touch|reach|bend|rais|tremb|shiver|pour|burn|melt|"
                          r"brighten|darken|sharpen|blur|focus|rack|push|pull|circl|hover|swarm|surg|engulf|consum|cover|uncover|"
                          r"tighten|widen|narrow|climb|drop|sink|bounce|vibrat|wobbl|twist|stretch|sprint|march|stumbl|freez|"
                          r"thaw|ignit|spark|beat|strik|hit|punch|kick|pass|cross|enter|exit|leav|arriv|return|travel)\w*", re.I)
MULTI_CUT = re.compile(r"\b(cut to|cuts to|then cut|hard cut|scene changes?|transition(?:s)? to|smash cut|jump cut|"
                       r"montage|several shots|multiple shots|new scene)\b", re.I)
NIGHT = re.compile(r"\b(night|nighttime|midnight|moonlit|after dark)\b", re.I)
DAY = re.compile(r"\b(midday|noon|daylight|sunny afternoon|bright day|broad daylight)\b", re.I)
INDUSTRIAL = re.compile(r"\b(industrial|factory|factories|warehouse|rust|rusty|smokestack|steel mill|concrete bunker|"
                        r"fabryk\w*|hal\w* przemysłow\w*|magazyn\w*|rdz\w*|industrialn\w*)\b", re.I)


def english(text, min_ascii=0.97):
    if not text:
        return False
    if any(c in PL_CHARS for c in text):
        return False
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c.isascii() for c in letters) / len(letters) >= min_ascii


def _ids(items):
    return [x.get("id") for x in items]


LINE_RANGE = re.compile(r"^(L)(\d+)\s*[-–]\s*L?(\d+)$")


def expand_line_ranges(ids, known):
    """'L001-L006' written by the model as one ID becomes L001…L006 when all of
    them exist (deterministic, no new meaning); anything else stays for the check."""
    out = []
    for x in ids:
        m = LINE_RANGE.match(str(x).strip()) if x not in known else None
        if m and int(m.group(2)) <= int(m.group(3)):
            w = len(m.group(2))
            rng = [f"L{n:0{w}d}" for n in range(int(m.group(2)), int(m.group(3)) + 1)]
            if all(r in known for r in rng):
                out += [r for r in rng if r not in out]
                continue
        if x not in out:
            out.append(x)
    return out


def interpretation(data, ctx):
    err, warn = [], []
    known = {ln["id"] for ln in ctx["lines"]}
    if ctx["lyrics"]["has_text"]:
        for k in ("text_facts",):
            if not data.get(k):
                err.append(f"{k}: puste — wypisz treści wynikające wprost z tekstu z identyfikatorami wersów")
        for group, key in (("text_facts", "line_ids"), ("emotions", "evidence_line_ids"), ("symbols", "evidence_line_ids"),
                           ("characters", "evidence_line_ids"), ("recurring_motifs", "line_ids")):
            for i, it in enumerate(data.get(group) or []):
                if it.get(key):
                    it[key] = expand_line_ranges(it[key], known)
                bad = [x for x in it.get(key) or [] if x not in known]
                if bad:
                    err.append(f"{group}[{i}].{key}: nieistniejące ID wersów {bad[:5]}")
                if group == "text_facts" and not it.get(key):
                    err.append(f"text_facts[{i}]: brak identyfikatorów wersów (fakt z tekstu musi mieć dowód)")
        stanzas = {s["id"] for s in ctx["stanzas"] if s.get("line_ids")}
        got = {f.get("stanza_id") for f in data.get("fragments") or []}
        if stanzas and len(got & stanzas) < max(1, len(stanzas) // 2):
            err.append(f"fragments: zinterpretuj kolejne fragmenty (zwrotki) — oczekiwane ID: {sorted(stanzas)[:12]}")
    for k in ("main_theme_pl", "message_pl", "narrator_pl", "conflict_pl"):
        if not (data.get(k) or "").strip():
            # an instrumental piece has no narrator and may have no stated conflict
            if k in ("narrator_pl", "conflict_pl") and not ctx["lyrics"]["has_text"]:
                warn.append(f"{k}: puste (utwór bez tekstu)")
            else:
                err.append(f"{k}: puste")
    return err, warn


FIELD_NAME = re.compile(r"^[a-z]+(_[a-z]+)*_(pl|en|id|ids)$")
DIFF_LEAK = re.compile(r"^(LOW|MEDIUM|HIGH)\b")


def concepts(items, ctx, user):
    err, warn = [], []
    if len(items) != 3:
        err.append(f"oczekiwano 3 koncepcji, jest {len(items)}")
    vt = user.get("video_type") or "auto"
    ae = user.get("aesthetic") or "auto"
    for i, c in enumerate(items):
        if vt != "auto" and c.get("video_type") != vt:
            err.append(f"concepts[{i}].video_type: użytkownik wybrał {vt}")
        if ae not in ("auto", "custom") and c.get("aesthetic") != ae:
            err.append(f"concepts[{i}].aesthetic: użytkownik wybrał {ae}")
        for f in ("description_pl", "message_pl", "lyrics_presentation_pl", "ending_pl"):
            if len((c.get(f) or "").strip()) < 20:
                err.append(f"concepts[{i}].{f}: za krótkie")
        for f, v in c.items():
            if isinstance(v, list):
                leak = [x for x in v if isinstance(x, str) and (FIELD_NAME.match(x.strip()) or DIFF_LEAK.match(x.strip()))]
                if leak:
                    err.append(f"concepts[{i}].{f}: zawiera nazwy lub wartości innych pól {leak[:2]} — lista ma zawierać tylko {f}")
    has_lyrics = bool((ctx.get("lyrics") or {}).get("has_text"))
    expected_modes = ("literal", "mixed", "artistic")
    sim_limit = 0.56 if has_lyrics else 0.45
    sims = []
    if has_lyrics and len(items) == 3:
        modes = [str(c.get("literalism_mode") or "").lower().strip() for c in items]
        if modes != list(expected_modes):
            for idx, exp in enumerate(expected_modes):
                if modes[idx] != exp:
                    err.append(f"concepts[{idx}].literalism_mode: oczekiwano '{exp}' ({exp}), jest '{modes[idx]}'")
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            s = similarity(items[i], items[j])
            sims.append(((i, j), s))
            if s > sim_limit:
                err.append(f"concepts[{j}]: zbyt podobna do concepts[{i}] (podobieństwo {s:.2f}) — inna fabuła, miejsca i środki wyrazu")
    if vt == "auto" and len({c.get("video_type") for c in items}) == 1 and len({c.get("aesthetic") for c in items}) == 1:
        warn.append("wszystkie koncepcje mają ten sam typ i estetykę")
    text_ind = bool(INDUSTRIAL.search(ctx.get("original_text") or ""))
    user_ind = bool(INDUSTRIAL.search(user.get("directions") or ""))
    n_ind = sum(1 for c in items if INDUSTRIAL.search(" ".join(str(c.get(f) or "") for f in ("description_pl", "aesthetic_pl", "key_locations_pl"))))
    if not text_ind and not user_ind and n_ind >= 2:
        err.append("co najmniej dwie koncepcje używają estetyki industrialnej, której nie ma w tekście ani we wskazówkach — "
                   "nie wywodź estetyki z gatunku muzycznego")
    return err, warn, sims


def _words(c):
    t = " ".join(str(c.get(f) or "") for f in ("title_pl", "description_pl", "aesthetic_pl", "ending_pl", "key_locations_pl"))
    return {w for w in re.findall(r"\w{4,}", t.lower())}


def similarity(a, b):
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / max(1, len(wa | wb))


def bible(data, budget, locked_ids=()):
    err, warn = [], []
    ch, lo, pr = data.get("characters") or [], data.get("locations") or [], data.get("props") or []
    for group, items, pref in (("characters", ch, "CHAR_"), ("locations", lo, "LOC_"), ("props", pr, "PROP_")):
        ids = _ids(items)
        if len(set(ids)) != len(ids):
            err.append(f"{group}: zduplikowane ID")
        for i, x in enumerate(items):
            if not re.fullmatch(pref + r"\d{2}", x.get("id") or ""):
                err.append(f"{group}[{i}].id: format {pref}NN")
    # 1.0.3: musicians and performance venues do not count against the story limits
    if len([c for c in ch if not c.get("performer")]) > int(budget["max_characters"]):
        err.append(f"characters: maks. {budget['max_characters']} postaci (budżet)")
    if len([l for l in lo if not l.get("performance_venue")]) > int(budget["max_locations"]):
        err.append(f"locations: maks. {budget['max_locations']} lokalizacji (budżet)")
    if not lo:
        err.append("locations: co najmniej jedna lokalizacja")
    for i, c in enumerate(ch):
        if c.get("id") in locked_ids:
            continue
        if not english(c.get("reference_prompt_en")):
            err.append(f"characters[{i}].reference_prompt_en: musi być po angielsku")
        if not c.get("from_references") and len(c.get("invariant_traits_en") or []) < 3:
            err.append(f"characters[{i}].invariant_traits_en: co najmniej 3 niezmienne cechy")
    for i, l in enumerate(lo):
        if l.get("id") in locked_ids:
            continue
        if not english(l.get("reference_prompt_en")):
            err.append(f"locations[{i}].reference_prompt_en: musi być po angielsku")
    for i, p in enumerate(data.get("color_palette") or []):
        if not HEX.match(p.get("hex") or ""):
            err.append(f"color_palette[{i}].hex: format #RRGGBB")
    if len(data.get("color_palette") or []) < 3:
        err.append("color_palette: co najmniej 3 kolory")
    if not data.get("continuity_rules_en"):
        err.append("continuity_rules_en: puste")
    return err, warn


def scene(sc, ctx, bible_data, seg_ids_allowed=None):
    err = []
    ch = {c["id"] for c in bible_data.get("characters") or []}
    lo = {l["id"] for l in bible_data.get("locations") or []}
    pr = {p["id"] for p in bible_data.get("props") or []}
    segs = {s["id"] for s in ctx["segments"]}
    lines = {ln["id"]: ln for ln in ctx["lines"]}
    bad = [x for x in sc.get("character_ids") or [] if x not in ch]
    if bad:
        err.append(f"{sc.get('id')}.character_ids: nieznane {bad} (dostępne {sorted(ch)})")
    if sc.get("location_id") not in lo:
        err.append(f"{sc.get('id')}.location_id: nieznana {sc.get('location_id')} (dostępne {sorted(lo)})")
    bad = [x for x in sc.get("prop_ids") or [] if x not in pr]
    if bad:
        err.append(f"{sc.get('id')}.prop_ids: nieznane {bad}")
    bad = [x for x in sc.get("segment_ids") or [] if x not in segs]
    if bad or not sc.get("segment_ids"):
        err.append(f"{sc.get('id')}.segment_ids: nieznane lub puste {bad}")
    if seg_ids_allowed is not None and sorted(sc.get("segment_ids") or []) != sorted(seg_ids_allowed):
        err.append(f"{sc.get('id')}.segment_ids: scena musi obejmować dokładnie {seg_ids_allowed}")
    own = set(sc.get("segment_ids") or [])
    if sc.get("line_ids"):
        sc["line_ids"] = expand_line_ranges(sc["line_ids"], set(lines))
    for x in sc.get("line_ids") or []:
        ln = lines.get(x)
        if ln is None:
            err.append(f"{sc.get('id')}.line_ids: nieznany wers {x}")
        elif ln["tier"] != "meaning_only" and ln["segment_ids"] and not (set(ln["segment_ids"]) & own):
            err.append(f"{sc.get('id')}.line_ids: wers {x} jest śpiewany w {ln['segment_ids']}, poza segmentami sceny")
    sl = sc.get("start_line_id")
    if sl:
        ln = lines.get(sl)
        if ln is None or ln["tier"] != "anchor":
            err.append(f"{sc.get('id')}.start_line_id: tylko wers zsynchronizowany (aligned/manual) może być kotwicą czasu")
    return err


def story_structure(scenes, ctx):
    """Scenes must cover all P1 segments in order (a segment may be split
    between consecutive scenes only by an anchor line). Returns errors."""
    err = []
    order = [s["id"] for s in ctx["segments"]]
    seen = []
    for sc in scenes:
        for sid in sc.get("segment_ids") or []:
            if sid in order and (not seen or seen[-1] != sid):
                seen.append(sid)
    missing = [s for s in order if s not in seen]
    if missing:
        err.append(f"segmenty bez sceny: {missing}")
    idx = [order.index(s) for s in seen if s in order]
    if idx != sorted(idx):
        err.append("sceny muszą iść w kolejności segmentów")
    if len(set(_ids(scenes))) != len(scenes):
        err.append("zduplikowane ID scen")
    return err


def clip_prompt(c, scene_d, bible_data):
    from src.director import clipcheck as CC  # 0.4.0: camera, presence, procedural material
    err, warn = [], []
    kind, _ = CC.material_of(c)
    if kind != "generated":
        # black screen / solid colour / title card: produced procedurally (no AI model),
        # so it needs no location, no motion and no character traits
        if not english(c.get("image_prompt_en"), 0.95):
            err.append(f"{c.get('clip_id')}.image_prompt_en: musi być po angielsku")
        if c.get("character_ids"):
            err.append(f"{c.get('clip_id')}: materiał proceduralny ({kind}) nie może mieć postaci")
        warn.append(f"{c.get('clip_id')}: materiał proceduralny ({kind}) — bez generatora AI")
        return err, warn
    for f in ("image_prompt_en", "video_prompt_en", "negative_prompt_en", "camera_position_en", "character_motion_en",
              "lighting_en", "action_start_en", "action_end_en"):
        if f == "negative_prompt_en" and not c.get(f):
            continue
        if f == "character_motion_en" and not (c.get(f) or "").strip():
            if c.get("character_ids"):
                err.append(f"{c.get('clip_id')}.{f}: puste, a klip ma postacie {c.get('character_ids')}")
            continue
        if not english(c.get(f), 0.95):
            bad_w = [w for w in re.findall(r"\w+", c.get(f) or "") if any(not ch.isascii() for ch in w)][:4]
            hint = (f" — usuń polskie słowa {bad_w}; nie cytuj tekstu piosenki ani napisów, opisz obraz po angielsku"
                    if bad_w else "")
            err.append(f"{c.get('clip_id')}.{f}: musi być po angielsku{hint}")
    for f in ("image_prompt_en", "video_prompt_en"):
        if TEXT_IN_FRAME.search(c.get(f) or ""):
            err.append(f"{c.get('clip_id')}.{f}: cytowany napis/tekst w kadrze — napisy dodaje montaż, generator źle renderuje "
                       "tekst; usuń cytat i opisz tylko wolne miejsce na napis")
    if IMAGE_MOTION.search(c.get("image_prompt_en") or ""):
        err.append(f"{c.get('clip_id')}.image_prompt_en: opisuje ruch/zmianę — prompt obrazu to tylko stan początkowy kadru")
    if not VIDEO_MOTION.search(c.get("video_prompt_en") or ""):
        err.append(f"{c.get('clip_id')}.video_prompt_en: brak opisu ruchu w czasie")
    if MULTI_CUT.search(_strip_negations(c.get("video_prompt_en") or "")):
        err.append(f"{c.get('clip_id')}.video_prompt_en: jeden klip = jedno ujęcie ciągłe, bez cięć i zmian scenografii")
    if len(re.findall(r"\b(?:then|after that|afterwards|next)\b", c.get("video_prompt_en") or "", re.I)) > 1:
        err.append(f"{c.get('clip_id')}.video_prompt_en: zbyt wiele kolejnych zmian w jednym krótkim klipie")
    chars = {x["id"]: x for x in bible_data.get("characters") or []}
    locs = {x["id"]: x for x in bible_data.get("locations") or []}
    bad = [x for x in c.get("character_ids") or [] if x not in chars]
    if bad:
        err.append(f"{c.get('clip_id')}.character_ids: nieznane {bad}")
    if c.get("location_id") not in locs:
        err.append(f"{c.get('clip_id')}.location_id: nieznana {c.get('location_id')}")
    elif scene_d and c.get("location_id") != scene_d.get("location_id"):
        warn.append(f"{c.get('clip_id')}: lokalizacja inna niż sceny {scene_d.get('id')}")
    e2, w2 = CC.check_camera(c)
    err += e2
    warn += w2
    err += CC.check_presence(c, bible_data)
    for cid in CC.implied_characters(c, bible_data) or CC.implied_sole_character(c, bible_data):
        warn.append(f"{c.get('clip_id')}: prompt obrazu opisuje postać {cid}, ale nie ma jej w character_ids")
    if CC.requested_text(c.get("image_prompt_en")):
        warn.append(f"{c.get('clip_id')}: prompt obrazu prosi o napis w kadrze — generatory zniekształcają tekst; napisy dodaje montaż")
    img = (c.get("image_prompt_en") or "").lower()
    # only a character physically in the frame must show its invariant traits;
    # a shadow, reflection, photograph or drawing of it need not
    physical = set(CC.physical_ids(c, bible_data))
    for cid in c.get("character_ids") or []:
        if cid not in physical:
            continue
        ch = chars.get(cid)
        if not ch:
            continue
        traits = [t for t in ch.get("invariant_traits_en") or [] if t]
        hits = sum(1 for t in traits if _trait_hit(t, img))
        # A detail shot (close-up of a hand, an insert) shows only part of a character: one trait is enough.
        need = 1 if c.get("shot_type") in DETAIL_SHOTS else min(2, len(traits))
        if traits and hits < need:
            err.append(f"{c.get('clip_id')}.image_prompt_en: brak niezmiennych cech {cid} ({'; '.join(traits[:4])})")
    loc = locs.get(c.get("location_id"))
    if loc:
        lt = " ".join([loc.get("time_of_day_en") or "", loc.get("lighting_en") or ""])
        cl = " ".join([c.get("lighting_en") or "", c.get("image_prompt_en") or ""])
        if NIGHT.search(lt) and DAY.search(cl) and not NIGHT.search(cl):
            warn.append(f"{c.get('clip_id')}: pora dnia (dzień) sprzeczna z lokalizacją {loc['id']} (noc)")
        if DAY.search(lt) and NIGHT.search(cl) and not DAY.search(cl):
            warn.append(f"{c.get('clip_id')}: pora dnia (noc) sprzeczna z lokalizacją {loc['id']} (dzień)")
    return err, warn


def _trait_hit(trait, text):
    """Trait present in the prompt: at least half of its content words, compared by
    5-letter stems (glitching ~ glitchy, pixelated ~ pixels)."""
    words = [w for w in re.findall(r"[a-z]{4,}", trait.lower()) if w not in STOP]
    if not words:
        return True
    return sum(1 for w in words if w[:5] in text) >= max(1, len(words) // 2)


DETAIL_SHOTS = {"close_up", "extreme_close_up", "insert"}
STOP = {"with", "wears", "wearing", "always", "their", "very", "when", "that", "from", "into", "emits", "has", "have"}
TEXT_IN_FRAME = re.compile(r"\b(reading|saying|says|spelling|spells|text|words?|letters|caption|subtitles?|lyrics?|slogan|sign)\b[^.;]{0,24}[\s:]['“„‘\"]\w", re.I)
NEGATION = re.compile(r"\b(no|without|not|never|avoid|avoiding)\b[^.;]{0,48}", re.I)
TO_BLACK = re.compile(r"\b(cuts?|fades?|dissolves?) to (black|white|darkness)\b", re.I)


def _strip_negations(text):
    """'no cuts or scene changes' and 'cuts to black' are not cuts to another shot."""
    return TO_BLACK.sub(" ", NEGATION.sub(" ", text))


# ------------------------------------------------------------------ script hygiene
CYR2LAT = str.maketrans({"а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "т": "t", "к": "k", "м": "m",
                         "н": "n", "и": "i", "л": "l", "д": "d", "г": "g", "з": "z", "в": "w", "ь": "", "ы": "y", "й": "j",
                         "А": "A", "Е": "E", "О": "O", "Р": "P", "С": "C", "Т": "T", "К": "K", "М": "M", "Н": "H", "В": "B", "Х": "X"})
_WORD = re.compile(r"\w+", re.U)


def _is_latin(c):
    return c.isascii() or c in PL_CHARS or "À" <= c <= "ɏ"


def _fix_word(m, counter):
    w = m.group(0)
    letters = [c for c in w if c.isalpha()]
    if not letters or all(_is_latin(c) for c in letters):
        return w
    latin = sum(_is_latin(c) for c in letters)
    if latin and all(_is_latin(c) or "Ѐ" <= c <= "ӿ" for c in letters):
        counter[0] += 1  # mixed Latin/Cyrillic glitch inside one word: transliterate
        return w.translate(CYR2LAT)
    counter[1].append(w)
    return w


def normalize(obj, counter=None):
    """Fix words where the model mixed Cyrillic letters into a Latin word
    (a known Qwen artefact). Words fully in another script are reported."""
    counter = counter if counter is not None else [0, []]
    if isinstance(obj, str):
        return _WORD.sub(lambda m: _fix_word(m, counter), obj)
    if isinstance(obj, list):
        return [normalize(x, counter) for x in obj]
    if isinstance(obj, dict):
        return {k: normalize(v, counter) for k, v in obj.items()}
    return obj
