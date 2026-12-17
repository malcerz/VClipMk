"""Qwen3.5 as translator / visual-direction assistant.

Measured analysis values are passed as read-only facts. The model output is
stored separately (``translations_pl``, ``creative_suggestions``) and never
overwrites BPM, beats, segment bounds or Music Flamingo results. Numbers in
the model output are checked against the facts.
"""
import hashlib
import json
import re
import time

from src.gpu.monitor import ResourceSampler, global_vram, wait_vram_release
from src.llm.ollama_runtime import MODEL, OllamaRuntime

PROMPT_VERSION = 4
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
TRACK_FIELDS = ("genre", "mood", "instruments", "vocals", "production", "dynamics", "summary")
SEGMENT_FIELDS = ("mood", "vocals", "instruments", "intensity", "description")

SYSTEM = (
    "Jesteś tłumaczem tekstów o muzyce oraz asystentem reżysera teledysków. Otrzymujesz wyniki analizy audio "
    "jako DANE TYLKO DO ODCZYTU. Zasady: (1) Tłumacz wiernie z angielskiego na naturalny polski, bez dodawania "
    "ani usuwania treści. (2) Nie zmieniaj żadnych liczb: BPM, czasów, liczby beatów, taktów ani granic segmentów. "
    "Jeśli podajesz BPM, używaj wyłącznie wartości z danych. (3) Nie wymyślaj instrumentów, gatunku, wokalu ani "
    "nastroju, których nie ma w danych. (4) Sugestie wizualne są kreatywną propozycją opartą na danych, nie wynikiem "
    "analizy. (5) Kolory podawaj jako HEX w formacie #RRGGBB. Terminologia: distorted guitar = przesterowana gitara; "
    "overdriven = przesterowany; shouted vocals = wykrzykiwany wokal; driving rhythm = napędzający rytm; "
    "palm-muted = tłumione dłonią; snare = werbel; hi-hat = hi-hat; kick drum = stopa; bassline = linia basu; "
    "lo-fi = lo-fi; raw production = surowa produkcja; verse = zwrotka; chorus = refren; bridge = mostek; "
    "intro = wstęp; outro = zakończenie; breakdown = breakdown; forceful = mocny, dosadny; defiance = bunt, przekora; "
    "double-kick = podwójna stopa; cymbal crash = uderzenie w talerz crash; riff = riff; wall of sound = ściana dźwięku; "
    "time signature = metrum; 4/4 = metrum 4/4; F major = F-dur; A minor = a-moll (tonacje durowe: X-dur, molowe: x-moll); "
    "stereo field = panorama stereo; panned = rozmieszczony w panoramie; timbre = barwa; grit = chropowatość. "
    "Nie zostawiaj angielskich słów w polskim tekście (poza nazwami gatunków, np. Hardcore Punk) i nie twórz kalek językowych."
)


def _str(desc):
    return {"type": "string", "description": desc}


def _bilingual(name):
    return {f"{name}_pl": _str(f"{name} po polsku"), f"{name}_en": _str(f"{name} in English")}


SHOT = {"type": "object", "properties": {"min": {"type": "number"}, "max": {"type": "number"}},
        "required": ["min", "max"]}

TRACK_TRANSLATION_SCHEMA = {
    "type": "object",
    "properties": {"translation_pl": {"type": "object", "properties": {f: _str(f) for f in TRACK_FIELDS},
                                      "required": list(TRACK_FIELDS)}},
    "required": ["translation_pl"],
}
TRACK_SCHEMA = {
    "type": "object",
    "properties": {
        **_bilingual("track_character"),
        **_bilingual("aesthetic"),
        "palette": {"type": "array", "minItems": 4, "maxItems": 6, "items": {
            "type": "object", "properties": {"hex": _str("#RRGGBB"), "name_pl": _str("nazwa"), "name_en": _str("name"),
                                             "role_pl": _str("rola koloru w obrazie: jedno krótkie zdanie po polsku, do 15 słów, bez tekstu angielskiego")},
            "required": ["hex", "name_pl", "name_en", "role_pl"]}},
        **_bilingual("editing_pace"),
        "shot_length_seconds": SHOT,
        **_bilingual("lighting"),
        **_bilingual("camera_movement"),
    },
    "required": ["track_character_pl", "track_character_en", "aesthetic_pl", "aesthetic_en",
                 "palette", "editing_pace_pl", "editing_pace_en", "shot_length_seconds", "lighting_pl", "lighting_en",
                 "camera_movement_pl", "camera_movement_en"],
}


