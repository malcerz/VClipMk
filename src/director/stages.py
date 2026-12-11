"""The seven LLM stages of the director (P3).

1 interpretation · 2 concepts · 3 visual bible · 4 story & scenes ·
5 shot plan (clip briefs per scene) · 6 per-clip prompts · 7 consistency.

Every call uses a JSON Schema. After a call the stage validator runs; only
the invalid fragment (one concept, one character / location, one scene, one
clip) is requested again, with the validator's messages as feedback. Locked
items are passed to the model as fixed and copied back verbatim.
"""
import json
import re

from src.director import literalism as LIT
from src.director import schemas as S
from src.director import validate as V
from src.director.context import lines_for_prompt, segments_for_prompt
from src.director.llm import LLMError

MAX_RETRY = 2
SYSTEM = (
    "Jesteś doświadczonym reżyserem teledysków i scenarzystą. Pracujesz na podstawie tekstu piosenki, analizy muzyki "
    "i wskazówek użytkownika. Odpowiadasz WYŁĄCZNIE obiektem JSON zgodnym z podanym schematem. Pola z sufiksem _pl "
    "piszesz po polsku, pola z sufiksem _en wyłącznie po angielsku. Nie wymyślasz czasów (sekund) — scenariusz wiąże się "
    "z identyfikatorami segmentów muzyki (S..) i wersów (L..), dokładne czasy liczy osobny program. Estetyki nie "
    "wyprowadzasz z gatunku muzycznego (np. punk lub metal nie oznacza automatycznie industrialnych hal, rdzy i betonu) — "
    "wynika ona z treści tekstu, emocji i wskazówek reżysera."
)


class StageError(RuntimeError):
    def __init__(self, stage, errors):
        super().__init__(f"{stage}: " + "; ".join(errors[:6]))
        self.stage, self.errors = stage, errors


def _msg(user, system=SYSTEM):
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _feedback(prev, errors):
    return ("\n\nPOPRZEDNIA ODPOWIEDŹ BYŁA NIEPOPRAWNA. Popraw wyłącznie wskazane błędy, resztę zachowaj:\n- "
            + "\n- ".join(errors[:12]) + "\nPoprzednia odpowiedź (JSON):\n" + json.dumps(prev, ensure_ascii=False)[:6000])


def _variant(nonce):
    return f"\n\n(Wariant {nonce}: zaproponuj wyraźnie inne rozwiązanie niż wcześniej.)" if nonce else ""


def _directions(user):
    d = (user.get("directions") or "").strip()
    vt = user.get("video_type") or "auto"
    ae = user.get("aesthetic") or "auto"
    out = [f"Typ teledysku: {S.VIDEO_TYPES_PL.get(vt, vt)}" + (" (wybierz najlepszy dla treści)" if vt == "auto" else " (obowiązkowy)"),
           f"Estetyka: {S.AESTHETICS_PL.get(ae, ae)}" + (" (wybierz najlepszą dla treści)" if ae == "auto" else " (obowiązkowa)")]
    if ae == "custom" and user.get("custom_aesthetic"):
        out.append(f"Własny opis estetyki: {user['custom_aesthetic']}")
    out.append(f"Wskazówki reżysera: {d}" if d else "Wskazówki reżysera: brak")
    return "\n".join(out)


def _song(ctx, with_lines=True):
    f = ctx["facts"]
    head = (f"Utwór: {ctx['duration']:.1f} s, tempo ok. {f.get('bpm') or '?'} BPM, metrum {f.get('meter') or '?'}.\n"
            f"Nastrój wg analizy audio (tylko informacyjnie): {f.get('mood_en') or '—'}. "
            f"Gatunek wg analizy (NIE wyznacza estetyki): {f.get('genre_en') or '—'}.\n"
            f"Segmenty muzyczne (P1):\n{segments_for_prompt(ctx)}")
    if not with_lines:
        return head
    if ctx["lyrics"]["has_text"]:
        tiers = ctx["lyrics"]["tiers"]
        head += (f"\n\nTekst piosenki z identyfikatorami wersów. Poziomy: anchor = wers zsynchronizowany (może być kotwicą "
                 f"czasu), approximate = czas przybliżony, meaning_only = tylko znaczenie, bez czasu "
                 f"(anchor {tiers['anchor']}, approximate {tiers['approximate']}, meaning_only {tiers['meaning_only']}):\n"
                 + lines_for_prompt(ctx))
        st = [f"{s['id']}: {s['line_ids'][0]}–{s['line_ids'][-1]}" + (f" (powtórzenie {s['repeat_of']})" if s.get("repeat_of") else "")
              for s in ctx["stanzas"] if s.get("line_ids")]
        if st:
            head += "\nZwrotki (stanza_id): " + "; ".join(st)
    else:
        head += "\n\nUtwór nie ma tekstu (instrumentalny) — opowieść buduj z muzyki: energii, dynamiki i struktury segmentów."
    return head


def _retry_whole(llm, stage, build, schema, check, num_predict, nonce=None, temperature=0.5):
    prompt = build() + _variant(nonce)
    data = llm.json(stage, _msg(prompt), schema, temperature=temperature, num_predict=num_predict, label="całość",
                    use_cache=nonce is None)
    errors = check(data)
    attempts = 0
    while errors and attempts < MAX_RETRY:
        attempts += 1
        data = llm.json(stage, _msg(prompt + _feedback(data, errors)), schema, temperature=0.3, num_predict=num_predict,
                        label=f"poprawka {attempts}")
        errors = check(data)
    return data, errors, attempts


# ------------------------------------------------------------------ 1 interpretation
def interpretation(llm, ctx, user, nonce=None):
    def build():
        return (f"ETAP 1 — INTERPRETACJA TEKSTU.\n{_song(ctx)}\n\n{_directions(user)}\n\n"
                "Opisz temat, przesłanie, znaczenie dosłowne i metaforyczne, narratora, postaci, konflikt, emocje (z ID wersów "
                "jako dowodem), rozwój narracji, symbole, motywy powracające i możliwe interpretacje zakończenia. "
                "Rozdziel ściśle: text_facts = tylko to, co tekst mówi wprost (każdy fakt z ID wersów); model_interpretations = "
                "Twoje interpretacje (z podstawą w wersach i pewnością). W fragments zinterpretuj kolejne zwrotki (stanza_id). "
                "W genre_note_pl napisz, dlaczego obraz nie powinien wynikać z gatunku, tylko z treści."
                if ctx["lyrics"]["has_text"] else
                f"ETAP 1 — INTERPRETACJA UTWORU INSTRUMENTALNEGO.\n{_song(ctx)}\n\n{_directions(user)}\n\n"
                "Brak tekstu: text_facts, fragments i evidence_line_ids zostaw puste. Opisz możliwy temat, emocje i rozwój "
                "wynikające z muzyki (energia, dynamika, struktura) jako model_interpretations.")
    data, errors, n = _retry_whole(llm, "1_interpretation", build, S.INTERPRETATION,
                                   lambda d: V.interpretation(d, ctx)[0], 3000, nonce)
    return {"data": data, "validation": {"errors": errors, "retries": n, "warnings": V.interpretation(data, ctx)[1]}}


def _interp_brief(interp):
    d = interp["data"]
    out = [f"Temat: {d.get('main_theme_pl')}", f"Przesłanie: {d.get('message_pl')}", f"Narrator: {d.get('narrator_pl')}",
           f"Konflikt: {d.get('conflict_pl')}", f"Rozwój: {d.get('narrative_development_pl')}",
           "Emocje: " + ", ".join(e.get("emotion_pl", "") for e in d.get("emotions") or []),
           "Symbole: " + "; ".join(f"{s.get('symbol_pl')} — {s.get('meaning_pl')}" for s in d.get("symbols") or []),
           "Zakończenie: " + " | ".join(d.get("ending_interpretations_pl") or [])]
    return "\n".join(out)


