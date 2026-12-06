"""Fuzzy word-sequence alignment of the supplied lyrics (reference) to a
recognised transcript (hypothesis) with dynamic programming.

Only words that match acoustically recognised words get times. Missing
words keep ``start``/``end`` = None; nothing is interpolated. Confidence
values are heuristics (match ratio x mean word probability), not calibrated
probabilities.
"""
from functools import lru_cache

MATCH_SIM = 0.55
S_MATCH, S_SUB, S_DEL, S_INS = 1.0, -0.6, -0.5, -0.4
HALLUCINATION_PHRASES = [
    "dziękuję za uwagę", "napisy stworzone przez", "napisy wykonane", "subskrybuj", "thanks for watching",
    "thank you for watching", "subtitles by", "please subscribe", "amara.org", "untertitel", "sous-titres",
]


@lru_cache(maxsize=200000)
def similarity(a, b):
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    la, lb = len(a), len(b)
    if abs(la - lb) > max(la, lb) * 0.6:
        return 0.0
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != b[j - 1]))
        prev = cur
    return 1.0 - prev[lb] / max(la, lb)


def align_sequences(ref, hyp):
    """ref/hyp: lists of folded words. Semi-global NW (free hyp ends).
    Returns list of (i, j) pairs; i or j may be None (gap)."""
    n, m = len(ref), len(hyp)
    NEG = -1e9
    score = [[0.0] * (m + 1) for _ in range(n + 1)]
    back = [[0] * (m + 1) for _ in range(n + 1)]  # 1 diag, 2 up (del ref), 3 left (ins hyp)
    for i in range(1, n + 1):
        score[i][0] = score[i - 1][0] + S_DEL
        back[i][0] = 2
    for j in range(1, m + 1):
        score[0][j] = 0.0  # free leading hyp
        back[0][j] = 3
    for i in range(1, n + 1):
        ri = ref[i - 1]
        row, prow = score[i], score[i - 1]
        brow = back[i]
        for j in range(1, m + 1):
            s = similarity(ri, hyp[j - 1])
            d = prow[j - 1] + (S_MATCH + s if s >= MATCH_SIM else S_SUB)
            u = prow[j] + S_DEL
            lft = row[j - 1] + S_INS
            if d >= u and d >= lft:
                row[j], brow[j] = d, 1
            elif u >= lft:
                row[j], brow[j] = u, 2
            else:
                row[j], brow[j] = lft, 3
    # free trailing hyp: best end column in last row
    j = max(range(m + 1), key=lambda k: score[n][k]) if m else 0
    pairs = [(None, k) for k in range(m - 1, j - 1, -1)]
    i = n
    while i > 0 or j > 0:
        b = back[i][j] if i > 0 else 3
        if i > 0 and j > 0 and b == 1:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif i > 0 and (j == 0 or b == 2):
            pairs.append((i - 1, None))
            i -= 1
        else:
            pairs.append((None, j - 1))
            j -= 1
    pairs.reverse()
    return pairs


def _runs(indices):
    runs, cur = [], []
    for k in indices:
        if cur and k != cur[-1] + 1:
            runs.append(cur)
            cur = []
        cur.append(k)
    if cur:
        runs.append(cur)
    return runs


