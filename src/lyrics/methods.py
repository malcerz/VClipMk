"""Post-processing of the raw worker outputs into per-line results, and the
combination / comparison of method A (faster-whisper + WhisperX) and
method B (stable-ts).

Result shape for every method (``lines`` keyed by line id)::

    {"line_id", "start", "end", "status", "words": [{"id", "text", "start",
     "end", "timing", "score"}], "match_ratio", "heuristic_confidence",
     "recognized_text", "flags": [...], "method"}

``status`` is one of aligned / uncertain / unmatched (manual is set by the
GUI). A word without a reliable time keeps ``start``/``end`` = None. All
confidences are heuristics, not calibrated probabilities.
"""
from src.lyrics.matching import align_sequences, similarity
from src.lyrics.text import tokenize

# method A: windowed forced alignment of the known text (wav2vec2 CTC score)
A_REFINE_MIN_SCORE = 0.30
A_REFINE_MAX_SHIFT = 0.60      # median |refined - recognised| per line above this -> keep recognised times
A_GAP_MIN_COVER = 0.60
A_GAP_MIN_MEAN = 0.50
# method B: stable-ts word reliability
B_MIN_PROB = 0.35
B_MIN_DUR = 0.04
LINE_ALIGNED_RATIO = 0.60
DISAGREE_SECONDS = 0.50

THRESHOLDS = {"A_REFINE_MIN_SCORE": A_REFINE_MIN_SCORE, "A_REFINE_MAX_SHIFT": A_REFINE_MAX_SHIFT,
              "A_GAP_MIN_COVER": A_GAP_MIN_COVER, "A_GAP_MIN_MEAN": A_GAP_MIN_MEAN, "B_MIN_PROB": B_MIN_PROB,
              "B_MIN_DUR": B_MIN_DUR, "LINE_ALIGNED_RATIO": LINE_ALIGNED_RATIO, "DISAGREE_SECONDS": DISAGREE_SECONDS,
              "SOURCE_MIX_MARGIN": 0.05}


def _fold_words(items, key):
    """Tokenise worker words (which keep punctuation) to folded tokens, one
    token list per item; returns flat [(item_index, fold)]."""
    flat = []
    for k, it in enumerate(items):
        for t in tokenize(it.get(key) or ""):
            flat.append((k, t["fold"]))
    return flat


def _map_to_reference(ref_words, items, key="word"):
    """Map worker word items onto reference words by DP; returns
    {ref_word_index: item_index} for similar pairs."""
    flat = _fold_words(items, key)
    pairs = align_sequences([w["fold"] for w in ref_words], [f for _, f in flat])
    out = {}
    for i, j in pairs:
        if i is None or j is None:
            continue
        if similarity(ref_words[i]["fold"], flat[j][1]) >= 0.5:
            out.setdefault(i, flat[j][0])
    return out


def _line_bounds(words):
    timed = [w for w in words if w["start"] is not None]
    if not timed:
        return None, None
    return min(w["start"] for w in timed), max(w["end"] for w in timed)


def _monotonic(doc, lines):
    prev = None
    for ln in doc["lines"]:
        r = lines.get(ln["id"])
        if not r or r["start"] is None:
            continue
        if prev is not None and r["start"] < prev - 0.05:
            if r["status"] == "aligned":
                r["status"] = "uncertain"
            if "non_monotonic" not in r["flags"]:
                r["flags"].append("non_monotonic")
        else:
            prev = r["start"]