# ------------------------------------------------------------------ 2 concepts
def concepts(llm, ctx, user, interp, keep=None, nonce=None):
    """3 concepts (100% literal, 50% mixed, 20% artistic when lyrics exist; classic 3 artistic when instrumental)."""
    keep = keep or {}
    has_text = bool((ctx.get("lyrics") or {}).get("has_text"))

    def _normalize_modes(items):
        for i, c in enumerate(items):
            c["id"] = f"C{i + 1}"
            if has_text and i < 3:
                mode = LIT.MODES[i]
                c["literalism_mode"] = mode
                c["target_literal_pct"] = LIT.TARGET_PCT[mode]
        for i, c in keep.items():
            if i < len(items):
                items[i] = c
        return items

    def build():
        k = ""
        if keep:
            k = "\nNastępujące koncepcje są ZABLOKOWANE i muszą wrócić bez zmian na tych samych pozycjach:\n" + json.dumps(
                {str(i): c for i, c in keep.items()}, ensure_ascii=False)
        facts = [f"{', '.join(x.get('line_ids') or [])}: {x.get('statement_pl')}" for x in (interp.get("data") or {}).get("text_facts") or []][:18]
        facts_txt = ("\nFakty z tekstu:\n- " + "\n- ".join(facts)) if (has_text and facts) else ""
        if has_text:
            return (
                f"ETAP 2 — TRZY KONCEPCJE TELEDYSKU WG STOPNIA DOSŁOWNOŚCI.\n{_song(ctx, with_lines=True)}\n\n"
                f"Interpretacja:\n{_interp_brief(interp)}{facts_txt}\n\n{_directions(user)}\n\n"
                f"{LIT.CONCEPT_GUIDANCE_PL}\n\n"
                "Propozycje muszą różnić się nie tylko opisem ogólnym, ale przede wszystkim stopniem dosłowności względem tekstu "
                "piosenki (C1=100%, C2=50%, C3=20%), fabułą, miejscami i zakończeniem. Dla każdej podaj także trudność realizacji "
                "przez lokalny generator wideo (krótkie klipy ~5 s, stała postać jest trudna, tłumy i dialogi są bardzo trudne). "
                "Zwróć dokładnie C1, C2, C3 z polami literalism_mode i target_literal_pct." + k
            )
        return (f"ETAP 2 — TRZY KONCEPCJE TELEDYSKU.\n{_song(ctx, with_lines=False)}\n\nInterpretacja:\n{_interp_brief(interp)}\n\n"
                f"{_directions(user)}\n\nUtwór jest instrumentalny — zaproponuj 3 wyraźnie odmienne koncepcje artystyczne "
                "(inna fabuła/świat, inne miejsca, inna estetyka, inne zakończenie). Dla każdej: opis, przesłanie, sposób przedstawienia, "
                "estetyka, zakończenie, epoka, główne postacie, kluczowe miejsca i trudność realizacji przez lokalny generator wideo. ID: C1, C2, C3." + k)

    def fix_ids(items):
        return _normalize_modes(items)

    data = llm.json("2_concepts", _msg(build() + _variant(nonce)), S.CONCEPTS, temperature=0.8, num_predict=3800,
                    label="całość", use_cache=nonce is None)
    items = fix_ids(list(data.get("concepts") or [])[:3])
    retries = 0
    while len(items) < 3 and retries < MAX_RETRY:
        retries += 1
        items.append(_one_concept(llm, ctx, user, interp, items, len(items), ["brakująca koncepcja"]))
        items = fix_ids(items)
    errors, warnings, sims = V.concepts(items, ctx, user)
    while errors and retries < MAX_RETRY + 2:
        retries += 1
        bad = _bad_concepts(errors) - set(keep)
        if not bad:
            break
        for i in sorted(bad):
            items[i] = _one_concept(llm, ctx, user, interp, items, i, [e for e in errors if f"[{i}]" in e or "industrial" in e])
        items = fix_ids(items)
        errors, warnings, sims = V.concepts(items, ctx, user)
    return {"concepts": items, "validation": {"errors": errors, "warnings": warnings, "retries": retries,
                                              "similarity": [{"pair": list(p), "jaccard": round(s, 3)} for p, s in sims]}}


def _bad_concepts(errors):
    out = set()
    for e in errors:
        m = re.match(r"concepts\[(\d)\]", e)
        if m:
            out.add(int(m.group(1)))
        elif "industrial" in e:
            out.update({1, 2})
    return out


def _one_concept(llm, ctx, user, interp, items, idx, errors, nonce=None):
    others = [c for j, c in enumerate(items) if j != idx]
    has_text = bool((ctx.get("lyrics") or {}).get("has_text"))
    spec = LIT.concept_spec(None, ctx, index=idx)
    mode_hint = (
        f"\nPozycja {idx + 1} ma obowiązkowo poziom dosłowności: {spec['numbered_label_pl']} "
        f"(literalism_mode='{spec['mode']}', target_literal_pct={spec['target_pct']}).\n{LIT.CONCEPT_GUIDANCE_PL}\n"
        if has_text else ""
    )
    prompt = (f"ETAP 2 — JEDNA KONCEPCJA (pozycja {idx + 1}).\n{_song(ctx, with_lines=has_text)}\n\nInterpretacja:\n{_interp_brief(interp)}\n\n"
              f"{_directions(user)}{mode_hint}\n\nPozostałe koncepcje (nowa musi się od nich wyraźnie różnić fabułą, miejscami, "
              f"sposobem pokazania tekstu i zakończeniem):\n{json.dumps(others, ensure_ascii=False)[:5000]}\n\n"
              + ("Błędy do usunięcia:\n- " + "\n- ".join(errors) if errors else "") + _variant(nonce))
    c = llm.json("2_concepts", _msg(prompt), S.CONCEPT_ONE, temperature=0.85, num_predict=1600, label=f"koncepcja {idx + 1}",
                 use_cache=nonce is None)["concept"]
    c["id"] = f"C{idx + 1}"
    if has_text:
        c["literalism_mode"] = spec["mode"]
        c["target_literal_pct"] = spec["target_pct"]
    return c


def regenerate_concept(llm, ctx, user, interp, items, idx, nonce):
    items = list(items)
    items[idx] = _one_concept(llm, ctx, user, interp, items, idx, [], nonce=nonce)
    return items


# ------------------------------------------------------------------ 3 visual bible
def _concept_text(c):
    return (f"{c.get('title_pl')} — typ {c.get('video_type')}, estetyka {c.get('aesthetic')} ({c.get('aesthetic_pl')}), epoka "
            f"{c.get('era_pl')}.\nOpis: {c.get('description_pl')}\nPrzesłanie: {c.get('message_pl')}\nTekst na ekranie: "
            f"{c.get('lyrics_presentation_pl')}\nZakończenie: {c.get('ending_pl')}\nPostacie: {', '.join(c.get('main_characters_pl') or [])}"
            f"\nMiejsca: {', '.join(c.get('key_locations_pl') or [])}")


def _framing(ctx):
    """1.0.1: composition instruction of the project format (empty for 16:9: 1.0.0 prompts and LLM cache unchanged)."""
    f = ctx.get("framing_pl") if isinstance(ctx, dict) else None
    return f"\n\n{f}" if f else ""


def _aspect(b):
    if b.get("aspect") == "custom" and b.get("custom_aspect"):
        a = f"{b['custom_aspect'][0]}:{b['custom_aspect'][1]}"
    else:
        a = b.get("aspect") or "16:9"
    return f"{a} ({b.get('width')}×{b.get('height')})"


