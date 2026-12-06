"""P2 lyrics alignment pipeline (runs in the main/GUI environment).

Every model runs sequentially in its own child process of the isolated
``environments/lyrics`` interpreter (same ``run_job`` protocol, cancel file,
hard kill after grace and NVML VRAM-release check as P1.2). Stages are
cached under ``cache/lyrics/<audio sha256>/``:

* separation   key: Demucs model + shifts (text independent)
* transcription key: source, Whisper model, compute type, language, VAD
* method A     key: transcription key + align model + text hash
* method B     key: source + text hash + windows

so a text change never repeats separation or transcription, and a single
line can be re-aligned in a window without touching the rest of the song.
"""
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from src import __version__
from src.lyrics import methods
from src.lyrics.audio import decode, vocal_activity, voice_character

ROOT = Path(__file__).resolve().parents[2]
LYRICS_PY = ROOT / "environments" / "lyrics" / "Scripts" / "python.exe"
WORKER = "src.workers.lyrics_jobs"
CACHE = ROOT / "cache" / "lyrics"
SCHEMA = "1.0.0"
STAGE_VERSION = "p2-1"
ALIGN_MODELS = {"pl": "jonatasgrosman/wav2vec2-large-xlsr-53-polish"}  # other languages: WhisperX defaults
MODES = {"auto": "Automatyczny", "A": "Faster Whisper + WhisperX", "B": "Stable-ts", "compare": "Porównanie obu"}
SOURCES = {"auto": "Automatyczne", "mix": "Oryginalny miks", "vocals": "Wyizolowany wokal"}


def file_sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def environment_status():
    return {"available": LYRICS_PY.exists(), "python": str(LYRICS_PY)}


def text_key(doc):
    body = "\n".join(f"{ln['id']}|{ln['text']}" for ln in doc["lines"])
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _sig(cfg):
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _job_doc(doc):
    """Minimal lyrics document sent to workers (no raw text duplication)."""
    return {"language": doc.get("language"), "stanzas": doc["stanzas"],
            "lines": [{k: ln[k] for k in ("id", "stanza_id", "text", "words")} for ln in doc["lines"]]}


