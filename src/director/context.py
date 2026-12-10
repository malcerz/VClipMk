"""P3 inputs: original audio, analysis.json (P1), lyrics_alignment.json (P2),
original lyrics text and the user's directions.

Line timing tiers:
* ``anchor``       — aligned / manual lines: reliable narrative anchors;
* ``approximate``  — uncertain lines: approximate time context, may need correction;
* ``meaning_only`` — unmatched lines (or no P2 at all): meaning of the whole
  song, no time is ever invented for them.

``global_offset_seconds`` (P2) is applied exactly once, here: P2 keeps raw
times in ``lines[].start/end`` and applies the offset only in its LRC/SRT/CSV
exports, so P3 reads the JSON (never the LRC/SRT) and adds the offset once.
"""
import hashlib
import json
from pathlib import Path

from src import paths

TIER = {"aligned": "anchor", "manual": "anchor", "uncertain": "approximate", "unmatched": "meaning_only"}
INSTRUMENTAL_TYPES = {"inst", "intro", "outro", "silence", "instrumental", "solo", "break"}


def _sha_text(t):
    return hashlib.sha256((t or "").encode("utf-8")).hexdigest()


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:16]


def unreliable_from_analysis(analysis):
    """Same rule as P2 link_p1 (used when there is no P2 result)."""
    rv = analysis.get("rhythm_verification") or {}
    out = [{"start": r["start"], "end": r["end"], "reason": "double_time_or_extra_detections"}
           for r in (rv.get("possible_extra_detections") or []) if "start" in r and "end" in r]
    for r in rv.get("possible_missed_detections") or []:
        if r.get("after_beat_at") is not None and r.get("gap_seconds") is not None:
            out.append({"start": r["after_beat_at"], "end": round(r["after_beat_at"] + r["gap_seconds"], 3),
                        "reason": "possible_missed_detections"})
    return out