# ------------------------------------------------------------------ method A
def finalize_a(doc, a):
    """Method A: recognised-word matches (``match``) refined by windowed
    forced alignment of the known text. Lines that were only placed in a gap
    between neighbours are at most ``uncertain`` (flag forced_in_gap)."""
    m = a["match"]
    refined = a.get("refined") or {}
    lines = {}
    for ln in doc["lines"]:
        lid = ln["id"]
        r = m["lines"][lid]
        words = [{"id": w["id"], "text": w["text"], "start": w["start"], "end": w["end"],
                  "timing": "recognized_match" if w["status"] == "matched" else None,
                  "score": w.get("probability"), "match_status": w["status"], "hyp": w.get("hyp")} for w in r["words"]]
        flags = list(r.get("flags", []))
        status = r["status"]
        rf = refined.get(lid) or {}
        rw = rf.get("words") or []
        if rw and ln["words"]:
            idx = _map_to_reference(ln["words"], rw)
            cand = {}
            for i, k in idx.items():
                x = rw[k]
                if x.get("start") is not None and (x.get("score") or 0) >= A_REFINE_MIN_SCORE and x["end"] >= x["start"]:
                    cand[i] = x
            basis = (rf.get("window") or {}).get("basis")
            if basis == "matched_span" and cand:
                shifts = sorted(abs(cand[i]["start"] - words[i]["start"]) for i in cand if words[i]["start"] is not None)
                med = shifts[len(shifts) // 2] if shifts else None
                if med is not None and med > A_REFINE_MAX_SHIFT:
                    flags.append("refine_disagreement")
                else:
                    # Benchmark (JamendoLyrics): recognised word starts are more accurate than the
                    # windowed forced alignment, whose ends are better. Keep recognised starts,
                    # take forced ends, and fill words the recogniser missed.
                    for i, x in cand.items():
                        if words[i]["timing"] == "recognized_match":
                            if float(x["end"]) > words[i]["start"]:
                                words[i].update(end=round(float(x["end"]), 3), timing="recognized_start+forced_end")
                        else:
                            words[i].update(start=round(float(x["start"]), 3), end=round(float(x["end"]), 3),
                                            timing="forced_in_window", score=x.get("score"))
                    flags.append("refined_in_window")
            elif basis == "gap_between_neighbours" and status == "unmatched":
                cover = len(cand) / len(ln["words"])
                mean = sum(x.get("score") or 0 for x in cand.values()) / max(1, len(cand))
                if cover >= A_GAP_MIN_COVER and mean >= A_GAP_MIN_MEAN:
                    for i, x in cand.items():
                        words[i].update(start=round(float(x["start"]), 3), end=round(float(x["end"]), 3),
                                        timing="forced_in_gap", score=x.get("score"))
                    status = "uncertain"
                    flags.append("forced_in_gap")
                else:
                    flags.append("gap_alignment_rejected")
        start, end = _line_bounds(words)
        lines[lid] = {"line_id": lid, "start": start, "end": end, "status": status if start is not None else "unmatched",
                      "words": words, "match_ratio": r["match_ratio"], "heuristic_confidence": r["heuristic_confidence"],
                      "recognized_text": r["recognized_text"], "flags": flags, "method": "A"}
    _monotonic(doc, lines)
    return {"lines": lines, "insertions": m["insertions"], "summary": summarize(lines, extra=m["summary"])}


# ------------------------------------------------------------------ method B
def finalize_b(doc, b):
    """Method B: stable-ts forced alignment. Words with near-zero duration or
    low probability are left untimed; line status from the share of reliable
    words."""
    by_id = {ln["id"]: ln for ln in doc["lines"]}
    lines = {}
    for res in b.get("results", []):
        if res.get("error") or res.get("failed"):
            for lid in (res.get("window") or {}).get("line_ids", []):
                lines.setdefault(lid, None)
            continue
        ids = res["line_ids"]
        ref = [(lid, k, w) for lid in ids for k, w in enumerate(by_id[lid]["words"])]
        items = res["words"]
        idx = _map_to_reference([w for _, _, w in ref], items)
        for lid in ids:
            if lines.get(lid) is not None:
                continue  # first window covering a line wins
            ln = by_id[lid]
            words = []
            for i, (l2, k, w) in enumerate(ref):
                if l2 != lid:
                    continue
                x = items[idx[i]] if i in idx else None
                ok = (x is not None and (x.get("probability") or 0) >= B_MIN_PROB
                      and (x["end"] - x["start"]) >= B_MIN_DUR)
                words.append({"id": w["id"], "text": w["text"], "start": round(x["start"], 3) if ok else None,
                              "end": round(x["end"], 3) if ok else None, "timing": "forced_text" if ok else None,
                              "score": round(x.get("probability") or 0, 3) if x else None,
                              "rejected": None if ok else ("not_returned" if x is None else
                                                           ("low_probability" if (x.get("probability") or 0) < B_MIN_PROB else "zero_duration"))})
            rel = sum(1 for w in words if w["start"] is not None)
            total = len(words)
            ratio = rel / total if total else 0.0
            probs = [w["score"] for w in words if w["score"] is not None]
            start, end = _line_bounds(words)
            if total and ratio >= LINE_ALIGNED_RATIO and rel >= min(2, total):
                status = "aligned"
            elif rel:
                status = "uncertain"
            else:
                status = "unmatched"
            lines[lid] = {"line_id": lid, "start": start, "end": end, "status": status, "words": words,
                          "match_ratio": round(ratio, 3),
                          "heuristic_confidence": round(ratio * (sum(probs) / len(probs) if probs else 0), 3),
                          "recognized_text": None, "flags": [], "method": "B",
                          "window": res.get("window") if b.get("windowed") else None}
    for ln in doc["lines"]:
        if lines.get(ln["id"]) is None:
            lines[ln["id"]] = {"line_id": ln["id"], "start": None, "end": None, "status": "unmatched",
                               "words": [{"id": w["id"], "text": w["text"], "start": None, "end": None, "timing": None,
                                          "score": None} for w in ln["words"]],
                               "match_ratio": 0.0, "heuristic_confidence": 0.0, "recognized_text": None,
                               "flags": ["not_in_any_window"] if b.get("windowed") else [], "method": "B"}
    _monotonic(doc, lines)
    return {"lines": lines, "summary": summarize(lines)}


# ------------------------------------------------------- comparison / auto
def compare(doc, A, B, tol=DISAGREE_SECONDS):
    """Per-line disagreement between two finalized results."""
    out = {}
    for ln in doc["lines"]:
        a, b = A["lines"][ln["id"]], B["lines"][ln["id"]]
        d = {"start_diff": None, "end_diff": None, "disagree": False, "status_a": a["status"], "status_b": b["status"]}
        if a["start"] is not None and b["start"] is not None:
            d["start_diff"] = round(b["start"] - a["start"], 3)
            d["end_diff"] = round(b["end"] - a["end"], 3)
            d["disagree"] = abs(d["start_diff"]) > tol
        elif (a["status"] == "aligned") != (b["status"] == "aligned"):
            d["disagree"] = True
        out[ln["id"]] = d
    return out


def combine(doc, A, B, primary="A", tol=DISAGREE_SECONDS, require_agreement=True):
    """Automatic mode: A (recognition-backed) gives the timing, B verifies
    it. With ``require_agreement`` a line is ``aligned`` only when both
    methods aligned it and their starts agree within ``tol``; otherwise it is
    ``uncertain`` (times kept for review). A line found by one method only is
    at most ``uncertain``."""
    P, S = (A, B) if primary == "A" else (B, A)
    cmp_ = compare(doc, A, B, tol)
    lines = {}
    for ln in doc["lines"]:
        lid = ln["id"]
        p, s, c = P["lines"][lid], S["lines"][lid], cmp_[lid]
        flags = list(p["flags"])
        contradict = c["start_diff"] is not None and abs(c["start_diff"]) > tol
        if p["status"] == "aligned":
            confirmed = s["status"] == "aligned" and not contradict
            base, status = p, ("aligned" if (confirmed or (not require_agreement and not contradict)) else "uncertain")
            if not confirmed and not contradict:
                flags.append("not_confirmed_by_second_method")
            src = primary + ("+" + ("B" if primary == "A" else "A") if s["status"] == "aligned" and not contradict else "")
        elif p["status"] == "uncertain":
            base, status, src = p, "uncertain", primary
        elif s["start"] is not None:
            base, status, src = s, "uncertain", ("B" if primary == "A" else "A")
            flags = list(s["flags"]) + ["single_method_only"]
        else:
            base, status, src = p, "unmatched", None
        if contradict:
            flags.append("method_disagreement")
        lines[lid] = {**base, "status": status if base["start"] is not None else "unmatched", "flags": flags,
                      "method": "auto", "timing_source": src, "comparison": c}
    _monotonic(doc, lines)
    return {"lines": lines, "summary": summarize(lines)}


SOURCE_MIX_MARGIN = 0.05


def choose_source(ratios):
    """Automatic source: separated vocals unless the original mix matches the
    supplied text clearly better (word match ratio higher by more than
    SOURCE_MIX_MARGIN). On JamendoLyrics vocals gave lower line-start errors
    than the mix, and picking the plain maximum was worse than always vocals."""
    v, m = ratios.get("vocals"), ratios.get("mix")
    if v is None:
        return "mix"
    if m is not None and m - v > SOURCE_MIX_MARGIN:
        return "mix"
    return "vocals"


def summarize(lines, extra=None):
    vals = list(lines.values())
    words = [w for r in vals for w in r["words"]]
    out = {"lines": len(vals), "aligned": sum(r["status"] == "aligned" for r in vals),
           "uncertain": sum(r["status"] == "uncertain" for r in vals),
           "unmatched": sum(r["status"] == "unmatched" for r in vals),
           "manual": sum(r["status"] == "manual" for r in vals),
           "words": len(words), "words_timed": sum(w["start"] is not None for w in words)}
    if extra:
        out["recognition_match"] = extra
    return out
