"""Analysis pipeline: SongFormer -> segment bounds -> Librosa/Beat This! ->
Music Flamingo (track + segments) -> Qwen (translation/suggestions).

GPU models run in separate processes (Beat This!, Music Flamingo: Python
child; SongFormer: WSL2; Qwen: dedicated Ollama server). Every model result is
cached per audio hash, so re-analysing one segment re-runs only that segment.
"""
import time
from pathlib import Path

import numpy as np

from src import __version__
from src.audio.io import decode_audio
from src.analyzers.dsp.analyzer import analyze as run_dsp
from src.analyzers.segments import segment_stats
from src.analyzers.rhythm.verify import verify as verify_rhythm
from src.analyzers import cut_candidates
from src.project.cache import load as cache_load, save as cache_save
from src.project.result import build
from src.gpu.monitor import global_vram

MF_TRACK_CONFIG = {"model": "nvidia/music-flamingo-2601-hf", "revision": "main", "prompt_version": 4,
                   "auto_retry_draws": 2}
ALL_FIELDS = ("genre", "mood", "instruments", "vocals", "production", "dynamics", "summary")


class Pipeline:
    def __init__(self, path, engines, precision="auto", detailed_segments=False, fields=None,
                 segment_ids=None, sections_override=None, cold=False, progress=None, cancelled=None,
                 log=None, understanding_mode=None):
        self.path = Path(path)
        self.engines = set(engines)
        self.precision = precision
        self.detailed = detailed_segments
        self.fields = fields
        self.segment_ids = set(segment_ids) if segment_ids else None
        self.sections_override = sections_override
        self.cold = cold
        self.understanding_mode = understanding_mode  # None | "acestep" | "music_flamingo" | "auto"
        self._progress = progress or (lambda label, pct: None)
        self.cancelled = cancelled or (lambda: False)
        self.log = log or (lambda s: None)
        self.warnings = []
        self.bench = {"gpu_memory": {}}
        self.timeline = []

    def progress(self, label, pct):
        self.timeline.append({"t": round(time.perf_counter() - self.t0, 3), "label": label})
        self._progress(label, pct)

    def check_cancel(self):
        if self.cancelled():
            raise InterruptedError("Analiza anulowana przez użytkownika.")

    def cached(self, sha, engine, config, fn):
        if not self.cold:
            value = cache_load(sha, engine, config)
            if value is not None:
                return value, True
        value = fn()
        cache_save(sha, engine, config, value)
        return value, False

    # ---- stages -------------------------------------------------------
    def stage_beat_this(self, audio):
        from src.workers.process_runner import run_job

        def job():
            result, report = run_job({"type": "beat_this", "audio_path": str(audio.path)}, cancelled=self.cancelled,
                                     label="Beat This!")
            result["benchmark"]["process"] = report
            return result
        beat, hit = self.cached(audio.sha256, "beat_this", {"model": "final0", "version": "1.1.0", "dbn": False}, job)
        self.bench["Beat This!"] = {**(beat.get("benchmark") or {}), "cache_hit": hit}
        if not hit:
            self.bench["gpu_memory"]["Beat This!"] = beat["benchmark"].get("process")
        return beat

    def stage_songformer(self, audio):
        from src.analyzers.songformer.analyzer import analyze
        config = {"model": "ASLP-lab/SongFormer", "revision": "main", "torch": "2.9.1+cu128", "transformers": "4.51.1"}
        song, hit = self.cached(audio.sha256, "songformer", config, lambda: analyze(audio, cancelled=self.cancelled))
        self.bench["SongFormer"] = {**(song.get("benchmark") or {}), "cache_hit": hit}
        if not hit:
            self.bench["gpu_memory"]["SongFormer"] = song["benchmark"].get("process")
        return song

    def stage_acestep_understanding(self, audio):
        from src.analyzers.acestep_understanding import analyzer as ACE
        st = ACE.status()
        cfg = {"model": st.get("lm_model") or "acestep-5Hz-lm-1.7B", "dit": st.get("dit_model") or "acestep-v15-turbo", "v": 1}
        self.progress("ACE-Step 1.5 (5Hz LM) — szybka analiza muzyki z audio", 62)
        res, hit = self.cached(
            audio.sha256,
            "acestep_understanding",
            cfg,
            lambda: ACE.analyze(audio.path, measured_duration_s=audio.duration, cancelled=self.cancelled),
        )
        self.bench["ACE-Step"] = {**(res.get("benchmark") or {}), "cache_hit": hit, "codes_source": res.get("codes_source")}
        return res

    def stage_music_flamingo(self, audio, stats):
        from src.workers.process_runner import run_job
        from src.analyzers.music_flamingo.analyzer import SEGMENT_PROMPT_VERSION
        sha = audio.sha256
        track_cfg = {**MF_TRACK_CONFIG, "precision": self.precision}
        cached_track = None if self.cold else cache_load(sha, "music_flamingo_track", track_cfg)
        if self.fields:
            fields = list(self.fields)
        elif cached_track and cached_track.get("status") == "success":
            fields = []
        elif cached_track:
            fields = [f for f in ALL_FIELDS if f not in cached_track.get("answers", {})]
        else:
            fields = list(ALL_FIELDS)
        seg_results, todo = {}, []
        if self.detailed:
            for s in stats:
                if s["silent"]:
                    seg_results[s["id"]] = {"status": "skipped_silent", "segment_id": s["id"], "answers": {},
                                            "reason": "Segment cichy (średnie RMS < 5% p95 utworu); brak opisu zamiast opisu kontekstu."}
                    continue
                w = s["inference_window"]
                cfg = {"precision": self.precision, "prompt_version": SEGMENT_PROMPT_VERSION,
                       "start": round(w["start"], 3), "end": round(w["end"], 3)}
                forced = self.segment_ids is not None and s["id"] in self.segment_ids
                hit = None if (self.cold or forced) else cache_load(sha, "music_flamingo_segment", cfg)
                if hit is not None:
                    seg_results[s["id"]] = {**hit, "segment_id": s["id"], "cache_hit": True}
                elif self.segment_ids is None or forced:
                    todo.append({"id": s["id"], "window": w, "cache_key": cfg})
        track = cached_track
        mf_bench = {"cache_hit_track": not fields, "segments_cached": sum(1 for r in seg_results.values() if r.get("cache_hit")),
                    "segments_skipped_silent": sum(1 for r in seg_results.values() if r.get("status") == "skipped_silent"),
                    "segments_run": len(todo)}
        if fields or todo:
            done = {"n": 0}
            n_units = len(fields) + 5 * len(todo)

            def on_event(ev):
                if ev["event"] == "progress":
                    self._progress(ev["label"], 62 + int(20 * ev.get("fraction", 0)))
                elif ev["event"] == "segment":
                    cache_save(sha, "music_flamingo_segment", ev["key"], ev["result"])
                    done["n"] += 5
            self.progress(f"Music Flamingo — {len(fields)} pól utworu, {len(todo)} segmentów (jeden proces, model ładowany raz)", 62)
            result, report = run_job({"type": "music_flamingo", "audio_path": str(audio.path), "precision": self.precision,
                                      "fields": fields, "segments": todo}, on_event=on_event,
                                     cancelled=self.cancelled, label="Music Flamingo")
            self.bench["gpu_memory"]["Music Flamingo"] = {**report, "torch": result.get("memory")}
            mf_bench.update({"load_seconds": result.get("load_seconds"), "device": result.get("device"),
                             "precision": result.get("precision"), "process_wall_seconds": report["wall_seconds"],
                             **(result.get("memory") or {})})
            if result.get("track"):
                new = result["track"]
                if track and fields != list(ALL_FIELDS):
                    merged = {**track, "answers": {**track.get("answers", {}), **new["answers"]},
                              "attempts": {**track.get("attempts", {}), **new["attempts"]}}
                    merged["status"] = "success" if all(f in merged["answers"] for f in ALL_FIELDS) else "partial"
                    merged["benchmark"] = new["benchmark"]
                    track = merged
                else:
                    track = new
                cache_save(sha, "music_flamingo_track", track_cfg, track)
            for sid, res in (result.get("segments") or {}).items():
                seg_results[sid] = {**res, "cache_hit": False}
        self.bench["Music Flamingo"] = mf_bench
        if track and track.get("status") != "success":
            self.warnings.append(f"Music Flamingo (utwór): {track.get('status')} — brak pól: "
                                 + ", ".join(f for f in ALL_FIELDS if f not in track.get("answers", {})))
        for sid, r in seg_results.items():
            if r.get("status") not in ("success", "skipped_silent"):
                self.warnings.append(f"Music Flamingo segment {sid}: {r.get('status')}")
        return track, seg_results

    def stage_qwen(self, audio, facts, track, stats, seg_results):
        from src.llm import director
        sha = audio.sha256

        def get(key):
            return None if self.cold else cache_load(sha, "qwen", {"key": key})

        def put(key, value):
            cache_save(sha, "qwen", {"key": key}, value)
        segment_en = {sid: r.get("answers", {}) for sid, r in seg_results.items()}
        self.progress("Qwen3.5 9B — tłumaczenie i rekomendacje wizualne (po zwolnieniu GPU przez Music Flamingo)", 86)
        tr, cr, report = director.run(facts, (track or {}).get("answers", {}), stats, segment_en, get, put,
                                      cancelled=self.cancelled, log=self.log,
                                      only_segments=None)
        self.bench["Qwen"] = {k: report.get(k) for k in ("model", "runtime", "cache_hits", "wall_seconds")}
        self.bench["Qwen"]["calls"] = len(report.get("calls", []))
        self.bench["gpu_memory"]["Qwen"] = {k: report.get(k) for k in ("server", "sampler", "loaded_models_before_unload",
                                                                         "unloaded", "stopped_pids", "vram_release",
                                                                         "global_vram_before_bytes")}
        self.bench["Qwen_calls"] = report.get("calls")
        bad = [c for c in report.get("calls", []) if c["status"] != "valid"]
        if bad:
            self.warnings.append(f"Qwen: {len(bad)} odpowiedzi z uwagami walidacji (szczegóły w benchmark.Qwen_calls).")
        return tr, cr

    # ---- main ---------------------------------------------------------
    def run(self):
        """Run the analysis; Windows idle sleep is blocked for its duration
        (a sleep during the Qwen stage made the Ollama server unavailable)."""
        from src.power import keep_awake
        with keep_awake() as active:
            self.bench["sleep_blocked_during_analysis"] = active
            return self._run()

    def _run(self):
        self.t0 = time.perf_counter()
        beat = song = track = acestep = None
        seg_results, translations, creative = {}, None, None
        self.bench["global_vram_at_start_bytes"] = (global_vram() or {}).get("used_bytes")
        self.progress("Dekodowanie audio przez FFmpeg", 4)
        audio = decode_audio(self.path)
        self.check_cancel()
        self.progress("Librosa — cache / DSP całego utworu", 10)
        t = time.perf_counter()
        dsp, hit = self.cached(audio.sha256, "librosa", {"version": "0.11.0", "sr": audio.sr, "hop": 512}, lambda: run_dsp(audio))
        self.bench["Librosa"] = {"cache_hit": hit, "total_seconds": time.perf_counter() - t}
        self.check_cancel()
        if "SongFormer" in self.engines:
            self.progress("SongFormer (WSL2) — cache / inferencja", 18)
            try:
                song = self.stage_songformer(audio)
            except InterruptedError:
                raise
            except Exception as e:
                self.warnings.append(f"SongFormer unavailable: {e}")
            self.check_cancel()
        if "Beat This!" in self.engines:
            self.progress("Beat This! — cache / inferencja (proces roboczy)", 38)
            try:
                beat = self.stage_beat_this(audio)
            except InterruptedError:
                raise
            except Exception as e:
                self.warnings.append(f"Beat This! unavailable: {e}")
            self.check_cancel()
        sections = self.sections_override or (song or {}).get("sections") or []
        self.progress("Segmenty, weryfikacja rytmu, kandydaci cięć", 55)
        stats = segment_stats(sections, dsp, beat, audio.duration) if sections else []
        rhythm = verify_rhythm(beat, dsp, audio.duration) if beat else {"status": "unavailable"}
        cuts = cut_candidates.build(dsp, beat, stats, dsp.get("mel_spectrogram_db"))
        # 1.0.6: Music Understanding selector — ACE-Step (fast), Music Flamingo (detailed), or Auto
        run_acestep = False
        run_mf = False
        if self.understanding_mode == "acestep":
            run_acestep = True
        elif self.understanding_mode == "music_flamingo":
            run_mf = True
        elif self.understanding_mode == "auto":
            from src.analyzers.acestep_understanding import is_available as ace_avail
            if not self.detailed and ace_avail():
                run_acestep = True
            else:
                run_mf = True
        else:
            run_acestep = "ACE-Step" in self.engines
            run_mf = "Music Flamingo" in self.engines

        if run_acestep:
            try:
                acestep = self.stage_acestep_understanding(audio)
            except InterruptedError:
                raise
            except Exception as e:
                acestep = {"status": "failed", "answers": {}, "error": str(e)}
                self.warnings.append(f"ACE-Step Music Understanding failed: {str(e).splitlines()[0]}")
                self.bench.setdefault("errors", []).append(str(e)[-4000:])
                if self.understanding_mode == "auto" and "Music Flamingo" in self.engines:
                    run_mf = True
            self.check_cancel()

        if run_mf:
            try:
                track, seg_results = self.stage_music_flamingo(audio, stats)
            except InterruptedError:
                raise
            except Exception as e:
                track = {"status": "failed", "answers": {}}
                self.warnings.append(f"Music Flamingo failed: {str(e).splitlines()[0]}")
                self.bench.setdefault("errors", []).append(str(e)[-4000:])
            self.check_cancel()
        bpm = (rhythm.get("bpm") or {}).get("from_median_interval") if beat else None
        meter = (beat or {}).get("meter_estimate", {}).get("value")
        facts = {"duration_seconds": round(audio.duration, 2), "bpm_median_interval": bpm,
                 "bpm_beat_this": (beat or {}).get("bpm"), "meter_beats_per_bar": meter,
                 "key_estimate_dsp": dsp.get("key_estimate"),
                 "beat_seconds": round(60 / bpm, 3) if bpm else None,
                 "bar_seconds": round(60 / bpm * (meter or 4), 3) if bpm else None,
                 "double_time_passages": [(r["start"], r["end"]) for r in rhythm.get("double_time_runs", []) if r["intervals"] > 2]}
        understanding_src = track if (track and track.get("answers")) else (acestep if (acestep and acestep.get("answers")) else None)
        if "Qwen" in self.engines:
            if understanding_src and understanding_src.get("answers"):
                try:
                    translations, creative = self.stage_qwen(audio, facts, understanding_src, stats, seg_results)
                except InterruptedError:
                    raise
                except Exception as e:
                    self.warnings.append(f"Qwen unavailable: {str(e).splitlines()[0]}")
            else:
                self.warnings.append("Qwen pominięty: brak wyników analizy muzycznej (Music Flamingo / ACE-Step) do opracowania.")
        self.bench["total_seconds"] = time.perf_counter() - self.t0
        try:
            import psutil
            self.bench["gui_process_ram_at_end_bytes"] = psutil.Process().memory_info().rss
        except Exception:
            pass
        self.bench["timeline"] = self.timeline
        result = build(audio, dsp, beat, song, track, self.bench, self.warnings, stats=stats, segment_mf=seg_results,
                       rhythm=rhythm, cuts=cuts, translations=translations, creative=creative, facts=facts,
                       sections_override=self.sections_override, engines=self.engines, acestep=acestep)
        step = max(1, (len(audio.samples) + 4999) // 5000)
        starts = np.arange(0, len(audio.samples), step)
        result["_waveform"] = {"seconds": (starts / audio.sr).tolist(),
                               "low": np.minimum.reduceat(audio.samples, starts).tolist(),
                               "high": np.maximum.reduceat(audio.samples, starts).tolist()}
        result["_dsp_runtime"] = dsp
        result["_beat_runtime"] = beat
        result["_song_runtime"] = song
        self.progress("Gotowe", 100)
        return result