def load_inputs(audio_path, analysis, alignment=None, lyrics_text=None, directions=None, project_dir=None):
    """Build the director context. ``analysis`` / ``alignment`` are dicts (already loaded)."""
    from src.lyrics.pipeline import analysis_id
    from src.lyrics.text import parse
    from src.lyrics import vocal_timeline as VT
    warnings, needs_update = [], []
    sha = paths.sha256_file(audio_path)
    a_sha = (analysis.get("audio") or {}).get("sha256")
    if a_sha != sha:
        raise ValueError("analysis.json (P1) dotyczy innego pliku audio (SHA-256 się nie zgadza).")
    duration = float((analysis.get("audio") or {}).get("duration_seconds") or analysis["analysis_facts"]["duration_seconds"])
    p1 = {"analysis_id": analysis_id(analysis), "schema_version": analysis.get("schema_version"),
          "application_version": analysis.get("application_version"), "created_at": analysis.get("created_at"),
          "audio_sha256_matches": True}
    p2 = None
    offset = 0.0
    lines, stanzas = [], []
    text = lyrics_text
    if alignment:
        al_sha = (alignment.get("audio") or {}).get("sha256")
        if al_sha != sha:
            warnings.append("lyrics_alignment.json dotyczy innego pliku audio — synchronizacja P2 pominięta.")
            alignment = None
    if alignment:
        offset = float(alignment.get("global_offset_seconds") or 0.0)
        orig = alignment["lyrics"]["original_text"]
        p1_link = alignment.get("p1_analysis") or {}
        p2 = {"schema_version": alignment.get("schema_version"), "application_version": alignment.get("application_version"),
              "created_at": alignment.get("created_at"), "text_sha256": alignment["lyrics"].get("text_sha256"),
              "global_offset_seconds": offset, "offset_applied": "raz, przy wczytaniu: czas = start z JSON + global_offset_seconds",
              "p1_analysis_id": p1_link.get("analysis_id"), "audio_sha256_matches": True,
              "manual_corrections": len(alignment.get("manual_corrections") or []),
              "fingerprint": fingerprint([[ln["id"], ln.get("start"), ln.get("end"), ln.get("status")] for ln in alignment["lines"]] + [offset])}
        if p1_link.get("analysis_id") and p1_link.get("analysis_id") != p1["analysis_id"]:
            warnings.append("Synchronizacja P2 była liczona dla innej wersji analizy P1 (analysis_id) — powiązania segmentów orientacyjne.")
            needs_update.append("lyrics_alignment")
        if text is not None and _sha_text(text.strip()) != _sha_text(orig.strip()):
            warnings.append("Tekst piosenki zmieniono po synchronizacji P2 — czasy wersów nieaktualne; wersy traktowane jako kontekst znaczeniowy.")
            needs_update.append("lyrics_alignment")
            alignment_lines = None
        else:
            alignment_lines = alignment["lines"]
            text = orig
        if alignment_lines is not None:
            stanzas = alignment.get("stanzas") or []
            for ln in alignment_lines:
                tier = TIER.get(ln.get("status"), "meaning_only")
                st = ln.get("start") if tier != "meaning_only" else None
                en = ln.get("end") if tier != "meaning_only" else None
                lines.append({"id": ln["id"], "stanza_id": ln.get("stanza_id"), "text": ln["text"], "status": ln.get("status"),
                              "tier": tier if st is not None else "meaning_only",
                              "start": None if st is None else round(max(0.0, st + offset), 3),
                              "end": None if en is None else round(max(0.0, en + offset), 3),
                              "repeat_group": ln.get("repeat_group"), "flags": ln.get("flags") or []})
    if not lines and text and text.strip():
        doc = parse(text)
        stanzas = doc["stanzas"]
        for ln in doc["lines"]:
            lines.append({"id": ln["id"], "stanza_id": ln["stanza_id"], "text": ln["text"], "status": None,
                          "tier": "meaning_only", "start": None, "end": None, "repeat_group": ln.get("repeat_group"), "flags": []})
        if alignment is None:
            warnings.append("Brak synchronizacji P2 — scenariusz oparty na P1 i ogólnym znaczeniu tekstu (bez czasów wersów).")
    segs_src = (analysis.get("segments_detailed") or {}).get("items") or []
    if not segs_src:
        segs_src = [{"id": f"S{s['index']:02d}", "type": s.get("label"), **s} for s in (analysis.get("sections") or {}).get("items") or []]
    segments_source = "P1"
    if not segs_src:
        # 1.0.2: no music segments (SongFormer skipped / failed): an explicitly marked deterministic split on the
        # measured bar grid. Never presented as SongFormer output (type "segment", ids F01…, source "fallback").
        segs_src, info = fallback_segments(analysis, duration)
        segments_source = "fallback"
        sf = ((analysis.get("model_metadata") or {}).get("SongFormer") or {}).get("status") or "brak"
        warnings.append(f"Analiza muzyki nie dostarczyła segmentów (SongFormer: {sf}) — zastosowano jawnie oznaczony "
                        f"deterministyczny podział zastępczy: {info}.")
    segments = []
    for s in segs_src:
        mf = s.get("music_flamingo") or {}
        ans = mf.get("answers_en") or {}
        segments.append({"id": s["id"], "type": s.get("type"), "start": round(s["start"], 3), "end": round(s["end"], 3),
                         "energy": s.get("energy_mean_relative"), "energy_max": s.get("energy_max_relative"),
                         "trend": s.get("intensity_trend"), "bpm": s.get("local_bpm"), "silent": s.get("silent", False),
                         "mood_en": (ans.get("mood") or "")[:240] if isinstance(ans.get("mood"), str) else None,
                         **({"source": "fallback"} if segments_source == "fallback" else {})})
    for ln in lines:
        if ln["start"] is not None:
            ln["segment_ids"] = [s["id"] for s in segments if s["start"] < (ln["end"] or ln["start"]) and ln["start"] < s["end"]]
        else:
            ln["segment_ids"] = []
    if alignment and alignment.get("rhythm_unreliable_regions") is not None:
        unreliable = alignment["rhythm_unreliable_regions"]
    else:
        unreliable = unreliable_from_analysis(analysis)
    if alignment and alignment.get("instrumental_regions") is not None:
        instrumental = [{"start": r["start"] + offset, "end": r["end"] + offset, "source": "P2 (energia wokalu)"} for r in alignment["instrumental_regions"]]
    else:
        instrumental = [{"start": s["start"], "end": s["end"], "source": "P1 (typ segmentu)"} for s in segments
                        if (s["type"] or "").lower() in INSTRUMENTAL_TYPES]
    has_text = bool(text and text.strip())
    tiers = {t: sum(1 for ln in lines if ln["tier"] == t) for t in ("anchor", "approximate", "meaning_only")}
    pdir = Path(project_dir) if project_dir else paths.project_dir(audio_path, sha256=sha)
    if pdir.exists():
        try:
            vtl = VT.load_or_build(pdir, analysis=analysis, alignment=alignment)
        except (OSError, ValueError, json.JSONDecodeError):
            # Only fall back on unreadable/corrupted cache files; never mask programming errors (NameError/TypeError/...)
            vtl = VT.build_vocal_timeline(pdir, analysis=analysis, alignment=alignment, save=False)
    else:
        vtl = VT.build_vocal_timeline(pdir, analysis=analysis, alignment=alignment, save=False)
    ctx = {
        "audio": {"path": str(audio_path), "name": Path(audio_path).name, "sha256": sha, "duration_seconds": duration},
        "duration": duration,
        "p1": p1, "p2": p2,
        "vocal_timeline": vtl,
        "lyrics": {"has_text": has_text, "text_sha256": _sha_text(text) if has_text else None, "lines": len(lines),
                   "tiers": tiers, "language": (alignment or {}).get("language", {}).get("value") if alignment else None},
        "original_text": text if has_text else "",
        "lines": lines, "stanzas": stanzas, "segments": segments, "segments_source": segments_source,
        "beats": (analysis.get("beats") or {}).get("items") or [],
        "downbeats": (analysis.get("downbeats") or {}).get("items") or [],
        "strong_accents": analysis.get("strong_accents") or [],
        "cut_candidates": (analysis.get("cut_candidates") or {}).get("items") or [],
        "energy_windows": (analysis.get("energy_curve") or {}).get("windows") or [],
        "rhythm_unreliable_regions": unreliable,
        "instrumental_regions": instrumental,
        "production_constraints": analysis.get("production_constraints") or {},
        "facts": {"bpm": (analysis.get("analysis_facts") or {}).get("bpm_median_interval"),
                  "meter": (analysis.get("analysis_facts") or {}).get("meter_beats_per_bar"),
                  "key": (analysis.get("analysis_facts") or {}).get("key_estimate_dsp"),
                  "genre_en": _val(analysis.get("genre"), "en"), "mood_en": _val(analysis.get("mood"), "en")},
        "directions": directions or {},
        "warnings": warnings, "needs_update": needs_update,
    }
    fp = {"audio": sha, "p1": p1["analysis_id"], "p2": (p2 or {}).get("fingerprint"), "text": ctx["lyrics"]["text_sha256"]}
    if segments_source != "P1":  # only then: fingerprints of projects with real P1 segments stay unchanged
        fp["segments"] = [segments_source, FALLBACK_VERSION, [[s["id"], s["start"], s["end"]] for s in segments]]
    ctx["inputs_fingerprint"] = fingerprint(fp)
    return ctx