class LyricsPipeline:
    def __init__(self, audio_path, doc, mode="auto", source="auto", compute_type="float16", demucs_model="htdemucs",
                 demucs_shifts=1, analysis=None, analysis_path=None, vad=False, cold=False, progress=None,
                 cancelled=None, log=None):
        self.path = Path(audio_path)
        self.doc = doc
        self.mode = mode
        self.source = source
        self.compute = compute_type
        self.demucs_model = demucs_model
        self.shifts = int(demucs_shifts)
        self.analysis = analysis
        self.analysis_path = analysis_path
        self.vad = vad
        self.cold = cold
        self._progress = progress or (lambda label, pct, eta=None: None)
        self.cancelled = cancelled or (lambda: False)
        self.log = log or (lambda s: None)
        self.warnings = []
        self.bench = {"stages": {}}
        self.sha = None

    # ------------------------------------------------------------ helpers
    def progress(self, label, pct, eta=None):
        self._progress(label, pct, eta)

    def check_cancel(self):
        if self.cancelled():
            raise InterruptedError("Synchronizacja anulowana przez użytkownika.")

    def cache_dir(self):
        d = CACHE / self.sha
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _cache(self, name, cfg):
        return self.cache_dir() / f"{name}-{_sig(cfg)}.json"

    def _job(self, job, label, lo, hi):
        from src.workers.process_runner import run_job
        if not LYRICS_PY.exists():
            raise RuntimeError(f"Brak środowiska lyrics ({LYRICS_PY}). Uruchom scripts/setup_lyrics_env.ps1.")

        def on_event(ev):
            if ev.get("event") == "progress":
                f = ev.get("fraction") or 0.0
                self.progress(ev.get("label") or label, lo + (hi - lo) * f, ev.get("eta_seconds"))
        self.progress(label, lo)
        result, report = run_job(job, on_event=on_event, cancelled=self.cancelled, label=label,
                                 python=str(LYRICS_PY), module=WORKER)
        self.check_cancel()
        return result, report

    def _stage(self, name, cfg, job, label, lo, hi):
        p = self._cache(name, cfg)
        if not self.cold and p.exists():
            try:
                value = json.loads(p.read_text(encoding="utf-8"))
                self.bench["stages"][label] = {"cache_hit": True}
                return value
            except (OSError, json.JSONDecodeError):
                pass
        result, report = self._job(job, label, lo, hi)
        result["_process"] = report
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
        self.bench["stages"][label] = stage_bench(result, report)
        return result

    # ------------------------------------------------------------- stages
    def separation(self, lo=5, hi=20):
        cfg = {"model": self.demucs_model, "shifts": self.shifts, "v": STAGE_VERSION}
        out = self.cache_dir() / f"sep-{self.demucs_model}-s{self.shifts}"
        meta = out / "meta.json"
        if not self.cold and meta.exists() and (out / "vocals.wav").exists() and (out / "accompaniment.wav").exists():
            self.bench["stages"]["Demucs"] = {"cache_hit": True}
            return json.loads(meta.read_text(encoding="utf-8"))
        res, rep = self._job({"type": "separate", "audio_path": str(self.path), "model": self.demucs_model,
                              "shifts": self.shifts, "out_dir": str(out)}, f"Demucs {self.demucs_model}", lo, hi)
        res["_process"] = rep
        res["config"] = cfg
        meta.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        self.bench["stages"]["Demucs"] = stage_bench(res, rep)
        return res

    def audio_for(self, source):
        if source == "mix":
            return str(self.path)
        return self.sep["files"]["vocals"]

    def transcription(self, source, lo, hi):
        cfg = {"source": source, "model": "large-v3", "compute": self.compute, "lang": self.doc.get("language"),
               "vad": self.vad, "sep": [self.demucs_model, self.shifts] if source == "vocals" else None, "v": STAGE_VERSION}
        job = {"type": "transcribe", "audio_path": self.audio_for(source), "language": self.doc.get("language"),
               "compute_type": self.compute, "vad": self.vad}
        r = self._stage(f"transcribe-{source}", cfg, job, f"Whisper Large V3 ({source}, {self.compute})", lo, hi)
        r["_cache_cfg"] = cfg
        return r

    def method_a(self, source, tr, lo, hi):
        lang = self.doc.get("language")
        cfg = {"tr": _sig(tr["_cache_cfg"]), "align_model": ALIGN_MODELS.get(lang), "text": text_key(self.doc), "v": STAGE_VERSION}
        job = {"type": "align_a", "audio_path": self.audio_for(source), "language": lang,
               "align_model": ALIGN_MODELS.get(lang), "lyrics": _job_doc(self.doc),
               "transcript": {"segments": [{k: s[k] for k in ("start", "end", "text")} for s in tr["segments"]]}}
        return self._stage(f"align_a-{source}", cfg, job, f"WhisperX ({source})", lo, hi)

    def method_b(self, source, windows, lo, hi):
        blocks = [{"start": w["start"], "end": w["end"], "line_ids": [w["line_id"]]} for w in windows] if windows else None
        cfg = {"source": source, "text": text_key(self.doc), "blocks": _sig(blocks) if blocks else "whole",
               "sep": [self.demucs_model, self.shifts] if source == "vocals" else None, "v": STAGE_VERSION}
        job = {"type": "stable_ts", "audio_path": self.audio_for(source), "language": self.doc.get("language"),
               "lyrics": _job_doc(self.doc), "windows": blocks}
        label = f"stable-ts ({source}, {'okna A' if blocks else 'cały tekst'})"
        r = self._stage(f"stable_ts-{source}-{'win' if blocks else 'whole'}", cfg, job, label, lo, hi)
        r["windowed"] = bool(blocks)
        return r

    # ---------------------------------------------------------------- run
    def run(self):
        from src.power import keep_awake
        with keep_awake() as active:
            self.bench["sleep_blocked_during_analysis"] = active
            return self._run()

    def _run(self):
        t0 = time.perf_counter()
        if not self.doc.get("has_text"):
            raise ValueError("Brak tekstu piosenki: synchronizacja wymaga tekstu (utwór instrumentalny lub tekst nie wczytany).")
        if not self.doc.get("language"):
            raise ValueError("Nie wykryto języka tekstu — wybierz język ręcznie.")
        self.progress("Haszowanie audio", 1)
        self.sha = file_sha256(self.path)
        self.check_cancel()
        need_sep = self.source in ("vocals", "auto")
        self.sep = self.separation() if need_sep else None
        sources = ["mix", "vocals"] if self.source == "auto" else [self.source]
        raw = {"A": {}, "B": {}}
        fin = {}
        if self.mode in ("auto", "A", "compare"):
            span = 50 / len(sources)
            for k, src in enumerate(sources):
                lo = 22 + k * span
                tr = self.transcription(src, lo, lo + span * 0.6)
                self.check_cancel()
                a = self.method_a(src, tr, lo + span * 0.6, lo + span)
                raw["A"][src] = {"transcription": tr, "align": a}
                fin[("A", src)] = methods.finalize_a(self.doc, a)
            chosen = methods.choose_source({s: fin[("A", s)]["summary"]["recognition_match"]["word_match_ratio"] or 0
                                            for s in sources})
        else:
            chosen = "vocals" if self.source == "auto" else self.source
        self.check_cancel()
        result_b = result_bw = None
        if self.mode in ("B", "compare"):
            b = self.method_b(chosen, None, 74, 86)
            raw["B"]["whole"] = b
            result_b = methods.finalize_b(self.doc, b)
        if self.mode in ("auto", "compare"):
            wins = raw["A"][chosen]["align"]["windows"]
            bw = self.method_b(chosen, wins, 86, 95)
            raw["B"]["windows"] = bw
            result_bw = methods.finalize_b(self.doc, bw)
        self.progress("Walidacja, wokal i powiązania z analizą P1", 96)
        if self.mode == "A":
            final = fin[("A", chosen)]
        elif self.mode == "B":
            final = result_b
        else:
            final = methods.combine(self.doc, fin[("A", chosen)], result_bw)
        per_method = {}
        for s in sources if self.mode != "B" else []:
            per_method[f"A_{s}"] = fin[("A", s)]
        if result_b:
            per_method[f"B_whole_{chosen}"] = result_b
        if result_bw:
            per_method[f"B_windows_{chosen}"] = result_bw
        comparison = None
        if self.mode == "compare" and result_b:
            comparison = {"A_vs_B_whole": methods.compare(self.doc, fin[("A", chosen)], result_b),
                          "A_vs_B_windows": methods.compare(self.doc, fin[("A", chosen)], result_bw)}
        self.bench["total_seconds"] = time.perf_counter() - t0
        out = build_output(self, final, per_method, raw, chosen, comparison)
        self.progress("Gotowe", 100)
        return out

    def realign_line(self, result, line_id, start, end, source=None):
        """Re-align one line inside [start, end] (both methods, windows only).
        Uses the cached separation; no new transcription of the song."""
        self.sha = self.sha or file_sha256(self.path)
        source = source or result["method"]["source_selected"]
        if source == "vocals":
            self.sep = self.separation(1, 10)
        lang = self.doc.get("language")
        win = [{"line_id": line_id, "start": max(0.0, start), "end": end, "basis": "manual_window"}]
        a, _ = self._job({"type": "align_a", "audio_path": self.audio_for(source), "language": lang,
                          "align_model": ALIGN_MODELS.get(lang), "lyrics": _job_doc(self.doc), "transcript": None,
                          "windows": win}, "WhisperX (okno linii)", 10, 50)
        b, _ = self._job({"type": "stable_ts", "audio_path": self.audio_for(source), "language": lang,
                          "lyrics": _job_doc(self.doc), "windows": [{"start": win[0]["start"], "end": end, "line_ids": [line_id]}]},
                         "stable-ts (okno linii)", 50, 95)
        b["windowed"] = True
        rb = methods.finalize_b(self.doc, b)["lines"][line_id]
        rf = (a.get("refined") or {}).get(line_id) or {}
        ln = next(x for x in self.doc["lines"] if x["id"] == line_id)
        words_a = [{"id": w["id"], "text": w["text"], "start": None, "end": None, "timing": None, "score": None} for w in ln["words"]]
        if rf.get("words"):
            idx = methods._map_to_reference(ln["words"], rf["words"])
            for i, k in idx.items():
                x = rf["words"][k]
                if x.get("start") is not None and (x.get("score") or 0) >= methods.A_REFINE_MIN_SCORE:
                    words_a[i].update(start=round(x["start"], 3), end=round(x["end"], 3), timing="forced_in_window", score=x["score"])
        sa, ea = methods._line_bounds(words_a)
        both = sa is not None and rb["start"] is not None
        diff = round(rb["start"] - sa, 3) if both else None
        agree = both and abs(diff) <= methods.DISAGREE_SECONDS
        timed_ratio = sum(w["start"] is not None for w in words_a) / max(1, len(words_a))
        if agree and timed_ratio >= methods.LINE_ALIGNED_RATIO:
            status = "aligned"
        elif sa is not None or rb["start"] is not None:
            status = "uncertain"
        else:
            status = "unmatched"
        base_words = words_a if sa is not None else rb["words"]
        s0, e0 = methods._line_bounds(base_words)
        self.progress("Gotowe", 100)
        flags = ["realigned_in_window"] + (["method_disagreement"] if both and not agree else [])
        return {"line_id": line_id, "start": s0, "end": e0, "status": status, "words": base_words, "flags": flags,
                "comparison": {"start_diff": diff, "disagree": bool(both and not agree)},
                "window": win[0]}