def segment_schema(with_translation):
    props = {**_bilingual("mood_label"), **_bilingual("visual"),
             "palette": {"type": "array", "minItems": 3, "maxItems": 3, "items": _str("#RRGGBB")},
             "shot_length_seconds": SHOT, **_bilingual("camera"), **_bilingual("lighting")}
    req = ["mood_label_pl", "mood_label_en", "visual_pl", "visual_en", "palette", "shot_length_seconds",
           "camera_pl", "camera_en", "lighting_pl", "lighting_en"]
    if with_translation:
        props["translation_pl"] = {"type": "object", "properties": {f: _str(f) for f in with_translation},
                                   "required": list(with_translation)}
        req.insert(0, "translation_pl")
    return {"type": "object", "properties": props, "required": req}


def _numbers_bpm(text):
    return [float(x.replace(",", ".")) for x in re.findall(r"(\d+(?:[.,]\d+)?)\s*BPM", text or "", re.I)]


def _walk_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _walk_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_strings(v)


def check_output(out, allowed_bpm, source_texts=None, creative=True):
    issues = []
    # A tempo stated by Music Flamingo may be translated faithfully (the
    # pipeline flags it separately as a model claim); anywhere else Qwen may
    # only use measured BPM values.
    source_bpm = [n for t in (source_texts or {}).values() for n in _numbers_bpm(t)]
    checks = [({k: v for k, v in out.items() if k != "translation_pl"}, list(allowed_bpm)),
              (out.get("translation_pl") or {}, list(allowed_bpm) + source_bpm)]
    for part, allowed in checks:
        for s in _walk_strings(part):
            for n in _numbers_bpm(s):
                if not any(abs(n - b) <= 1.0 for b in allowed if b):
                    issues.append(f"BPM {n} nie występuje w danych")
    pal = out.get("palette") or [] if creative else []
    for p in pal:
        hx = p.get("hex") if isinstance(p, dict) else p
        if not HEX.match(str(hx or "")):
            issues.append(f"nieprawidłowy HEX: {hx}")
    shot = out.get("shot_length_seconds") or {}
    try:
        if creative and not (0.2 <= float(shot["min"]) <= float(shot["max"]) <= 60):
            issues.append(f"nieprawidłowa długość ujęć: {shot}")
    except Exception:
        issues.append("brak długości ujęć")
    for key, en in (source_texts or {}).items():
        pl = (out.get("translation_pl") or {}).get(key, "")
        if not pl.strip():
            issues.append(f"brak tłumaczenia: {key}")
            continue
        if len(pl) < 0.6 * len(en):
            issues.append(f"tłumaczenie {key}: skrócone ({len(pl)}/{len(en)} znaków)")
        if len(re.findall(r"[.!?](\s|$)", pl.strip() + " ")) < len(re.findall(r"[.!?](\s|$)", en.strip() + " ")) - 1:
            issues.append(f"tłumaczenie {key}: brak zdań")
        for num in re.findall(r"\d+", en):
            # "late-1980s" is correctly translated as "lat 80."; accept the decade form.
            decade = re.fullmatch(r"(1[0-9]|20)([0-9]0)", num)
            if num not in pl and not (decade and re.search(rf"(?<!\d){decade.group(2)}(?!\d)", pl)):
                issues.append(f"tłumaczenie {key}: brak liczby {num}")
    return issues


