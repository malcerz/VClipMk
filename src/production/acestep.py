"""P7 §9: direct import of ACE-Step generation JSON files.

ACE-Step metadata is *auxiliary*: the measured audio file always wins (e.g. the JSON can declare 103 s while the
rendered audio lasts 84 s). ``audio_codes`` (thousands of semantic tokens) is never passed to the LLM.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

AUDIO_EXT = (".flac", ".wav", ".mp3", ".m4a", ".ogg", ".opus", ".aiff")
SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
IGNORED_FOR_LLM = ("audio_codes", "instruction", "lm_negative_prompt", "lora_weights_hash")
# 1.0.1: only these musical fields are imported; everything else in the JSON (audio_codes, seeds, sampler, CFG, LM and
# LoRA parameters, cot_* …) is a technical parameter of the music generation and is ignored
IMPORTED_FIELDS = ("lyrics", "caption", "bpm", "keyscale", "timesignature", "vocal_language", "duration", "instrumental")
ACESTEP_MARKERS = ("audio_codes", "caption", "lyrics", "task_type", "keyscale", "timesignature", "inference_steps")


def _num(v, kind=float):
    try:
        if v in (None, "", "None"):
            return None
        return kind(float(v)) if kind is int else kind(v)
    except (TypeError, ValueError):
        return None


def _bool(v):
    return str(v).strip().lower() in ("true", "1", "yes")


def parse_sections(lyrics: str) -> tuple[list[dict], str]:
    """Return ``(sections, plain_lyrics)``. Sections keep their order, label and performance hints
    (``[Verse 1 - Soft, Emotional]`` -> type ``verse``, hints ``Soft, Emotional``)."""
    sections, plain, cur = [], [], None
    for line in (lyrics or "").splitlines():
        m = SECTION_RE.match(line)
        if m:
            raw = m.group(1).strip()
            label, _, hints = raw.partition(" - ")
            low = label.lower()
            kind = next((k for k in ("pre-chorus", "chorus", "verse", "bridge", "intro", "outro", "inst", "solo", "break", "hook")
                         if k in low), "other")
            cur = {"index": len(sections), "label": label.strip(), "type": kind, "hints": hints.strip(), "lines": []}
            sections.append(cur)
            continue
        if line.strip():
            plain.append(line.rstrip())
            if cur is not None:
                cur["lines"].append(line.strip())
        elif plain and plain[-1] != "":
            plain.append("")
    for s in sections:
        s["has_vocals"] = bool(s["lines"])
    return sections, "\n".join(plain).strip() + "\n"


def load(json_path: str | Path) -> dict:
    p = Path(json_path)
    raw = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    lyrics = raw.get("lyrics") or ""
    sections, plain = parse_sections(lyrics)
    meta = {
        "source": "ace-step",
        "json_path": str(p),
        "caption": (raw.get("caption") or "").strip(),
        "lyrics_raw": lyrics,
        "lyrics_plain": plain if plain.strip() else "",
        "instrumental": _bool(raw.get("instrumental")) or not plain.strip(),
        "vocal_language": (raw.get("vocal_language") or "").strip() or None,
        "bpm": _num(raw.get("bpm")),
        "keyscale": (raw.get("keyscale") or "").strip() or None,
        "timesignature": _num(raw.get("timesignature"), int),
        "duration_declared": _num(raw.get("duration")),
        "sections": sections,
        "ignored_fields": [k for k in IGNORED_FOR_LLM if k in raw],
        "ignored_technical_fields": sorted(k for k in raw if k not in IMPORTED_FIELDS),
        "note_pl": "Metadane ACE-Step są pomocnicze (deklaracja generatora), nie pomiarem rzeczywistego audio.",
    }
    return meta


def is_acestep(json_path: str | Path) -> bool:
    """A JSON object with at least two ACE-Step generation fields (lyrics / caption / audio_codes / keyscale …)."""
    try:
        raw = json.loads(Path(json_path).read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, ValueError):
        return False
    return isinstance(raw, dict) and sum(1 for k in ACESTEP_MARKERS if k in raw) >= 2


def find_json_for_audio(audio_path: str | Path) -> Path | None:
    """1.0.1 auto-pairing: ``song.mp3`` -> ``song.json`` in the same folder (only when it is an ACE-Step JSON)."""
    a = Path(audio_path)
    for cand in (a.with_suffix(".json"), a.with_suffix(".JSON")):
        if cand.exists() and is_acestep(cand):
            return cand
    return None


def pair_dropped(files) -> tuple[Path | None, Path | None]:
    """(audio, json) from files dropped together: the JSON with the audio's name wins, otherwise the only JSON."""
    fs = [Path(f) for f in files]
    audios = [f for f in fs if f.suffix.lower() in AUDIO_EXT]
    jsons = [f for f in fs if f.suffix.lower() == ".json"]
    audio = audios[0] if audios else None
    js = None
    if audio is not None:
        js = next((j for j in jsons if j.stem == audio.stem), None)
    if js is None and len(jsons) == 1:
        js = jsons[0]
    if audio is None and js is not None:
        cands = candidate_audio(js)
        audio = cands[0] if cands and cands[0].stem == js.stem else None
    return audio, js