def bible(llm, ctx, user, interp, concept, budget, locked=None, nonce=None):
    """``locked`` = {"characters": [...], "locations": [...], "props": [...]} kept verbatim."""
    locked = locked or {}
    lk_ids = {x["id"] for g in ("characters", "locations", "props") for x in locked.get(g) or []}

    spec = LIT.concept_spec(concept, ctx)
    lit_rule = LIT.stage_guidance_pl(spec, "bible")

    def build():
        lk = ""
        if lk_ids:
            lk = ("\nPoniższe elementy są ZABLOKOWANE — zwróć je bez żadnej zmiany (te same ID i treść), dodaj tylko brakujące:\n"
                  + json.dumps(locked, ensure_ascii=False)[:6000])
        return (f"ETAP 3 — VISUAL BIBLE.\nWybrana koncepcja:\n{_concept_text(concept)}\n\nInterpretacja:\n{_interp_brief(interp)}\n\n"
                f"{_directions(user)}{lit_rule}\n\nLimity budżetu: maks. {budget['max_characters']} postaci, maks. {budget['max_locations']} "
                f"lokalizacji. Format kadru jest stały: {_aspect(budget)} — nie proponuj innych proporcji obrazu. "
                "Każda postać: stałe ID CHAR_01.., wiek, twarz, budowa, włosy, ubiór, cechy charakterystyczne, "
                "osobowość, rola, angielski prompt referencyjny (pełny opis wyglądu do wygenerowania portretu referencyjnego) i "
                "co najmniej 3 niezmienne cechy (invariant_traits_en — krótkie, konkretne, np. 'short platinum hair', "
                "'red wool scarf'). Lokalizacje LOC_01..: architektura, epoka, pora dnia, pogoda, światło, kluczowe elementy, "
                "angielski prompt. Rekwizyty PROP_01... Paleta 4–6 kolorów #RRGGBB, styl zdjęć, obiektyw i faktura, symbole, "
                "reguły ciągłości po angielsku. Dopasuj wszystko do koncepcji, nie do gatunku muzyki." + _framing(ctx) + lk)

    data, errors, n = _retry_whole(llm, "3_bible", build, S.BIBLE, lambda d: V.bible(_merge_locked(d, locked), budget, lk_ids)[0],
                                   4500, nonce, temperature=0.5)
    data = _merge_locked(data, locked)
    errors, warnings = V.bible(data, budget, lk_ids)
    # fragment repair: one character / location at a time
    for e in list(errors):
        m = re.match(r"(characters|locations)\[(\d+)\]", e)
        if not m:
            continue
        group, i = m.group(1), int(m.group(2))
        item = data[group][i]
        if item.get("id") in lk_ids:
            continue
        data[group][i] = regenerate_bible_item(llm, ctx, concept, data, group, item["id"], [x for x in errors if x.startswith(f"{group}[{i}]")])
        n += 1
    errors, warnings = V.bible(data, budget, lk_ids)
    return {"data": data, "validation": {"errors": errors, "warnings": warnings, "retries": n}}


def _merge_locked(data, locked):
    data = json.loads(json.dumps(data))
    for g in ("characters", "locations", "props"):
        items = data.setdefault(g, [])
        for lk in locked.get(g) or []:
            for i, x in enumerate(items):
                if x.get("id") == lk["id"]:
                    items[i] = lk
                    break
            else:
                items.append(lk)
        items.sort(key=lambda x: x.get("id") or "")
    return data


def regenerate_bible_item(llm, ctx, concept, data, group, item_id, errors=(), nonce=None, instruction=None):
    """Regenerate one character or location; every other element stays as it is."""
    schema, key = (S.CHARACTER_ONE, "character") if group == "characters" else (S.LOCATION_ONE, "location")
    current = next((x for x in data[group] if x.get("id") == item_id), None)
    others = {g: [x for x in data.get(g) or [] if x.get("id") != item_id] for g in ("characters", "locations")}
    prompt = (f"ETAP 3 — JEDEN ELEMENT VISUAL BIBLE: {item_id}.\nKoncepcja:\n{_concept_text(concept)}\n\n"
              f"Pozostałe elementy (NIE zmieniaj ich i nie kopiuj ich wyglądu):\n{json.dumps(others, ensure_ascii=False)[:5000]}\n\n"
              f"Obecna wersja {item_id}:\n{json.dumps(current, ensure_ascii=False)}\n\n"
              + (f"Polecenie użytkownika: {instruction}\n" if instruction else "")
              + ("Błędy do usunięcia:\n- " + "\n- ".join(errors) + "\n" if errors else "")
              + f"Zwróć element z ID {item_id}. Prompty i cechy niezmienne po angielsku." + _variant(nonce))
    item = llm.json("3_bible", _msg(prompt), schema, temperature=0.6, num_predict=1200, label=item_id,
                    use_cache=nonce is None and not instruction)[key]
    item["id"] = item_id
    return item


# ------------------------------------------------------------------ 4 story and scenes
def _bible_brief(b, ids=None):
    rows = []
    for c in b.get("characters") or []:
        if ids is None or c["id"] in ids:
            rows.append(f"{c['id']} {c.get('name_pl')}: {c.get('story_role_pl')}")
    for l in b.get("locations") or []:
        if ids is None or l["id"] in ids:
            rows.append(f"{l['id']} {l.get('name_pl')}: {l.get('time_of_day_en')}, {l.get('lighting_en')}")
    for p in b.get("props") or []:
        if ids is None or p["id"] in ids:
            rows.append(f"{p['id']} {p.get('name_pl')}: {p.get('story_role_pl')}")
    return "\n".join(rows)


def _band_story(band):
    """1.0.3: instruction of the story stage when the video mixes the story with the band's performance."""
    if not band:
        return ""
    who = "; ".join(f"{m['id']} {m.get('name_pl')}" + (f" ({m.get('instrument_en')})" if m.get("instrument_en") else "")
                    for m in band.get("members") or [])
    where = {"concert": "scena koncertowa", "studio": "studio / sala prób", "mixed": "scena koncertowa i studio"}.get(band.get("venue"), "scena")
    bank = ""
    if "bank_clips" in band:
        catalog = json.dumps(band["bank_clips"][:100], ensure_ascii=False)
        bank = (f" Bank zespołu {band['bank_name']} zawiera zaakceptowane klipy w bieżącym formacie: {catalog}. "
                "Uwzględnij dostępne kadry w performance_affinity i performance_link_pl. Dobór materiału wykona planer. "
                "Zachowaj tożsamość wybranego zespołu.")
    return ("\n\nTELEDYSK ŁĄCZY FABUŁĘ Z WYSTĘPEM ZESPOŁU. Muzycy (stałe ID, ten sam wygląd w każdym ujęciu): " + who
            + f". Miejsce występu: {where}. Ile czasu ekranowego dostaje zespół, a gdzie dokładnie zaczynają się ujęcia występu, "
            "ustala program montażowy — Ty nie wpisujesz czasów ani ujęć zespołu do scen. Sceny opisują fabułę; muzycy NIE są "
            "postaciami historii (narrator piosenki to nie wokalista) — nie wpisuj ich ID do scen ani sceny koncertowej / studia "
            "jako miejsca akcji. Dla każdej sceny podaj performance_affinity: high = ujęcia zespołu dobrze "
            "pasują (np. refren, partia instrumentalna, kulminacja), low = scena wymaga ciągłości fabuły (np. kluczowy moment "
            "historii w zwrotce), medium = obojętnie; oraz performance_link_pl: jedno zdanie, jak występ łączy się z tą sceną "
            "(kontrast, komentarz, wspólny motyw, światło, rekwizyt)." + bank)