FALLBACK_VERSION = 1


def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def fallback_segments(analysis, duration):
    """Deterministic segments when P1 has no sections: phrases of 2/4/8/16 bars on the measured downbeat grid
    (beats / 4 when there are no downbeats, a fixed 10 s grid when there is no rhythm at all), so that a phrase
    lasts about 8–16 s. A tail shorter than half a phrase joins the previous segment. Energy, trend and local BPM
    come from the measured Librosa RMS curve and Beat This! beats. Returns (items, description_pl)."""
    duration = float(duration)
    downs = sorted(float(x) for x in (analysis.get("downbeats") or {}).get("items") or [] if 0.0 <= float(x) < duration)
    beats = sorted(float(x) for x in (analysis.get("beats") or {}).get("items") or [] if 0.0 <= float(x) < duration)
    if len(downs) < 4 and len(beats) >= 16:
        downs = beats[::4]
    if len(downs) >= 4:
        bar = sorted(b - a for a, b in zip(downs, downs[1:]))[len(downs) // 2]
        n = min((2, 4, 8, 16), key=lambda k: abs(k * bar - 12.0))
        cuts = [downs[i] for i in range(n, len(downs), n)]
        how = f"co {n} taktów (siatka taktów z analizy rytmu, takt ≈ {bar:.2f} s)"
        min_len = 0.5 * n * bar
    else:
        cuts = [float(t) for t in range(10, int(duration), 10)]
        how = "co 10 s (brak siatki rytmu)"
        min_len = 5.0
    bounds = [0.0] + [c for c in cuts if 1.0 < c < duration - 1.0] + [duration]
    if len(bounds) > 2 and bounds[-1] - bounds[-2] < min_len:
        del bounds[-2]
    ec = analysis.get("energy_curve") or {}
    ts, rms = ec.get("time_seconds") or [], ec.get("rms") or []
    top = max(rms) if rms else 0.0
    en = [v / top for v in rms] if top > 0 else []  # RMS relative to the loudest moment of the song
    items = []
    for i, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
        e = [v for t, v in zip(ts, en) if a <= t < b]
        mid = (a + b) / 2
        e1, e2 = _mean([v for t, v in zip(ts, en) if a <= t < mid]), _mean([v for t, v in zip(ts, en) if mid <= t < b])
        trend = "rising" if e2 > e1 * 1.25 else "falling" if e2 < e1 * 0.8 else "stable"
        bb = [x for x in beats if a <= x < b]
        bpm = round(60.0 / sorted(y - x for x, y in zip(bb, bb[1:]))[(len(bb) - 1) // 2], 1) if len(bb) >= 3 else None
        items.append({"id": f"F{i:02d}", "index": i, "start": round(a, 3), "end": round(b, 3), "duration": round(b - a, 3),
                      "type": "segment", "type_source": "fallback (deterministyczny podział zastępczy)",
                      "energy_mean_relative": round(_mean(e), 3) if e else None,
                      "energy_max_relative": round(max(e), 3) if e else None, "intensity_trend": trend if e else None,
                      "local_bpm": bpm, "silent": bool(e) and max(e) < 0.05})
    return items, f"{len(items)} segmentów {how}"


def _val(field, lang):
    if not isinstance(field, dict):
        return None
    v = field.get(lang)
    if isinstance(v, dict):
        return v.get("value")
    return v


def lines_for_prompt(ctx, max_chars=6000):
    """Lines with IDs and timing tier for the LLM (full original text, as P3 requires)."""
    out, n = [], 0
    for ln in ctx["lines"]:
        t = f"{ln['start']:.1f}s" if ln["start"] is not None else "—"
        row = f"{ln['id']} [{ln['tier']}, {t}, segm {','.join(ln['segment_ids']) or '—'}] {ln['text']}"
        n += len(row)
        if n > max_chars:
            out.append("… (dalsze wersy pominięte z powodu długości)")
            break
        out.append(row)
    return "\n".join(out)


def segments_for_prompt(ctx):
    rows = []
    for s in ctx["segments"]:
        lines = [ln["id"] for ln in ctx["lines"] if s["id"] in ln["segment_ids"]]
        rows.append(f"{s['id']} {s['type']} {s['start']:.1f}–{s['end']:.1f}s energia {s['energy'] if s['energy'] is not None else '?'}"
                    f" trend {s['trend'] or '?'}; wersy: {','.join(lines) or 'brak (instrumentalny lub niezsynchronizowany)'}")
    return "\n".join(rows)