def _ask(rt, user_payload, schema, instruction, allowed_bpm, source_texts, log, creative=True, num_predict=3072,
         cancelled=None):
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": instruction + "\n\nDANE (tylko do odczytu):\n" +
                 json.dumps(user_payload, ensure_ascii=False, indent=1)}]
    attempts = []
    best = None
    for temperature in (0.3, 0.2, 0.5):
        r = rt.chat(messages, schema=schema, temperature=temperature, num_predict=num_predict, cancelled=cancelled)
        content = r.get("message", {}).get("content", "")
        try:
            out = json.loads(content)
            issues = check_output(out, allowed_bpm, source_texts, creative)
        except json.JSONDecodeError as e:
            out, issues = None, [f"JSON: {e}"]
        attempts.append({"temperature": temperature, "issues": issues, "eval_count": r.get("eval_count"),
                         "eval_seconds": (r.get("eval_duration") or 0) / 1e9,
                         "prompt_tokens": r.get("prompt_eval_count"), "wall_seconds": round(r["_wall_seconds"], 3),
                         "load_seconds": (r.get("load_duration") or 0) / 1e9})
        if log:
            log(f"Qwen: próba T={temperature}, {r.get('eval_count')} tokenów, problemy: {len(issues)}")
        if out is not None and not issues:
            return out, attempts, "valid"
        if out is not None and (best is None or len(issues) < best[1]):
            best = (out, len(issues))
    best = best[0] if best else None
    return best, attempts, "invalid" if best is None else "valid_with_issues"


def track_facts(result_facts, segments):
    return {**result_facts, "segments": [
        {"id": s["id"], "type": s["type"], "start_s": s["start"], "end_s": s["end"],
         "energy_mean_relative": s["energy_mean_relative"], "intensity_trend": s["intensity_trend"],
         "local_bpm": s["local_bpm"]} for s in segments]}


