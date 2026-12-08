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
        "seed": raw.get("seed"),
        "task_type": raw.get("task_type"),
        "ignored_fields": [k for k in IGNORED_FOR_LLM if k in raw],
        "note_pl": "Metadane ACE-Step są pomocnicze (deklaracja generatora), nie pomiarem rzeczywistego audio.",
    }
    return meta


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


def director_hints(meta: dict) -> str:
    """Short text block for the P3 director (no audio_codes, no generator internals)."""
    parts = []
    if meta.get("caption"):
        parts.append(f"Opis utworu (ACE-Step, metadane pomocnicze): {meta['caption']}")
    tech = [f"BPM ~{meta['bpm']:.0f}" if meta.get("bpm") else None, f"tonacja {meta['keyscale']}" if meta.get("keyscale") else None,
            f"metrum {meta['timesignature']}/4" if meta.get("timesignature") else None,
            f"język wokalu {meta['vocal_language']}" if meta.get("vocal_language") else None]
    tech = [t for t in tech if t]
    if tech:
        parts.append("Deklaracje generatora (do weryfikacji z analizą P1): " + ", ".join(tech))
    if meta.get("sections"):
        parts.append("Sekcje z JSON: " + "; ".join(f"{s['label']}" + (f" ({s['hints']})" if s["hints"] else "") for s in meta["sections"]))
    return "\n".join(parts)