def story(llm, ctx, user, interp, concept, bible_data, locked_scenes=None, nonce=None, band=None):
    locked_scenes = locked_scenes or []
    lk = {s["id"] for s in locked_scenes}
    schema = S.STORY_BAND if band else S.STORY
    narrative_bible = ({**bible_data, "characters": [c for c in bible_data.get("characters") or [] if not c.get("performer")],
                        "locations": [l for l in bible_data.get("locations") or [] if not l.get("performance_venue")]}
                       if band else bible_data)

    spec = LIT.concept_spec(concept, ctx)
    lit_rule = LIT.stage_guidance_pl(spec, "story")

    def build():
        l = ("\nZABLOKOWANE sceny (zwróć bez zmian, z tymi samymi ID):\n" + json.dumps(locked_scenes, ensure_ascii=False)[:4000]) if lk else ""
        return (f"ETAP 4 — HISTORIA I SCENY.\n{_song(ctx)}\n\nKoncepcja:\n{_concept_text(concept)}\n\nInterpretacja:\n{_interp_brief(interp)}\n\n"
                f"Visual Bible (używaj tylko tych ID):\n{_bible_brief(narrative_bible)}\n\n{_directions(user)}{lit_rule}{_framing(ctx)}\n\n"
                "Podziel teledysk na sceny SC01, SC02, … idące w kolejności segmentów. Każdy segment muzyczny należy do sceny; "
                "scena może obejmować kilka segmentów i wiele wersów — nie rób cięcia na każdy wers. Scena może zacząć się w środku "
                "segmentu tylko na wersie poziomu anchor (start_line_id), inaczej start_line_id = null. line_ids = wersy śpiewane "
                "w scenie (wersy meaning_only możesz przypisać tylko znaczeniowo). Partie instrumentalne rozwijają historię "
                "(instrumental_role_pl). pace: calm/standard/dynamic według energii i emocji; cut_density: low/medium/high. "
                "Refren może ponownie użyć materiału wcześniejszej sceny (reuse_clips_from_scene = ID wcześniejszej sceny) — "
                "tylko gdy to ma sens dramaturgiczny. Dodaj logline i synopsis." + _band_story(band) + l)

    def check(d):
        sc = d.get("scenes") or []
        errs = V.story_structure(sc, ctx)
        for s in sc:
            if s.get("id") in lk:
                continue
            errs += V.scene(s, ctx, bible_data)
        return errs

    data = llm.json("4_story", _msg(build() + _variant(nonce)), schema, temperature=0.6, num_predict=6000, label="całość",
                    use_cache=nonce is None)
    data = _apply_locked_scenes(data, locked_scenes)
    retries = 0
    errs = V.story_structure(data.get("scenes") or [], ctx)
    while errs and retries < MAX_RETRY:
        retries += 1
        data = llm.json("4_story", _msg(build() + _feedback(data, errs)), schema, temperature=0.3, num_predict=6000,
                        label=f"poprawka struktury {retries}")
        data = _apply_locked_scenes(data, locked_scenes)
        errs = V.story_structure(data.get("scenes") or [], ctx)
    _renumber(data)
    warns = []
    _fix_line_scenes(data["scenes"], ctx, lk, warns)
    for i, s in enumerate(data["scenes"]):
        if s["id"] in lk:
            continue
        _soft_anchor(s, ctx, warns)
        e = V.scene(s, ctx, bible_data)
        k = 0
        while e and k < MAX_RETRY:
            k += 1
            retries += 1
            s = regenerate_scene(llm, ctx, user, concept, bible_data, data["scenes"], s["id"], errors=e)
            _soft_anchor(s, ctx, warns)
            e = V.scene(s, ctx, bible_data)
        data["scenes"][i] = s
    errs = check(data)
    return {"data": data, "validation": {"errors": errs, "warnings": warns, "retries": retries}}


def _fix_line_scenes(scenes, ctx, locked, warns):
    """A timed line listed in a scene whose segments do not contain it moves to the
    scene that covers its segment (P2 time decides, not the model); locked scenes
    are left as they are."""
    lines = {l["id"]: l for l in ctx["lines"]}
    for sc in scenes:
        if sc.get("id") in locked:
            continue
        own = set(sc.get("segment_ids") or [])
        keep = []
        for x in sc.get("line_ids") or []:
            ln = lines.get(x)
            if ln is None or ln["tier"] == "meaning_only" or not ln["segment_ids"] or set(ln["segment_ids"]) & own:
                keep.append(x)
                continue
            dest = next((o for o in scenes if o is not sc and o.get("id") not in locked
                         and set(o.get("segment_ids") or []) & set(ln["segment_ids"])), None)
            if dest is not None and x not in (dest.get("line_ids") or []):
                order = {l["id"]: k for k, l in enumerate(ctx["lines"])}
                dest["line_ids"] = sorted(list(dest.get("line_ids") or []) + [x], key=lambda i: order.get(i, 1 << 30))
            warns.append(f"{sc.get('id')}.line_ids: wers {x} (segment {', '.join(ln['segment_ids'])}) przeniesiony do "
                         f"{dest.get('id') if dest else '— (brak sceny z tym segmentem, usunięty)'}")
        sc["line_ids"] = keep


def _soft_anchor(scene, ctx, warns):
    """Only an aligned/manual line may move a scene start. A non-anchor start_line_id
    is dropped deterministically (the scene starts at its first segment) instead of
    asking the model again; the line stays in line_ids for its meaning."""
    sl = scene.get("start_line_id")
    if not sl:
        return
    ln = next((l for l in ctx["lines"] if l["id"] == sl), None)
    if ln is not None and ln["tier"] != "anchor":
        scene["start_line_id"] = None
        warns.append(f"{scene.get('id')}.start_line_id: wers {sl} ma poziom {ln['tier']}, nie jest kotwicą — "
                     "scena zaczyna się na granicy segmentu")


def _apply_locked_scenes(data, locked):
    for lk in locked:
        for i, s in enumerate(data.get("scenes") or []):
            if s.get("id") == lk["id"]:
                data["scenes"][i] = lk
    return data


def _renumber(data):
    """Stable scene IDs: SCnn in order; reuse references follow the renumbering."""
    mp = {}
    for i, s in enumerate(data.get("scenes") or [], 1):
        mp[s.get("id")] = f"SC{i:02d}"
    for s in data.get("scenes") or []:
        s["id"] = mp[s.get("id")]
        r = s.get("reuse_clips_from_scene")
        s["reuse_clips_from_scene"] = mp.get(r) if r else None


def regenerate_scene(llm, ctx, user, concept, bible_data, scenes, scene_id, errors=(), nonce=None, instruction=None):
    cur = next(s for s in scenes if s["id"] == scene_id)
    idx = scenes.index(cur)
    neigh = {"poprzednia": scenes[idx - 1] if idx > 0 else None, "następna": scenes[idx + 1] if idx + 1 < len(scenes) else None}
    prompt = (f"ETAP 4 — JEDNA SCENA {scene_id}.\n{_song(ctx)}\n\nKoncepcja:\n{_concept_text(concept)}\n\nVisual Bible:\n"
              f"{_bible_brief(bible_data)}\n\nSąsiednie sceny (bez zmian):\n{json.dumps(neigh, ensure_ascii=False)[:3000]}\n\n"
              f"Obecna wersja:\n{json.dumps(cur, ensure_ascii=False)}\n\nScena musi obejmować dokładnie segmenty {cur.get('segment_ids')} "
              f"(ID {scene_id}).{_framing(ctx)}\n" + (f"Polecenie użytkownika: {instruction}\n" if instruction else "")
              + ("Błędy do usunięcia:\n- " + "\n- ".join(errors) if errors else "") + _variant(nonce))
    s = llm.json("4_story", _msg(prompt), S.SCENE_ONE, temperature=0.5, num_predict=1500, label=scene_id,
                 use_cache=nonce is None and not instruction)["scene"]
    s["id"] = scene_id
    if sorted(s.get("segment_ids") or []) != sorted(cur.get("segment_ids") or []):
        s["segment_ids"] = cur.get("segment_ids")
    if s.get("reuse_clips_from_scene") and s["reuse_clips_from_scene"] not in [x["id"] for x in scenes[:idx]]:
        s["reuse_clips_from_scene"] = None
    return s