def cache_key(payload):
    return hashlib.sha256(json.dumps([PROMPT_VERSION, MODEL, payload], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]


def run(facts, track_en, segments, segment_en, cache_get=None, cache_put=None, cancelled=lambda: False,
        log=None, only_segments=None):
    """Return (translations_pl, creative_suggestions, report).
    ``facts``: measured track values; ``track_en``: MF whole-track answers;
    ``segments``: measured segment stats; ``segment_en``: {id: MF answers}."""
    rt = OllamaRuntime()
    report = {"model": MODEL, "runtime": f"Ollama (wspólny serwer {rt.base})", "calls": [], "cache_hits": 0}
    baseline = global_vram()
    report["global_vram_before_bytes"] = baseline["used_bytes"] if baseline else None
    translations = {"model": MODEL, "track": {}, "segments": {},
                    "note": "Tłumaczenie maszynowe wyników Music Flamingo; oryginał EN pozostaje źródłem."}
    creative = {"model": MODEL, "status": "unavailable", "track": None, "segments": {},
                "disclaimer_pl": "Sugestie kreatywne modelu językowego, nie wynik analizy audio.",
                "disclaimer_en": "Creative suggestions from a language model, not audio-analysis results."}
    allowed_bpm = [facts.get("bpm_median_interval"), facts.get("bpm_beat_this")] + [s.get("local_bpm") for s in segments]
    sampler = None
    started = time.perf_counter()
    try:
        jobs = []
        if only_segments is None:
            jobs.append(("track_translation", None, {"music_flamingo_en": track_en}))
            jobs.append(("track", None, {"facts": track_facts(facts, segments), "music_flamingo_en": track_en}))
        for s in segments:
            if only_segments is not None and s["id"] not in only_segments:
                continue
            en = segment_en.get(s["id"]) or {}
            payload = {"track_aesthetic_hint": None, "segment_facts": {
                k: s.get(k) for k in ("id", "type", "start", "end", "duration", "local_bpm", "meter", "beat_count",
                                      "bar_count", "energy_mean_relative", "energy_max_relative", "dynamics_range_db",
                                      "intensity_trend", "silent")},
                "beat_seconds": facts.get("beat_seconds"), "bar_seconds": facts.get("bar_seconds"),
                "music_flamingo_en": en or None}
            jobs.append(("segment", s["id"], payload))
        pending = []
        for kind, sid, payload in jobs:
            key = cache_key(payload)
            hit = cache_get(key) if cache_get else None
            if hit is not None:
                report["cache_hits"] += 1
                _store(kind, sid, hit, translations, creative)
            else:
                pending.append((kind, sid, payload, key))
        if pending:
            report["server"] = rt.start()
            if not rt.show():
                raise RuntimeError(f"Model {MODEL} nie jest zainstalowany na serwerze Ollama {rt.base} "
                                   "(VClipMk nie pobiera modeli automatycznie).")
            sampler = ResourceSampler(pid=rt.proc.pid if rt.proc else None, interval=0.2)
            sampler.start()
        for kind, sid, payload, key in pending:
            if cancelled():
                raise InterruptedError("Analiza anulowana.")
            if kind == "track_translation":
                out, attempts, status = _ask(
                    rt, payload, TRACK_TRANSLATION_SCHEMA,
                    "Zadanie: przetłumacz każde pole music_flamingo_en na naturalny polski do translation_pl "
                    "(te same klucze). Zachowaj sens, nie skracaj i nie dodawaj treści.",
                    allowed_bpm, {k: v for k, v in (track_en or {}).items() if k in TRACK_FIELDS}, log, creative=False, cancelled=cancelled)
            elif kind == "track":
                out, attempts, status = _ask(
                    rt, payload, TRACK_SCHEMA,
                    "Zadanie: (a) w 2–3 zdaniach podsumuj charakter całego utworu (track_character_pl/en) wyłącznie na podstawie danych; "
                    "(b) zaproponuj estetykę wizualną teledysku, paletę 4–6 kolorów HEX z rolą każdego koloru, tempo montażu, "
                    "zakres długości ujęć w sekundach (odnieś się do beat_seconds i bar_seconds), charakter oświetlenia i ruchu kamery.",
                    allowed_bpm, None, log, cancelled=cancelled)
            else:
                en = payload["music_flamingo_en"] or {}
                fields = tuple(f for f in SEGMENT_FIELDS if en.get(f))
                if creative.get("track"):
                    payload = {**payload, "track_aesthetic_hint": creative["track"].get("aesthetic_en")}
                out, attempts, status = _ask(
                    rt, payload, segment_schema(fields),
                    ("Zadanie: " + ("przetłumacz pola music_flamingo_en na polski do translation_pl; " if fields else
                                    "brak opisu Music Flamingo dla tego segmentu — nie tłumacz i nie wymyślaj opisu muzyki; ") +
                     "podaj krótką etykietę klimatu (2–4 słowa, PL i EN) wyłącznie na podstawie danych, rekomendację wizualną "
                     "dla segmentu (1–2 zdania), 3 kolory HEX, zakres długości ujęć w sekundach (odnieś do beat_seconds/bar_seconds "
                     "i energii), ruch kamery i oświetlenie. Spójność z track_aesthetic_hint, jeśli podano."),
                    allowed_bpm, {k: en[k] for k in fields}, log, cancelled=cancelled)
            report["calls"].append({"kind": kind, "segment_id": sid, "status": status, "attempts": attempts})
            if out is not None:
                value = {"output": out, "status": status, "attempts": attempts}
                _store(kind, sid, value, translations, creative)
                if cache_put and status == "valid":
                    cache_put(key, value)
        creative["status"] = "available" if creative["track"] or creative["segments"] else "unavailable"
    except InterruptedError as e:
        report["cancelled_after_seconds"] = round(time.perf_counter() - started, 3)
        e.process_report = report
        raise
    finally:
        if sampler:
            sampler.stop()
            report["sampler"] = sampler.as_dict()
        report["loaded_models_before_unload"] = rt.loaded() if rt.alive() else []
        report["unloaded"] = rt.unload() if rt.alive() else True
        stopped = rt.stop() or getattr(rt, "last_stopped", [])
        report["stopped_pids"] = stopped
        report["vram_release"] = wait_vram_release(stopped[-1] if stopped else -1,
                                                   baseline["used_bytes"] if baseline else None, timeout=30)
        report["wall_seconds"] = round(time.perf_counter() - started, 3)
    return translations, creative, report


def _store(kind, sid, value, translations, creative):
    out = value["output"]
    meta = {"status": value["status"]}
    if kind == "track_translation":
        translations["track"] = out.get("translation_pl") or {}
        translations["track_status"] = value["status"]
    elif kind == "track":
        creative["track"] = {k: v for k, v in out.items() if k != "translation_pl"} | meta
    else:
        translations["segments"][sid] = out.get("translation_pl") or {}
        creative["segments"][sid] = {k: v for k, v in out.items() if k != "translation_pl"} | meta
