"""Exports of lyrics_alignment.json: LRC, SRT, CSV, JSON. Times are seconds
from the start of the original audio plus the document's global offset.
Lines without a time are left out of LRC/SRT (listed in CSV/JSON)."""
import csv
import json
from pathlib import Path


def _t(line, key, offset):
    v = line.get(key)
    return None if v is None else max(0.0, v + offset)


def _lrc_time(t):
    m, s = divmod(t, 60)
    return f"{int(m):02d}:{s:05.2f}"


def _srt_time(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def timed_lines(doc, include_uncertain=True):
    ok = {"aligned", "manual"} | ({"uncertain"} if include_uncertain else set())
    return [ln for ln in doc["lines"] if ln.get("start") is not None and ln.get("status") in ok]


def to_lrc(doc, include_uncertain=True, word_level=False):
    off = doc.get("global_offset_seconds") or 0.0
    out = [f"[ti:{Path(doc['audio']['name']).stem}]", "[re:VClipMk " + doc.get("application_version", "") + "]"]
    for ln in timed_lines(doc, include_uncertain):
        text = ln["text"]
        if word_level:
            parts = []
            for w in ln["words"]:
                parts.append((f"<{_lrc_time(w['start'] + off)}>" if w.get("start") is not None else "") + w["text"])
            text = " ".join(parts)
        out.append(f"[{_lrc_time(_t(ln, 'start', off))}]{text}")
    return "\n".join(out) + "\n"


def to_srt(doc, include_uncertain=True):
    off = doc.get("global_offset_seconds") or 0.0
    rows = []
    lines = timed_lines(doc, include_uncertain)
    for k, ln in enumerate(lines, 1):
        a, b = _t(ln, "start", off), _t(ln, "end", off)
        if b is None or b <= a:
            b = a + 1.0
        rows.append(f"{k}\n{_srt_time(a)} --> {_srt_time(b)}\n{ln['text']}\n")
    return "\n".join(rows)


def write_csv(doc, path):
    off = doc.get("global_offset_seconds") or 0.0
    with Path(path).open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["line_id", "stanza_id", "start_seconds", "end_seconds", "status", "timing_source", "text",
                    "recognized_text", "match_ratio", "heuristic_confidence", "method_start_diff_seconds", "flags", "p1_segments"])
        for ln in doc["lines"]:
            c = ln.get("comparison") or {}
            w.writerow([ln["id"], ln["stanza_id"], "" if ln.get("start") is None else f"{_t(ln, 'start', off):.3f}",
                        "" if ln.get("end") is None else f"{_t(ln, 'end', off):.3f}", ln.get("status"), ln.get("timing_source") or ln.get("method"),
                        ln["text"], ln.get("recognized_text") or "", ln.get("match_ratio"), ln.get("heuristic_confidence"),
                        c.get("start_diff"), ";".join(ln.get("flags") or []),
                        ";".join(s["id"] for s in (ln.get("p1") or {}).get("segments", []))])


def export_all(doc, folder, stem="lyrics_alignment"):
    p = Path(folder)
    p.mkdir(parents=True, exist_ok=True)
    (p / f"{stem}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (p / f"{stem}.lrc").write_text(to_lrc(doc), encoding="utf-8")
    (p / f"{stem}.srt").write_text(to_srt(doc), encoding="utf-8")
    write_csv(doc, p / f"{stem}.csv")
    return [str(p / f"{stem}.{e}") for e in ("json", "lrc", "srt", "csv")]