def stage_bench(result, report):
    child = (report or {}).get("child_sampler") or {}
    parent = (report or {}).get("parent_sampler") or {}
    return {"cache_hit": False, "load_seconds": result.get("load_seconds"), "inference_seconds": result.get("inference_seconds"),
            "rtf": result.get("rtf"), "wall_seconds": (report or {}).get("wall_seconds"),
            "peak_global_vram_bytes": parent.get("peak_global_vram_bytes"),
            "peak_process_vram_bytes": parent.get("peak_process_vram_nvml_bytes"),
            "peak_process_tree_rss_bytes": parent.get("peak_process_tree_rss_bytes") or child.get("peak_process_tree_rss_bytes"),
            "torch_memory": result.get("memory"),
            "global_vram_before_bytes": (report or {}).get("global_vram_before_bytes"),
            "vram_released": ((report or {}).get("vram_release") or {}).get("released"),
            "exit_code": (report or {}).get("exit_code")}


# ------------------------------------------------------------- validation
def _overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def validate(doc, final, insertions, vocals_path=None, analysis=None):
    """Adds heuristic flags: instrumental regions (separated vocal energy),
    words timed inside them, hallucinations, shouted/spoken vocals,
    drawn-out syllables, P1 segment links and rhythm warnings. Never moves
    any time."""
    out = {"instrumental_regions": [], "vocal_activity": None, "warnings": []}
    act = None
    if vocals_path and Path(vocals_path).exists():
        y = decode(vocals_path, sr=16000)
        act = vocal_activity(y, 16000)
        out["instrumental_regions"] = act["instrumental_regions"]
        out["vocal_activity"] = {k: act[k] for k in ("active_ratio", "threshold_rms", "vocal_p90_rms", "envelope_hop_seconds")}
    regions = out["instrumental_regions"]
    for ln in doc["lines"]:
        r = final["lines"][ln["id"]]
        if r["start"] is None:
            continue
        dur = max(1e-3, r["end"] - r["start"])
        inside = sum(_overlap(r["start"], r["end"], g["start"], g["end"]) for g in regions)
        if inside / dur > 0.6:
            r["flags"].append("in_instrumental_region")
            if r["status"] == "aligned":
                r["status"] = "uncertain"
        wd = [w["end"] - w["start"] for w in r["words"] if w["start"] is not None]
        med = sorted(wd)[len(wd) // 2] if wd else None
        for w in r["words"]:
            if w["start"] is not None and med and (w["end"] - w["start"]) > max(1.0, 3 * med):
                w.setdefault("flags", []).append("drawn_out")
                if "drawn_out_syllable" not in r["flags"]:
                    r["flags"].append("drawn_out_syllable")
        if act is not None and dur >= 0.4:
            vc = voice_character(y, 16000, r["start"], r["end"])
            if vc:
                r["voice"] = vc
                if vc["shouted_heuristic"]:
                    r["flags"].append("shouted_vocal")
                elif vc["spoken_heuristic"]:
                    r["flags"].append("spoken_vocal")
    for ins in insertions or []:
        if ins.get("start") is None:
            continue
        d = max(1e-3, (ins.get("end") or ins["start"]) - ins["start"])
        inside = sum(_overlap(ins["start"], ins.get("end") or ins["start"], g["start"], g["end"]) for g in regions)
        if inside / d > 0.6 and ins["kind"] == "extra_words":
            ins["kind"] = "hallucination_in_instrumental"
    if analysis:
        link_p1(doc, final, analysis, out)
    return out


def link_p1(doc, final, analysis, out):
    segs = (analysis.get("segments_detailed") or {}).get("items") or []
    beats = (analysis.get("beats") or {}).get("items") or []
    downs = (analysis.get("downbeats") or {}).get("items") or []
    rv = analysis.get("rhythm_verification") or {}
    unreliable = [{"start": r["start"], "end": r["end"], "reason": "double_time_or_extra_detections"}
                  for r in (rv.get("possible_extra_detections") or [])]
    for r in rv.get("possible_missed_detections") or []:  # {after_beat_at, gap_seconds, estimated_missing_beats}
        if r.get("after_beat_at") is not None and r.get("gap_seconds") is not None:
            unreliable.append({"start": r["after_beat_at"], "end": round(r["after_beat_at"] + r["gap_seconds"], 3),
                               "reason": "possible_missed_detections"})
        elif "start" in r and "end" in r:
            unreliable.append({"start": r["start"], "end": r["end"], "reason": "possible_missed_detections"})
    if rv.get("status") not in (None, "verified"):
        out["warnings"].append(f"Weryfikacja rytmu P1: status {rv.get('status')} — odniesienia do beatów orientacyjne.")
    out["rhythm_unreliable_regions"] = unreliable

    def nearest(ts, t):
        if not ts:
            return None
        import bisect
        i = bisect.bisect_left(ts, t)
        c = [x for x in ts[max(0, i - 1):i + 1]]
        b = min(c, key=lambda x: abs(x - t))
        return {"time": round(b, 3), "offset_seconds": round(t - b, 3)}
    for ln in doc["lines"]:
        r = final["lines"][ln["id"]]
        if r["start"] is None:
            r["p1"] = {"segments": []}
            continue
        r["p1"] = {
            "segments": [{"id": s["id"], "type": s.get("type"), "overlap_seconds": round(_overlap(r["start"], r["end"], s["start"], s["end"]), 3)}
                         for s in segs if _overlap(r["start"], r["end"], s["start"], s["end"]) > 0],
            "nearest_beat_to_start": nearest(beats, r["start"]),
            "nearest_downbeat_to_start": nearest(downs, r["start"]),
            "note": "Odniesienie informacyjne; czasy słów nie są przyciągane do beatów."}
        bad = [u for u in unreliable if _overlap(r["start"], r["end"], u["start"], u["end"]) > 0]
        if bad:
            r["flags"].append("rhythm_detection_unreliable")
            r["p1"]["rhythm_warnings"] = bad


def build_output(pipe, final, per_method, raw, chosen, comparison):
    doc = pipe.doc
    insertions = None
    if raw["A"].get(chosen):
        insertions = raw["A"][chosen]["align"]["match"]["insertions"]
    vocals = pipe.sep["files"]["vocals"] if pipe.sep else None
    val = validate(doc, final, insertions, vocals, pipe.analysis)
    final["summary"] = methods.summarize(final["lines"], extra=final["summary"].get("recognition_match"))
    stanza_out = []
    for st in doc["stanzas"]:
        ts = [final["lines"][i] for i in st["line_ids"]]
        timed = [r for r in ts if r["start"] is not None]
        stanza_out.append({**st, "start": min((r["start"] for r in timed), default=None),
                           "end": max((r["end"] for r in timed), default=None),
                           "lines_timed": len(timed), "lines_total": len(ts)})
    lines_out = []
    for ln in doc["lines"]:
        r = final["lines"][ln["id"]]
        lines_out.append({"id": ln["id"], "stanza_id": ln["stanza_id"], "index": ln["index"], "text": ln["text"],
                          "repeat_group": ln.get("repeat_group"), "occurrence": ln.get("occurrence"),
                          "repeat_of_line": ln.get("repeat_of_line"), **{k: v for k, v in r.items() if k != "line_id"}})
    tr = raw["A"].get(chosen, {}).get("transcription")
    p1 = None
    if pipe.analysis:
        a = pipe.analysis
        p1 = {"analysis_id": analysis_id(a), "schema_version": a.get("schema_version"), "created_at": a.get("created_at"),
              "audio_sha256_matches": (a.get("audio") or {}).get("sha256") == pipe.sha,
              "used_fields": ["sections", "segments_detailed", "beats", "downbeats", "strong_accents",
                              "rhythm_verification", "cut_candidates"]}
        if not p1["audio_sha256_matches"]:
            val["warnings"].append("Analiza P1 dotyczy innego pliku audio (inny SHA-256) — powiązania pominięte.")
    unidentified = [i for i in (insertions or []) if i["kind"] != "hallucination_phrase"]
    halluc = [i for i in (insertions or []) if i["kind"] in ("hallucination_phrase", "hallucination_in_instrumental")]
    warnings = pipe.warnings + val["warnings"]
    if pipe.sep is None and pipe.source != "mix":
        warnings.append("Brak separacji wokalu — detekcja partii instrumentalnych niedostępna.")
    return {
        "schema_version": SCHEMA, "application_version": __version__, "created_at": datetime.now(timezone.utc).isoformat(),
        "time_reference": "Sekundy od początku oryginalnego pliku audio (dekodowanie FFmpeg, ta sama oś co analiza P1).",
        "audio": {"name": pipe.path.name, "path": str(pipe.path), "sha256": pipe.sha,
                  "duration_seconds": (pipe.sep or {}).get("duration_seconds") or (tr or {}).get("duration_seconds")},
        "p1_analysis": p1,
        "language": {"value": doc.get("language"), "source": doc.get("language_source"), "scores": doc.get("language_scores")},
        "lyrics": {"format": doc.get("format"), "text_sha256": doc.get("text_sha256"), "original_text": doc.get("raw_text"),
                   "authoritative": "original_text",
                   "note": "Tekst oryginalny jest źródłem nadrzędnym; transkrypcja Whisper służy wyłącznie do umiejscowienia go w czasie."},
        "transcription": {"source": chosen, "language_detected": (tr or {}).get("language"),
                          "language_probability": (tr or {}).get("language_probability"),
                          "text": " ".join(s["text"] for s in (tr or {}).get("segments", [])) if tr else None,
                          "segments": (tr or {}).get("segments")} if tr else None,
        "method": {"mode": pipe.mode, "mode_label": MODES.get(pipe.mode), "source_requested": pipe.source,
                   "source_selected": chosen, "source_selection_rule":
                       "Tryb auto: wyizolowany wokal, chyba że miks ma wyraźnie wyższy (> 5 p.p.) odsetek słów tekstu dopasowanych do transkrypcji." if pipe.source == "auto" else None,
                   "thresholds": methods.THRESHOLDS,
                   "confidence_note": "heuristic_confidence to heurystyka (odsetek dopasowanych słów × średnie prawdopodobieństwo), nie skalibrowane prawdopodobieństwo."},
        "models": model_metadata(pipe, raw),
        "separation": {"model": pipe.sep.get("model"), "shifts": pipe.shifts, "files": pipe.sep.get("files"),
                       "sample_rate": pipe.sep.get("sample_rate"), "samples": pipe.sep.get("samples"),
                       "note": "Pliki pomocnicze w cache; oryginalne audio nie jest modyfikowane."} if pipe.sep else None,
        "summary": final["summary"],
        "stanzas": stanza_out,
        "lines": lines_out,
        "methods": {k: {"summary": v["summary"], "lines": {lid: {x: r.get(x) for x in ("start", "end", "status", "match_ratio", "flags")}
                                                             for lid, r in v["lines"].items()}} for k, v in per_method.items()},
        "method_comparison": comparison,
        "instrumental_regions": val["instrumental_regions"],
        "vocal_activity": val["vocal_activity"],
        "rhythm_unreliable_regions": val.get("rhythm_unreliable_regions"),
        "unidentified_fragments": unidentified,
        "hallucinations": halluc,
        "manual_corrections": [],
        "global_offset_seconds": 0.0,
        "benchmark": pipe.bench,
        "warnings": warnings,
    }


def analysis_id(a):
    return "p1-" + hashlib.sha256(f"{(a.get('audio') or {}).get('sha256')}|{a.get('created_at')}".encode()).hexdigest()[:16]


def model_metadata(pipe, raw):
    meta = {}
    if pipe.sep:
        meta["separation"] = {"engine": "Demucs", "model": pipe.sep.get("model"), "shifts": pipe.shifts, "torch": pipe.sep.get("torch"),
                              "license": "MIT", "output": "vocals.wav + accompaniment.wav (FLOAT WAV, pełna długość)"}
    for src, v in raw["A"].items():
        tr, al = v["transcription"], v["align"]
        meta[f"A_{src}"] = {"transcription": {"engine": "faster-whisper", "model": "Whisper Large V3", "compute_type": tr.get("compute_type"),
                                              "ctranslate2": tr.get("ctranslate2"), "vad": tr.get("vad"), "license": "MIT"},
                            "alignment": {"engine": "WhisperX", "align_model": al.get("align_model"), "license": "BSD-2-Clause (WhisperX); model wav2vec2: Apache-2.0"}}
    for k, v in raw["B"].items():
        meta[f"B_{k}"] = {"engine": "stable-ts", "version": v.get("stable_ts"), "model": "Whisper Large V3 (openai-whisper)",
                          "license": "MIT", "windowed": v.get("windowed")}
    return meta


# ------------------------------------------------------------- utilities
def load_analysis(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def apply_offset(t, offset):
    return None if t is None else round(t + offset, 3)