def match(doc, hyp_words, min_insert_run=3):
    """doc: lyrics document (text.parse); hyp_words: [{text, fold, start, end, prob}].
    Returns per-line and per-word results plus insertions."""
    ref = [(ln["id"], w) for ln in doc["lines"] for w in ln["words"]]
    pairs = align_sequences([w["fold"] for _, w in ref], [h["fold"] for h in hyp_words])
    word_res = {}
    used_hyp = set()
    for i, j in pairs:
        if i is None:
            continue
        lid, w = ref[i]
        if j is None:
            word_res[w["id"]] = {"id": w["id"], "line_id": lid, "text": w["text"], "status": "missing",
                                 "start": None, "end": None, "hyp": None, "similarity": None}
            continue
        h = hyp_words[j]
        s = similarity(w["fold"], h["fold"])
        ok = s >= MATCH_SIM and h.get("start") is not None
        word_res[w["id"]] = {"id": w["id"], "line_id": lid, "text": w["text"],
                             "status": "matched" if ok else "substituted",
                             "start": h["start"] if ok else None, "end": h["end"] if ok else None,
                             "hyp": h["text"], "hyp_index": j, "similarity": round(s, 3),
                             "probability": h.get("prob")}
        used_hyp.add(j)
    lines = {}
    for ln in doc["lines"]:
        ws = [word_res[w["id"]] for w in ln["words"]]
        matched = [w for w in ws if w["status"] == "matched"]
        total = len(ws)
        ratio = len(matched) / total if total else 0.0
        hyp_idx = sorted(w["hyp_index"] for w in ws if w.get("hyp_index") is not None)
        recognised = " ".join(hyp_words[k]["text"] for k in range(hyp_idx[0], hyp_idx[-1] + 1)) if hyp_idx else ""
        start = min((w["start"] for w in matched), default=None)
        end = max((w["end"] for w in matched), default=None)
        probs = [w["probability"] for w in matched if w.get("probability") is not None]
        conf = ratio * (sum(probs) / len(probs) if probs else 0.7)
        if total == 0:
            status = "unmatched"
        elif ratio >= 0.6 and len(matched) >= min(2, total) and start is not None and (end - start) <= max(12.0, 1.6 * total):
            status = "aligned"
        elif matched:
            status = "uncertain"
        else:
            status = "unmatched"
        lines[ln["id"]] = {"line_id": ln["id"], "start": start, "end": end, "status": status,
                           "match_ratio": round(ratio, 3), "matched_words": len(matched), "total_words": total,
                           "heuristic_confidence": round(conf, 3), "recognized_text": recognised, "words": ws}
    # monotonic sanity: an aligned line starting before the previous aligned line's start is demoted
    prev = None
    for ln in doc["lines"]:
        r = lines[ln["id"]]
        if r["start"] is None:
            continue
        if prev is not None and r["start"] < prev - 0.05:
            r["status"] = "uncertain"
            r.setdefault("flags", []).append("non_monotonic")
        else:
            prev = r["start"]
    # insertions: recognised words not aligned to any reference word
    ins = [j for j in range(len(hyp_words)) if j not in used_hyp]
    insertions = []
    line_folds = {ln["id"]: [w["fold"] for w in ln["words"]] for ln in doc["lines"]}
    runs = []
    for run in _runs(ins):  # split runs at pauses longer than 2 s
        cur = [run[0]]
        for k in run[1:]:
            a, b = hyp_words[cur[-1]].get("end"), hyp_words[k].get("start")
            if a is not None and b is not None and b - a > 2.0:
                runs.append(cur)
                cur = []
            cur.append(k)
        runs.append(cur)
    for run in runs:
        words = [hyp_words[k] for k in run]
        text = " ".join(w["text"] for w in words)
        item = {"start": words[0]["start"], "end": words[-1]["end"], "text": text, "word_count": len(words),
                "kind": "extra_words"}
        low = text.lower()
        phrases = [p for p in HALLUCINATION_PHRASES if p in low]
        if phrases:
            item["hallucination_phrases"] = phrases
            if sum(len(p.split()) for p in phrases) >= len(words) - 1:
                item["kind"] = "hallucination_phrase"
        if item["kind"] == "extra_words" and len(words) >= min_insert_run:
            folds = [w["fold"] for w in words]
            best, best_score = None, 0.0
            for lid, lf in line_folds.items():
                if len(lf) < 2:
                    continue
                hit = sum(1 for f in folds if any(similarity(f, g) >= 0.7 for g in lf))
                sc = hit / max(len(folds), len(lf))
                if sc > best_score:
                    best, best_score = lid, sc
            for st in doc.get("stanzas", []):
                sf = [f for lid in st["line_ids"] for f in line_folds.get(lid, [])]
                if len(sf) < 3:
                    continue
                hit = sum(1 for f in folds if any(similarity(f, g) >= 0.7 for g in sf))
                sc = hit / max(len(folds), len(sf))
                if sc > best_score:
                    best, best_score = st["id"], sc
            if best and best_score >= 0.5:
                key = "similar_stanza_id" if best.startswith("T") else "similar_line_id"
                item.update({"kind": "unwritten_repeat_candidate", key: best, "similarity": round(best_score, 3)})
        insertions.append(item)
    total = len(ref)
    counts = {s: sum(1 for w in word_res.values() if w["status"] == s) for s in ("matched", "substituted", "missing")}
    return {"lines": lines, "words": word_res, "insertions": insertions,
            "summary": {"reference_words": total, **counts, "inserted_words": len(ins),
                        "word_match_ratio": round(counts["matched"] / total, 3) if total else None,
                        "lines_aligned": sum(1 for r in lines.values() if r["status"] == "aligned"),
                        "lines_uncertain": sum(1 for r in lines.values() if r["status"] == "uncertain"),
                        "lines_unmatched": sum(1 for r in lines.values() if r["status"] == "unmatched")}}


def windows_for_refinement(doc, res, duration, pad=0.6, max_gap=30.0):
    """Audio windows for forced re-alignment of the known text. Aligned and
    uncertain lines use their own span (+pad). Unmatched lines get the gap
    between the neighbouring timed lines, only if that gap is bounded and
    shorter than ``max_gap`` (no window = stays unmatched)."""
    out = []
    lines = doc["lines"]
    timed = [(k, res["lines"][ln["id"]]) for k, ln in enumerate(lines) if res["lines"][ln["id"]]["start"] is not None]
    for k, ln in enumerate(lines):
        r = res["lines"][ln["id"]]
        if not ln["words"]:
            continue
        if r["start"] is not None:
            out.append({"line_id": ln["id"], "start": max(0.0, r["start"] - pad), "end": min(duration, r["end"] + pad),
                        "basis": "matched_span"})
            continue
        before = [t for t in timed if t[0] < k]
        after = [t for t in timed if t[0] > k]
        if not before or not after:
            continue
        a, b = before[-1][1]["end"], after[0][1]["start"]
        if a is None or b is None or b - a < 0.3 or b - a > max_gap:
            continue
        out.append({"line_id": ln["id"], "start": max(0.0, a - 0.2), "end": min(duration, b + 0.2), "basis": "gap_between_neighbours"})
    return out
