"""Lyrics text model: import (TXT/LRC/SRT/manual), structure, normalisation and
language detection.

The supplied text is the authoritative source. Recognised (Whisper) text is
only used to place it in time; it never replaces the original lines.
"""
import hashlib
import re
import unicodedata

SCHEMA = "1.0.0"

SECTION_PATTERNS = [
    ("chorus", r"(refren|ref\.?|chorus|hook|pre-?chorus|przedrefren)"),
    ("verse", r"(zwrotka|verse|strofa|couplet|strophe|estrofa)"),
    ("bridge", r"(bridge|most(ek)?|łącznik|middle\s*8)"),
    ("intro", r"(intro|wstęp)"),
    ("outro", r"(outro|zakończenie|coda|koniec)"),
    ("instrumental", r"(instrumental|instr\.?|solo|interlude|przerywnik|gitara|guitar\s*solo|muzyka)"),
    ("spoken", r"(recytacja|spoken|narracja|mówione)"),
]
_MARKER = re.compile(r"^\s*[\[(<{]?\s*(?P<name>[^\])>}:]{1,40}?)\s*(?P<rep>(x|×)\s*\d+)?\s*[\])>}]?\s*:?\s*$", re.I)
_INLINE_LABEL = re.compile(r"^\s*(?P<name>ref\.?|refren|chorus)\s*[:.]\s*(?P<rest>.+)$", re.I)
_LINE_REPEAT = re.compile(r"\s*[\[(]?\s*(x|×)\s*(?P<n>\d+)\s*[\])]?\s*$", re.I)
_LRC_TIME = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
_LRC_META = re.compile(r"^\s*\[(ar|ti|al|by|offset|length|re|ve|au|#)\s*:.*\]\s*$", re.I)
_SRT_TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")

STOPWORDS = {
    "pl": "i w na nie się to że z jest do jak co ja ty on my wy tak już od po za ale czy jego jej mnie ci tylko jeszcze bo gdy kiedy przez dla sie ze juz".split(),
    "en": "the and you i to a of in it is my me that your we on for be all don't love no so what this with are can't i'm oh yeah".split(),
    "de": "und die der ich du nicht das ist ein es zu mich mir wir mit auf sie den dich ein ja nein so wie".split(),
    "es": "el la de que y en un no me te mi es lo por con se una los las tu yo amor como".split(),
    "fr": "le la les de et je tu un une pas que qui est dans pour mon ma me te ne en sur avec moi toi".split(),
}
POLISH_CHARS = set("ąćęłńóśźż")
LANG_NAMES = {"pl": "polski", "en": "angielski", "de": "niemiecki", "es": "hiszpański", "fr": "francuski"}


def fold(word):
    """Lowercase, strip diacritics (ł -> l) for fuzzy matching."""
    w = word.lower().replace("ł", "l")
    w = unicodedata.normalize("NFKD", w)
    return "".join(c for c in w if not unicodedata.combining(c))


def norm_word(word):
    w = unicodedata.normalize("NFC", word).lower()
    w = re.sub(r"[^\w'’-]+", "", w).replace("’", "'").strip("-'_")
    return w


def tokenize(text):
    """Words with their original surface form (punctuation kept in `text`)."""
    out = []
    for m in re.finditer(r"\S+", text):
        n = norm_word(m.group(0))
        if n:
            out.append({"text": m.group(0), "norm": n, "fold": fold(n)})
    return out


def detect_language(text):
    words = [fold(norm_word(w)) for w in text.split()]
    words = [w for w in words if w]
    if not words:
        return None, {}
    scores = {}
    for lang, sw in STOPWORDS.items():
        s = {fold(x) for x in sw}
        scores[lang] = sum(1 for w in words if w in s) / len(words)
    pl_chars = sum(1 for c in text.lower() if c in POLISH_CHARS) / max(1, len(text))
    scores["pl"] += min(0.2, pl_chars * 8)
    lang = max(scores, key=scores.get)
    return (lang if scores[lang] >= 0.03 else None), {k: round(v, 3) for k, v in scores.items()}


def _section_kind(name):
    n = name.strip().lower()
    for kind, pat in SECTION_PATTERNS:
        if re.fullmatch(pat + r"(\s*\d+)?", n) or re.match(pat + r"\b", n):
            return kind
    return None


def _parse_lrc(raw):
    rows = []
    for line in raw.splitlines():
        if _LRC_META.match(line):
            continue
        times = _LRC_TIME.findall(line)
        text = _LRC_TIME.sub("", line).strip()
        for mm, ss in times:
            rows.append((int(mm) * 60 + float(ss.replace(":", ".")), text))
        if not times and line.strip():
            rows.append((None, line.strip()))
    rows.sort(key=lambda r: (r[0] is None, r[0] or 0))
    out = []
    for i, (t, text) in enumerate(rows):
        nxt = next((r[0] for r in rows[i + 1:] if r[0] is not None), None)
        out.append({"text": text, "source_start": t, "source_end": nxt})
    return out


def _parse_srt(raw):
    out = []
    for block in re.split(r"\n\s*\n", raw.replace("\r", "")):
        lines = [x for x in block.strip().splitlines() if x.strip()]
        if not lines:
            continue
        m = next((_SRT_TIME.search(x) for x in lines if _SRT_TIME.search(x)), None)
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        a = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        b = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        text_lines = [x for x in lines if not _SRT_TIME.search(x) and not x.strip().isdigit()]
        for j, t in enumerate(text_lines):
            out.append({"text": t.strip(), "source_start": a if j == 0 else None, "source_end": b if j == len(text_lines) - 1 else None})
        out.append({"text": "", "source_start": None, "source_end": None})
    return out