# ------------------------------------------------------------------ 5 shot plan (clip briefs)
def _scene_lines(ctx, scene, shots):
    t0 = min(s["start"] for s in shots)
    t1 = max(s["end"] for s in shots)
    rows = []
    for ln in ctx["lines"]:
        if ln["start"] is not None and t0 - 0.05 <= ln["start"] < t1:
            rows.append(f"{ln['id']} ({ln['tier']}, {ln['start']:.1f}s) {ln['text']}")
        elif ln["start"] is None and ln["id"] in (scene.get("line_ids") or []):
            rows.append(f"{ln['id']} (meaning_only) {ln['text']}")
    return "\n".join(rows) or "brak wersów (fragment instrumentalny)"


def shot_plan(llm, ctx, concept, bible_data, scene, shots, clips, nonce=None):
    own = [c for c in clips if c["scene_id"] == scene["id"]]
    if not own:
        return {"data": {"scene_id": scene["id"], "editing_character_pl": "ponowne użycie materiału sceny "
                         + str(scene.get("reuse_clips_from_scene")), "transition_in_pl": "", "emphasis_pl": "", "clips": []},
                "validation": {"errors": [], "retries": 0}}

    scene_shots = [s for s in shots if s["scene_id"] == scene["id"]]
    lines_txt = _scene_lines(ctx, scene, scene_shots)
    brief_txt = _bible_brief(
        bible_data,
        set(scene.get("character_ids") or []) | {scene.get("location_id")} | set(scene.get("prop_ids") or []),
    )
    known_chars = {c["id"] for c in bible_data.get("characters") or []}

    spec = LIT.concept_spec(concept, ctx)
    lit_rule = LIT.stage_guidance_pl(spec, "shot_plan")

    def _run_batch(batch_clips: list[dict], batch_nonce, concise: bool = False) -> tuple[dict, list[str], int]:
        b_ids = [c["id"] for c in batch_clips]
        b_rows = []
        for c in batch_clips:
            uses = [s for s in shots if s.get("clip_id") == c["id"]]
            lyric_hint = LIT.shot_lyric_prompt_hint(ctx, scene, uses)
            b_rows.append(
                f"{c['id']}: {c['duration_seconds']:g} s materiału, używany w ujęciach "
                + ", ".join(
                    f"{s['id']} ({s['start']:.1f}–{s['end']:.1f}s, źródło {s['source_in']:.1f}–{s['source_out']:.1f}s)"
                    for s in uses
                )
                + f"\n  Wersy w oknie ujęcia: {lyric_hint}"
            )
        concise_rule = (
            " Odpowiadaj bardzo zwięźle (maks. 1–2 krótkie zdania w każdym polu tekstowym) i zamknij poprawnie wszystkie cudzysłowy JSON."
            if concise else ""
        )

        ratio_hint = ""
        if spec.get("enabled") and b_ids:
            n_b = len(b_ids)
            if spec["mode"] == "literal":
                ratio_hint = (
                    f"\nWAŻNE PROPORCJE ({n_b} klipy/ów, {spec['numbered_label_pl']}): oznacz 'literal' wszystkie klipy mające "
                    "konkretne wersy w oknie czasu (chyba że okno jest czysto instrumentalne)."
                )
            else:
                tgt_lit = max(0, min(n_b, round(n_b * float(spec["target_pct"]) / 100.0)))
                if spec["mode"] == "artistic" and tgt_lit == n_b and n_b >= 2:
                    tgt_lit = 1
                tgt_int = n_b - tgt_lit
                ratio_hint = (
                    f"\nWAŻNE PROPORCJE ({n_b} klipy/ów, {spec['numbered_label_pl']}): w TEJ partii zaplanuj ok. {tgt_lit} klip(y) "
                    f"jako 'literal' (bezpośrednia wizualizacja konkretnego wersu) oraz ok. {tgt_int} klip(y) jako 'interpretive' "
                    "(metafora, symbol, wspomnienie lub nastrój — z opisem wizualnym pasującym do interpretacji, nie jako dosłowna ilustracja)."
                )

        def build():
            return (
                f"ETAP 5 — PLAN UJĘĆ SCENY {scene['id']}.\nKoncepcja: {concept.get('title_pl')} — {concept.get('description_pl')}\n\n"
                f"Scena: {json.dumps(scene, ensure_ascii=False)}\n\nWersy w scenie:\n{lines_txt}\n\n"
                f"Elementy scenografii:\n{brief_txt}{lit_rule}{ratio_hint}\n\n"
                f"Klipy do wygenerowania (czasy policzył program montażowy — nie zmieniaj ich):\n" + "\n".join(b_rows)
                + "\n\nDla każdego klipu opisz jeden ciągły moment akcji (moment_pl), visual_description (co dokładnie widać w kadrze), "
                  "interpretation_type ('literal' tylko gdy obraz bezpośrednio realizuje wers z tego okna, inaczej 'interpretive'), "
                  "lyric_line_ids (WSZYSTKIE ID powiązanych wersów z podanego okna użycia tego klipu), "
                  "interpretation_reason (krótko: dlaczego literal albo interpretive; przy literal nie używaj słów 'metafora/symbolika'), "
                  "plan (shot_type) i ruch kamery. Klipy kolejno się przeplatają, więc niech różnią się planem lub kątem. "
                  "Opisz charakter montażu sceny, wejście i akcent. "
                  f"Zwróć dokładnie klipy: {', '.join(b_ids)}.{concise_rule}" + _framing(ctx)
            )

        def check(d):
            got = [c.get("clip_id") for c in d.get("clips") or []]
            errs = []
            if sorted(got) != sorted(b_ids):
                errs.append(f"clips: oczekiwane dokładnie {b_ids}, jest {got}")
            known_lines = {ln["id"] for ln in ctx.get("lines") or []}
            for c in d.get("clips") or []:
                bad = [x for x in c.get("character_ids") or [] if x not in known_chars]
                if bad:
                    errs.append(f"{c.get('clip_id')}.character_ids: nieznane {bad}")
                if c.get("lyric_line_ids"):
                    c["lyric_line_ids"] = V.expand_line_ranges(c["lyric_line_ids"], known_lines)
                    c["lyric_line_ids"] = [x for x in c["lyric_line_ids"] if x in known_lines]
            return errs

        num_pred = max(900, 520 + 360 * len(b_ids)) + (400 if concise else 0)
        try:
            data, errors, n = _retry_whole(
                llm, "5_shot_plan", build, S.SHOT_PLAN, check, num_pred, batch_nonce,
                temperature=0.35 if concise else 0.6,
            )
            data["clips"] = [c for c in data.get("clips") or [] if c.get("clip_id") in b_ids]
            return data, errors, n
        except LLMError as exc:
            # 1.0.13 §8A: On invalid/unterminated JSON, split multi-clip batches recursively and preserve valid halves;
            # on a single clip, retry once with concise instructions & larger token budget instead of aborting the whole scene.
            from src import logging_hub as LH
            if len(batch_clips) > 1:
                mid = max(1, len(batch_clips) // 2)
                LH.log(
                    "director.shot_plan",
                    "WARNING",
                    f"5_shot_plan ({scene['id']}): błąd JSON dla partii {b_ids} ({exc}); dzielę na dwie mniejsze porcje "
                    f"({[c['id'] for c in batch_clips[:mid]]} + {[c['id'] for c in batch_clips[mid:]]}).",
                )
                d1, e1, n1 = _run_batch(batch_clips[:mid], f"{batch_nonce or 'split'}_a", concise=True)
                d2, e2, n2 = _run_batch(batch_clips[mid:], f"{batch_nonce or 'split'}_b", concise=True)
                merged = {
                    "scene_id": scene["id"],
                    "editing_character_pl": d1.get("editing_character_pl") or d2.get("editing_character_pl") or "",
                    "transition_in_pl": d1.get("transition_in_pl") or d2.get("transition_in_pl") or "",
                    "emphasis_pl": d1.get("emphasis_pl") or d2.get("emphasis_pl") or "",
                    "clips": list(d1.get("clips") or []) + list(d2.get("clips") or []),
                }
                return merged, e1 + e2, n1 + n2 + 1
            if not concise:
                LH.log(
                    "director.shot_plan",
                    "WARNING",
                    f"5_shot_plan ({scene['id']}): ponowienie pojedynczego klipu {b_ids} w trybie zwięzłym po błędzie JSON ({exc}).",
                )
                d1, e1, n1 = _run_batch(batch_clips, f"{batch_nonce or 'single'}_retry", concise=True)
                return d1, e1, n1 + 1
            raise

    ids = [c["id"] for c in own]
    data, errors, n = _run_batch(own, nonce, concise=False)
    data["scene_id"] = scene["id"]
    data["clips"] = [c for c in data.get("clips") or [] if c.get("clip_id") in ids]
    return {"data": data, "validation": {"errors": errors, "retries": n}}


# ------------------------------------------------------------------ 6 per-clip prompts
def _bible_detail(b, char_ids, loc_id, prop_ids):
    out = {"characters": [{k: c.get(k) for k in ("id", "reference_prompt_en", "invariant_traits_en", "wardrobe_en", "hair_en")}
                          for c in b.get("characters") or [] if c["id"] in char_ids],
           "location": next(({k: l.get(k) for k in ("id", "reference_prompt_en", "time_of_day_en", "lighting_en", "weather_en", "key_elements_en")}
                             for l in b.get("locations") or [] if l["id"] == loc_id), None),
           "props": [{k: p.get(k) for k in ("id", "description_en")} for p in b.get("props") or [] if p["id"] in prop_ids],
           "palette": [p.get("hex") + " " + (p.get("usage_pl") or "") for p in b.get("color_palette") or []],
           "cinematography_en": b.get("cinematography_en"), "lens_and_texture_en": b.get("lens_and_texture_en"),
           "continuity_rules_en": b.get("continuity_rules_en")}
    return json.dumps(out, ensure_ascii=False)


PROMPT_RULES = (
    "Zasady promptów: image_prompt_en opisuje WYŁĄCZNIE pierwszą klatkę (kompozycja, postać z niezmiennymi cechami, miejsce, "
    "światło, kolor, styl) — bez ruchu, bez słów 'then', 'pans', 'starts to'. video_prompt_en opisuje WYŁĄCZNIE ruch w czasie "
    "(ruch postaci, ruch kamery, zmiana światła) w jednym ciągłym ujęciu, bez cięć, bez zmiany scenografii, bez wielu kolejnych "
    "zdarzeń — klip trwa tylko kilka sekund. Każda postać w image_prompt_en musi mieć swoje niezmienne cechy (invariant traits) "
    "dosłownie. negative_prompt_en: typowe artefakty (extra fingers, deformed face, text, watermark, flicker…). Nie dodawaj "
    "napisów ani tekstu piosenki do obrazu — jeżeli koncepcja przewiduje napisy, dodaje je montaż, a prompt opisuje tylko wolne miejsce w kadrze (np. 'empty wall space for a caption'). description_pl to krótki polski opis klipu dla montażysty. "
    "action_start_en i action_end_en to krótkie angielskie zdania opisujące stan akcji w pierwszej i ostatniej "
    "klatce klipu (NIE czas ani numer klatki). camera_movement musi zgadzać się z ruchem kamery opisanym w video_prompt_en "
    "(np. 'static' = kamera nieruchoma, bez dolly/pan/zoom w opisie). character_presence: dla każdej postaci z character_ids "
    "podaj, jak jest widoczna — physical (osoba w kadrze), shadow (tylko cień), reflection (odbicie), photo (fotografia), "
    "drawing (rysunek/obraz), silhouette (sylwetka bez rysów) — oraz face_visible (czy twarz jest widoczna; false przy widoku "
    "od tyłu, cieniu, sylwetce). Postać obecna tylko jako cień/odbicie/zdjęcie/rysunek nadal jest w character_ids. "
    "material: 'generated' dla zwykłego kadru; black_screen / solid_color / title_card tylko dla czarnego ekranu, jednolitego "
    "koloru lub prostej planszy — takie klipy powstają proceduralnie, bez modelu AI, i nie mają postaci."
)


def clip_prompts(llm, ctx, concept, bible_data, scene, plan, clips, nonce=None):
    brief = {c["clip_id"]: c for c in plan["data"].get("clips") or []}
    own = [c for c in clips if c["scene_id"] == scene["id"]]
    out, errors_all, warn_all, retries = {}, {}, {}, 0
    chunks = [own[i:i + 4] for i in range(0, len(own), 4)]
    for chunk in chunks:
        ids = [c["id"] for c in chunk]
        try:
            data = llm.json("6_prompts", _msg(_prompt_request(ctx, concept, bible_data, scene, plan, chunk, brief) + _variant(nonce)),
                            S.CLIP_PROMPTS, temperature=0.5, num_predict=900 * len(chunk), label=",".join(ids), use_cache=nonce is None)
        except LLMError:
            data = {}  # truncated / invalid chunk: every clip of it is regenerated on its own below
        got = {c.get("clip_id"): c for c in data.get("clips") or [] if c.get("clip_id") in ids}
        for cid in ids:
            c = got.get(cid)
            e, w = (["brak klipu w odpowiedzi"], []) if c is None else V.clip_prompt(c, scene, bible_data)
            k = 0
            while e and k < MAX_RETRY:
                k += 1
                retries += 1
                try:
                    c = regenerate_clip(llm, ctx, concept, bible_data, scene, plan, next(x for x in chunk if x["id"] == cid), brief,
                                        prev=c, errors=e, attempt=k)
                except LLMError as ex:
                    e, w = [f"niepoprawna odpowiedź modelu: {ex}"], []
                    continue
                e, w = V.clip_prompt(c, scene, bible_data)
            if c is not None:
                out[cid] = c
            if e:
                errors_all[cid] = e
            if w:
                warn_all[cid] = w
    return {"clips": out, "validation": {"errors": errors_all, "warnings": warn_all, "retries": retries}}


def _prompt_request(ctx, concept, bible_data, scene, plan, chunk, brief, extra=""):
    chars = set(scene.get("character_ids") or [])
    props = set(scene.get("prop_ids") or [])
    spec = LIT.concept_spec(concept, ctx)
    lit_rule = LIT.stage_guidance_pl(spec, "prompts")
    rows = []
    for c in chunk:
        b = brief.get(c["id"]) or {}
        chars |= set(b.get("character_ids") or [])
        props |= set(b.get("prop_ids") or [])
        payload = dict(b)
        for k in ("interpretation_type", "lyric_line_ids", "lyric_excerpt", "visual_description", "interpretation_reason"):
            if c.get(k) is not None and k not in payload:
                payload[k] = c.get(k)
        rows.append(f"{c['id']} ({c['duration_seconds']:g} s): " + json.dumps(payload, ensure_ascii=False))
    return (f"ETAP 6 — PROMPTY KLIPÓW sceny {scene['id']}.\nKoncepcja: {concept.get('title_pl')}, estetyka {concept.get('aesthetic')} "
            f"({concept.get('aesthetic_pl')}).\nScena: {scene.get('title_pl')} — {scene.get('action_pl')} Emocja: {scene.get('emotion_pl')}. "
            f"Lokalizacja: {scene.get('location_id')}.\nCharakter montażu: {plan['data'].get('editing_character_pl')}{lit_rule}\n\n"
            f"Visual Bible (dosłowne cechy):\n{_bible_detail(bible_data, chars, scene.get('location_id'), props)}\n\n"
            f"Klipy (plan ujęć):\n" + "\n".join(rows) + f"\n\n{PROMPT_RULES}{_framing(ctx)}\nZwróć klipy: {', '.join(c['id'] for c in chunk)}." + extra)


def regenerate_clip(llm, ctx, concept, bible_data, scene, plan, clip, brief, prev=None, errors=(), nonce=None, instruction=None,
                    attempt=None):
    extra = f"\n(Poprawka nr {attempt}.)" if attempt else ""
    if prev:
        extra += "\n\nPoprzednia wersja tego klipu:\n" + json.dumps(prev, ensure_ascii=False)[:3000]
    if instruction:
        extra += f"\nPolecenie użytkownika: {instruction}"
    if errors:
        extra += "\nBłędy do usunięcia:\n- " + "\n- ".join(errors)
    data = llm.json("6_prompts", _msg(_prompt_request(ctx, concept, bible_data, scene, plan, [clip], brief, extra) + _variant(nonce)),
                    S.CLIP_PROMPTS, temperature=0.4 if errors else 0.7, num_predict=1100, label=clip["id"],
                    use_cache=nonce is None and not instruction)
    items = data.get("clips") or []
    c = next((x for x in items if x.get("clip_id") == clip["id"]), items[0] if items else None)
    if c is not None:
        c["clip_id"] = clip["id"]
    return c


# ------------------------------------------------------------------ 7 consistency
def consistency(llm, bible_data, prompts):
    rows = []
    for cid in sorted(prompts):
        p = prompts[cid] or {}
        rows.append(f"{cid} [{','.join(p.get('character_ids') or [])} @ {p.get('location_id')}] światło: {p.get('lighting_en')} | "
                    f"obraz: {(p.get('image_prompt_en') or '')[:260]}")
    traits = {c["id"]: c.get("invariant_traits_en") for c in bible_data.get("characters") or []}
    locs = {l["id"]: f"{l.get('time_of_day_en')}, {l.get('weather_en')}, {l.get('lighting_en')}" for l in bible_data.get("locations") or []}
    issues = []
    for i in range(0, len(rows), 25):
        prompt = ("ETAP 7 — KONTROLA SPÓJNOŚCI. Sprawdź sprzeczności wizualne między klipami a Visual Bible: zmiana wyglądu "
                  "postaci (brak lub inna niezmienna cecha), inna pora dnia lub pogoda niż lokalizacja, rekwizyt pojawiający się "
                  "bez sensu, sprzeczne kolory. Zgłaszaj tylko realne problemy, z polem, którego dotyczą.\n\n"
                  f"Niezmienne cechy postaci: {json.dumps(traits, ensure_ascii=False)}\nLokalizacje: {json.dumps(locs, ensure_ascii=False)}\n\n"
                  "Klipy:\n" + "\n".join(rows[i:i + 25]))
        data = llm.json("7_consistency", _msg(prompt), S.CONSISTENCY, temperature=0.2, num_predict=1500, label=f"klipy {i + 1}–{i + 25}")
        issues += [x for x in data.get("issues") or [] if x.get("clip_id") in prompts]
    return issues


# ------------------------------------------------------------------ 1.0.3 band performance
def band(llm, ctx, user, concept, bible_data, lineup, budget, nonce=None):
    """Looks of the musicians (line-up fixed by the music analysis), the concert stage, the studio and the performance
    lighting — in the aesthetics of the whole video."""
    rows = _lineup_rows(lineup)
    prompt = (f"ETAP 3b — ZESPÓŁ W VISUAL BIBLE.\n{_song(ctx, with_lines=False)}\n\n{_band_style(concept, bible_data)}\n\n"
              f"{_directions(user)}\n\n"
              f"Skład wykonawców wynika z analizy muzyki i jest STAŁY (nie dodawaj ani nie usuwaj muzyków, nie zmieniaj ról ani "
              f"instrumentów):\n{rows}\n\nDla każdego muzyka (to samo id i role): charakterystyczna twarz, sylwetka, włosy, ubiór, "
              "cechy szczególne, angielski prompt referencyjny (portret z instrumentem) i co najmniej 3 krótkie niezmienne cechy "
              "(invariant_traits_en) — muzycy muszą się wyraźnie od siebie różnić i wyglądać tak samo na koncercie i w studiu. "
              "concert_stage: scena koncertowa; studio: studio nagraniowe lub sala prób — obie jako lokalizacje bez ludzi, z "
              "angielskim promptem. performance_lighting_en i performance_style_en: oświetlenie i styl występu po angielsku; "
              "band_link_pl: jak występ łączy się z historią koncepcji.\n\n" + BAND_RULES + _framing(ctx))
    return llm.json("3b_band", _msg(prompt + _variant(nonce)), S.BAND, temperature=0.6, num_predict=3500, label="zespół",
                    use_cache=nonce is None)


# 1.0.5: the band is defined independently of the story
BAND_RULES = (
    "ZASADY ZESPOŁU (obowiązkowe):\n"
    "- Muzycy to prawdziwi wykonawcy utworu, NIE postacie fabularne. Nie utożsamiaj narratora piosenki ani żadnej postaci "
    "historii z wokalistą ani z innym muzykiem — muzycy mają własny, inny wygląd.\n"
    "- Każdy muzyk jest WIDOCZNY na scenie i w studiu (nigdy 'niewidoczny', 'tylko głos', 'poza kadrem').\n"
    "- Każdy muzyk ma swój instrument w prompcie referencyjnym: gitarzysta gitarę, basista gitarę basową, perkusista perkusję, "
    "klawiszowiec klawisze; wokalista śpiewa przy mikrofonie.\n"
    "- concert_stage to rzeczywista scena koncertowa (estrada, wzmacniacze, kolumny, oświetlenie sceniczne, podest perkusji) — "
    "NIE miejsce z fabuły, nie krajobraz, bez ludzi.\n"
    "- studio to rzeczywiste studio nagraniowe / sala prób (mikrofony, panele akustyczne, konsola, słuchawki) — NIE miejsce z "
    "fabuły, nie widok abstrakcyjny, bez ludzi i bez dłoni.\n"
    "- Opisy concert_stage i studio (reference_prompt_en, key_elements_en, lighting_en) opisują PUSTE miejsce: nie wymieniaj "
    "w nich muzyków, wykonawców, publiczności ani ich skóry i ubrań — muzycy mają własne referencje.\n"
    "- Estetyka (paleta, światło, faktura obrazu) może nawiązywać do teledysku, ale nie przenoś do zespołu osób ani miejsc historii.")


def _lineup_rows(lineup):
    return "\n".join(f"{m['id']} role={m['role']} ({m['role_pl']})" + (f", instrument: {m['instrument_en']}" if m.get("instrument_en") else "")
                     + (", śpiewa" if m.get("sings") else "") + (f", głos: {m['gender']}" if m.get("gender") else "") for m in lineup)


def _band_style(concept, bible_data):
    """Only the look of the video (no story characters or places — the band must not borrow them)."""
    c = concept or {}
    style = {k: bible_data.get(k) for k in ("cinematography_en", "lens_and_texture_en", "color_palette", "continuity_rules_en")}
    return (f"Teledysk: {c.get('title_pl')} — estetyka {c.get('aesthetic')} ({c.get('aesthetic_pl')}), epoka {c.get('era_pl')}.\n"
            f"Styl obrazu teledysku (zachowaj spójność):\n{json.dumps(style, ensure_ascii=False)[:2500]}")


def band_item(llm, ctx, concept, bible_data, item, kind, errors, nonce=None):
    """1.0.5: regenerate ONE band definition (a musician, the concert stage or the studio) that failed the check; everything
    else stays. Returns the raw model answer (member / venue dict) or None."""
    from src.director import bandcheck as BC
    s = BC.sections(bible_data)
    avoid = {"story_characters": [{k: c.get(k) for k in ("id", "reference_prompt_en")} for c in s["story_characters"]],
             "story_locations": [{k: l.get(k) for k in ("id", "reference_prompt_en")} for l in s["story_locations"]],
             "other_musicians": [{k: m.get(k) for k in ("id", "band_role", "reference_prompt_en")} for m in s["musicians"]
                                 if m.get("id") != item.get("id")]}
    what = {"member": f"muzyka {item.get('id')} (rola {item.get('band_role')}, instrument {item.get('instrument_en')})",
            "concert": "sceny koncertowej (concert_stage)", "studio": "studia nagraniowego (studio)"}[kind]
    prompt = (f"ETAP 3b — POPRAWA JEDNEJ DEFINICJI ZESPOŁU: {what}.\n{_band_style(concept, bible_data)}\n\n"
              f"Obecna wersja (błędna):\n{json.dumps(item, ensure_ascii=False)[:2500]}\n\nBłędy do usunięcia:\n- "
              + "\n- ".join(errors) + "\n\nNIE kopiuj wyglądu ani miejsc z poniższych elementów:\n"
              + json.dumps(avoid, ensure_ascii=False)[:3500] + "\n\n" + BAND_RULES
              + "\nZwróć tylko ten jeden element; prompty i cechy po angielsku." + _framing(ctx) + _variant(nonce))
    schema = S.BAND_MEMBER if kind == "member" else S.VENUE
    try:
        return llm.json("3b_band_fix", _msg(prompt), schema, temperature=0.6, num_predict=1200,
                        label=f"zespół {item.get('id')}", use_cache=nonce is None)
    except LLMError:
        return None


def performance_prompts(llm, ctx, concept, bible_data, clips):
    """Prompts of the performance clips. The deterministic template (framing, musicians with their invariant traits,
    venue, vocal_mode) is the base; the model may rewrite it in the video's style. An invalid answer keeps the template.
    1.0.6: clips are grouped by ``shot_kind`` so concert and studio venues are NEVER mixed in one LLM batch."""
    from src.director import bandcheck as BC
    from src.director import performance as PERF
    out, errors_all, warn_all, sources, retries = {}, {}, {}, {}, 0
    by_kind = {}
    for c in clips:
        by_kind.setdefault(c["shot_kind"], []).append(c)
    batches = []
    for kind, group in by_kind.items():
        for i in range(0, len(group), 4):
            batches.append((kind, group[i:i + 4]))
    for kind, chunk in batches:
        base = {c["id"]: PERF.template_prompt(c, bible_data) for c in chunk}
        venue_loc = PERF.venue_location(bible_data, kind) or {}
        venue_id = venue_loc.get("id")
        rows = []
        for c in chunk:
            mus = c.get("music") or {}
            vmode = c.get("vocal_mode") or "no_vocals"
            lines = [ln["text"] for ln in ctx.get("lines") or [] if ln["id"] in (mus.get("line_ids") or [])][:2]
            voc_desc = (f"vocal_mode={vmode}, śpiewane: „{' / '.join(lines)}”"
                        if vmode in ("singing", "spoken", "whispered") and lines
                        else f"vocal_mode={vmode} (BEZ ŚPIEWU — usta zamknięte, brak ruchu ust)")
            rows.append(f"{c['id']} [{PERF.KIND_PL[c['shot_kind']]}, miejsce: {venue_id}, plan: {PERF.FRAMING_PL.get(c['framing'])}, "
                        f"muzyka: segment {mus.get('segment_id')} ({mus.get('segment_type')}), energia {mus.get('energy')}, {voc_desc}]\nSzablon: "
                        + json.dumps({k: base[c["id"]][k] for k in ("image_prompt_en", "video_prompt_en", "camera_movement", "shot_type",
                                                                   "character_ids", "location_id", "vocal_mode")}, ensure_ascii=False))
        prompt = (f"ETAP 6b — PROMPTY UJĘĆ ZESPOŁU ({PERF.KIND_PL[kind]}, lokalizacja {venue_id}).\n"
                  f"Koncepcja: {concept.get('title_pl')}, estetyka {concept.get('aesthetic')} "
                  f"({concept.get('aesthetic_pl')}).\nVisual Bible zespołu:\n"
                  f"{_bible_detail(bible_data, {x for c in chunk for x in c.get('member_ids') or []}, venue_id, set())}\n"
                  f"Oświetlenie występu: {((bible_data.get('band') or {}).get('performance_lighting_en')) or '—'}\n"
                  + _instruments_brief(bible_data, {x for c in chunk for x in c.get('member_ids') or []}) + "\n\n"
                  "Popraw szablony tak, by pasowały do estetyki teledysku i muzyki w tym miejscu, ale:\n"
                  "- NIE zmieniaj planu (shot_type), ruchu kamery (camera_movement), muzyków (character_ids) ani miejsca (location_id).\n"
                  f"- Wszystkie klipy w tej partii odbywają się wyłącznie w {PERF.KIND_PL[kind]} ({venue_id}) — NIE mieszaj koncertu ze studiem.\n"
                  "- NIE przenoś elementów fabularnych ani pogody z fabuły (deszcz, jezioro, las, śnieg) do wnętrza studia ani sceny.\n"
                  "- Dla vocal_mode=no_vocals lub unknown wokalista NIE śpiewa (usta zamknięte, bez ruchu ust, jawnie 'no singing, lips closed, no lip movement').\n"
                  "- Każdy muzyk w kadrze musi mieć dosłownie swoje niezmienne cechy i swój instrument; muzyk jest zawsze widoczny; nie dodawaj postaci ani miejsc z fabuły.\n"
                  "- Nie opisuj dokładnego ruchu ust zsynchronizowanego ze słowami.\n"
                  f"{PROMPT_RULES}{_framing(ctx)}\n\n" + "\n".join(rows) + f"\nZwróć klipy: {', '.join(base)}.")
        try:
            data = llm.json("6b_band_prompts", _msg(prompt), S.CLIP_PROMPTS, temperature=0.5, num_predict=900 * len(chunk),
                            label=",".join(base))
        except LLMError:
            data = {}
        got = {c.get("clip_id"): c for c in data.get("clips") or [] if c.get("clip_id") in base}
        for c in chunk:
            t = base[c["id"]]
            g = got.get(c["id"])
            if g:
                g = {**t, **{k: g.get(k) for k in ("description_pl", "image_prompt_en", "video_prompt_en", "negative_prompt_en",
                                                    "camera_position_en", "character_motion_en", "lighting_en", "color_en",
                                                    "action_start_en", "action_end_en") if g.get(k)}, "source": "llm"}
                e, w = V.clip_prompt(g, None, bible_data)
                e += BC.check_prompt(g, bible_data, c["shot_kind"])  # 1.0.5 + 1.0.6: references, venue, vocal_mode, weather
                if not e:
                    out[c["id"]], sources[c["id"]] = g, "llm"
                    if w:
                        warn_all[c["id"]] = w
                    continue
                retries += 1
            e, w = V.clip_prompt(t, None, bible_data)
            e += BC.check_prompt(t, bible_data, c["shot_kind"])
            out[c["id"]], sources[c["id"]] = t, "template"
            if e:
                errors_all[c["id"]] = e
            if w:
                warn_all[c["id"]] = w
    return {"clips": out, "validation": {"errors": errors_all, "warnings": warn_all, "retries": retries}, "sources": sources}


def _instruments_brief(bible_data, member_ids):
    ins = [i for i in ((bible_data or {}).get("band") or {}).get("instruments") or [] if i.get("member_id") in member_ids]
    return ("Instrumenty: " + "; ".join(f"{i['member_id']}: {i.get('description_en')}" for i in ins)) if ins else ""