def candidate_audio(json_path: str | Path) -> list[Path]:
    """Audio files that plausibly belong to the JSON (same stem first, then the same folder)."""
    p = Path(json_path)
    same = [p.with_suffix(e) for e in AUDIO_EXT if p.with_suffix(e).exists()]
    others = sorted(f for f in p.parent.iterdir() if f.suffix.lower() in AUDIO_EXT and f not in same) if p.parent.exists() else []
    return same + others


def reconcile(meta: dict, measured_duration: float | None) -> dict:
    """Measured audio wins; record the discrepancy for the user."""
    d = meta.get("duration_declared")
    out = {"duration_used": measured_duration if measured_duration else d, "duration_source": "audio" if measured_duration else "ace-step",
           "duration_declared": d, "duration_measured": measured_duration, "mismatch": False}
    if d and measured_duration and abs(d - measured_duration) > 0.5:
        out["mismatch"] = True
        out["message_pl"] = (f"JSON ACE-Step deklaruje {d:.1f} s, a rzeczywiste audio trwa {measured_duration:.1f} s — "
                             "używany jest pomiar pliku audio.")
    return out


def _measured(analysis: dict | None) -> dict:
    a = analysis or {}
    bpm = ((a.get("tempo") or {}).get("bpm") or {}).get("value")
    key = a.get("musical_key")
    key = key.get("value") or key.get("key") if isinstance(key, dict) else key
    meter = a.get("meter")
    for _ in range(3):  # {"value": {"value": 4, "status": …}, "source": …}
        if isinstance(meter, dict):
            meter = meter.get("value") or meter.get("time_signature") or meter.get("beats_per_bar")
    dur = (a.get("audio") or {}).get("duration_seconds")
    return {"bpm": float(bpm) if isinstance(bpm, (int, float)) else None, "key": key if isinstance(key, str) else None,
            "meter": meter, "duration": float(dur) if dur else None}


def _bpm_agrees(declared, measured, tol=0.04):
    """Declared vs measured tempo, allowing the usual half / double-time reading of a beat tracker."""
    if not declared or not measured:
        return None
    return any(abs(measured * k - declared) / declared <= tol for k in (0.5, 1.0, 2.0))


def compare_with_analysis(meta: dict, analysis: dict | None) -> dict:
    """1.0.1: ACE-Step declarations next to the measured P1 analysis. The measured audio is authoritative."""
    m = _measured(analysis)
    rows = {
        "bpm": {"declared": meta.get("bpm"), "measured": m["bpm"], "agrees": _bpm_agrees(meta.get("bpm"), m["bpm"])},
        "keyscale": {"declared": meta.get("keyscale"), "measured": m["key"],
                     "agrees": (meta["keyscale"].lower().replace(" ", "") == m["key"].lower().replace(" ", ""))
                     if meta.get("keyscale") and m["key"] else None},
        "timesignature": {"declared": meta.get("timesignature"), "measured": m["meter"]},
        "duration": {"declared": meta.get("duration_declared"), "measured": m["duration"],
                     "agrees": (abs(meta["duration_declared"] - m["duration"]) <= 0.5) if meta.get("duration_declared") and m["duration"] else None},
    }
    return {"format": "vclipmk.acestep_metadata", "source_json": Path(meta.get("json_path") or "").name,
            "caption": meta.get("caption"), "vocal_language": meta.get("vocal_language"), "instrumental": meta.get("instrumental"),
            "sections": [{k: s[k] for k in ("index", "label", "type", "hints", "has_vocals")} for s in meta.get("sections") or []],
            "comparison": rows, "authoritative": "audio",
            "ignored_technical_fields": meta.get("ignored_technical_fields") or [],
            "note_pl": "Wartości zmierzone (analiza P1) są nadrzędne; deklaracje ACE-Step są tylko informacją pomocniczą."}


def director_hints(meta: dict, analysis: dict | None = None) -> str:
    """Short text block for the P3 director (no audio_codes, no generator internals). With ``analysis`` the declared
    tempo / key / duration are confronted with the measurement — the measured values are the ones to use."""
    parts = []
    if meta.get("caption"):
        parts.append(f"Opis utworu (ACE-Step, metadane pomocnicze): {meta['caption']}")
    m = _measured(analysis) if analysis else {}
    bpm_txt = None
    if meta.get("bpm"):
        bpm_txt = f"BPM ~{meta['bpm']:.0f}"
        if m.get("bpm") and not _bpm_agrees(meta["bpm"], m["bpm"]):
            bpm_txt += f" (zmierzone {m['bpm']:.0f} — obowiązuje pomiar)"
    tech = [bpm_txt, f"tonacja {meta['keyscale']}" if meta.get("keyscale") else None,
            f"metrum {meta['timesignature']}/4" if meta.get("timesignature") else None,
            f"język wokalu {meta['vocal_language']}" if meta.get("vocal_language") else None]
    if meta.get("duration_declared") and m.get("duration") and abs(meta["duration_declared"] - m["duration"]) > 0.5:
        tech.append(f"deklarowany czas {meta['duration_declared']:.0f} s, rzeczywisty {m['duration']:.1f} s — obowiązuje plik audio")
    tech = [t for t in tech if t]
    if tech:
        parts.append("Deklaracje generatora (do weryfikacji z analizą P1): " + ", ".join(tech))
    if meta.get("sections"):
        parts.append("Sekcje z JSON: " + "; ".join(f"{s['label']}" + (f" ({s['hints']})" if s["hints"] else "") for s in meta["sections"]))
    return "\n".join(parts)