def guess_format(raw, filename=None):
    if filename:
        ext = filename.lower().rsplit(".", 1)[-1]
        if ext in ("lrc", "srt", "txt"):
            return ext
    if _SRT_TIME.search(raw):
        return "srt"
    if len(_LRC_TIME.findall(raw)) >= 3:
        return "lrc"
    return "txt"


def parse(raw, fmt=None, filename=None, language=None):
    """Build the structured lyrics document. Blank lines separate stanzas;
    section markers ([Refren], Ref.:, [Zwrotka 2], [Solo], x2) set the
    stanza kind; a chorus marker without text repeats the chorus with the
    same label (or the last chorus), and every occurrence gets its own ids."""
    raw = unicodedata.normalize("NFC", raw or "").replace("\ufeff", "")
    fmt = fmt or guess_format(raw, filename)
    if fmt == "lrc":
        rows = _parse_lrc(raw)
    elif fmt == "srt":
        rows = _parse_srt(raw)
    else:
        rows = [{"text": x.rstrip(), "source_start": None, "source_end": None} for x in raw.replace("\r", "").split("\n")]
    # 1) blocks: (label, kind, repeat, [rows])
    blocks, cur = [], None
    for row in rows:
        text = row["text"].strip()
        if not text:
            cur = None
            continue
        m = _MARKER.match(text)
        kind = _section_kind(m.group("name")) if m else None
        if m and kind and len(text) <= 48:
            rep = int(re.sub(r"\D", "", m.group("rep"))) if m.group("rep") else 1
            cur = {"label": m.group("name").strip(), "kind": kind, "repeat": rep, "rows": [], "marker": True}
            blocks.append(cur)
            continue
        inline = _INLINE_LABEL.match(text)
        if inline:
            cur = {"label": inline.group("name"), "kind": "chorus", "repeat": 1, "rows": [], "marker": True}
            blocks.append(cur)
            row = {**row, "text": inline.group("rest").strip()}
        if cur is None:
            cur = {"label": None, "kind": "verse_or_unknown", "repeat": 1, "rows": [], "marker": False}
            blocks.append(cur)
        cur["rows"].append(row)
    # 2) expand repeats and empty chorus markers
    stanzas, lines = [], []
    chorus_bank, last_chorus = {}, None

    def emit_stanza(label, kind, rows_, repeat_of=None, marker=False):
        st = {"id": f"T{len(stanzas) + 1:02d}", "label": label, "kind": kind, "line_ids": [],
              "repeat_of": repeat_of, "explicit_marker": marker}
        stanzas.append(st)
        for r in rows_:
            text = r["text"].strip()
            n = 1
            lr = _LINE_REPEAT.search(text)
            if lr and len(text) > len(lr.group(0)) + 2:
                n = int(lr.group("n"))
                text = text[:lr.start()].rstrip()
            first_id = None
            for k in range(n):
                lid = f"L{len(lines) + 1:03d}"
                words = tokenize(text)
                for j, w in enumerate(words):
                    w["id"] = f"{lid}W{j + 1:02d}"
                lines.append({"id": lid, "stanza_id": st["id"], "index": len(lines) + 1, "text": text, "words": words,
                              "source_start": r.get("source_start") if k == 0 else None,
                              "source_end": r.get("source_end") if k == 0 else None,
                              "repeat_of_line": r.get("_repeat_of") or (first_id if k else None)})
                first_id = first_id or lid
                st["line_ids"].append(lid)
        return st

    for b in blocks:
        if b["kind"] == "chorus" and not b["rows"]:
            src = chorus_bank.get((b["label"] or "").lower()) or last_chorus
            if src:
                rows_ = [{"text": next(x for x in lines if x["id"] == lid)["text"], "_repeat_of": lid} for lid in src["line_ids"]]
                for _ in range(b["repeat"]):
                    emit_stanza(b["label"], "chorus", rows_, repeat_of=src["id"], marker=True)
            else:
                emit_stanza(b["label"], "chorus", [], marker=True)
            continue
        if b["kind"] == "instrumental" and not b["rows"]:
            emit_stanza(b["label"], "instrumental", [], marker=True)
            continue
        st = emit_stanza(b["label"], b["kind"], b["rows"], marker=b["marker"])
        if b["kind"] == "chorus":
            chorus_bank[(b["label"] or "").lower()] = st
            last_chorus = st
        for _ in range(b["repeat"] - 1):
            rows_ = [{"text": next(x for x in lines if x["id"] == lid)["text"], "_repeat_of": lid} for lid in st["line_ids"]]
            emit_stanza(b["label"], b["kind"], rows_, repeat_of=st["id"], marker=True)
    # 3) identical lines (same folded text) form repeat groups; each occurrence keeps its own id.
    groups = {}
    for ln in lines:
        key = " ".join(w["fold"] for w in ln["words"])
        if key:
            groups.setdefault(key, []).append(ln)
    gid = 0
    for ln in lines:
        ln["repeat_group"], ln["occurrence"] = None, 1
    for key, group in groups.items():
        if len(group) > 1:
            gid += 1
            for occ, ln in enumerate(group, 1):
                ln["repeat_group"], ln["occurrence"] = f"R{gid:02d}", occ
    detected, scores = detect_language(" ".join(ln["text"] for ln in lines))
    lang = language or detected
    return {"schema": SCHEMA, "format": fmt, "raw_text": raw, "text_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "language": lang, "language_source": "manual" if language else ("text_heuristic" if detected else None),
            "language_scores": scores, "stanzas": stanzas, "lines": lines,
            "word_count": sum(len(ln["words"]) for ln in lines), "has_text": any(ln["words"] for ln in lines)}


def reference_words(doc):
    out = []
    for ln in doc["lines"]:
        for w in ln["words"]:
            out.append({**w, "line_id": ln["id"]})
    return out
