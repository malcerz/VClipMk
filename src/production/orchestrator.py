"""P7 §8 / P7.1: one orchestrator for the automatic, semi-automatic and manual flows and the simple interface.

It only *drives* the existing engines; it never re-implements them:
  P1 ``src.pipeline.Pipeline`` + ``project.result.export``  ·  P2 ``src.lyrics.pipeline.LyricsPipeline``
  P3 ``src.director.engine.Director``  ·  P4 ``src.imagegen.runner`` (worker process, resumable queue)
  P5 ``src.videogen.runner`` (worker process, resumable queue)  ·  P6 ``src.editing.auto.prepare_plan``
  P7 ``src.postprocess.engine.produce``
Completed work is never repeated: every engine keeps its own cache / queue, and the gates in
``production.json`` decide what still has to run. Cancel works everywhere; pause works for the queued stages
(P4/P5 natively; P7 stops after the current shot and resumes from the per-shot cache).
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from src import paths
from src.production import acestep as ACE
from src.production import formats as FMT
from src.production import regen as REGEN
from src.production.state import ProductionState, STAGES
from src.lipsync import a2v as A2V

COMFY_PY = paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe"
# measured on the RTX 5070 Ti (P4/P5/P6 reports) — used until the project has its own measurements
DEFAULT_SECONDS = {"image": 15.0, "clip_ltx25_int8": 45.0, "clip_ltx25_int8_diffvae": 55.0, "clip_procedural": 2.0,
                   "server_start": 60.0, "p1": 240.0, "p2": 170.0, "p3": 600.0, "p6": 15.0}



class BankZeroMatchError(PermissionError):
    """1.0.14: the bank is on but matched no clip — the storyboard needs the user's explicit consent."""

class Cancelled(Exception):
    pass


class Orchestrator:
    def __init__(self, project_dir, audio, on_event=None):
        self.pdir = Path(project_dir)
        self.audio = Path(audio)
        paths.set_active_project(self.audio, self.pdir)
        self.state = ProductionState(self.pdir)
        self.on_event = on_event or (lambda ev: None)
        self._cancel = False
        self._paused = False
        self.proc = None
        self.control_file = None
        self.director = None

    # ------------------------------------------------------------------ events / control
    def emit(self, stage, kind="progress", **kw):
        self.on_event({"stage": stage, "kind": kind, "t": time.time(), **kw})

    def cancel(self):
        self._cancel = True
        self._send("cancel")

    def pause(self):
        self._paused = True
        self._send("pause")
        self.state.update(lambda d: d["running"].update(paused=True) if d.get("running") else None)

    def resume(self):
        self._paused = False
        self._send("resume")
        self.state.update(lambda d: d["running"].update(paused=False) if d.get("running") else None)

    def _send(self, cmd):
        if self.control_file is not None and self.proc is not None and self.proc.poll() is None:
            try:
                self.control_file.write_text(json.dumps({"command": cmd}), encoding="utf-8")
            except OSError:
                pass

    def cancelled(self):
        return self._cancel

    def _check(self):
        if self._cancel:
            raise Cancelled("Anulowano")

    # ------------------------------------------------------------------ inputs
    def set_inputs(self, **inputs):
        aspect = inputs.pop("aspect", None)
        band = {k: inputs.pop(k) for k in self.BAND_KEYS if k in inputs}

        def put(d):  # 1.0.5: one atomic update (safe against a concurrent reload / task-thread save)
            d["inputs"].update({k: v for k, v in inputs.items() if v is not None})
            for k in ("gen_resolution", "export_resolution"):  # None = follow the quality profile
                if k in inputs:
                    d["inputs"][k] = inputs[k]
            if "budget_overrides" in inputs:  # replaced as a whole (an empty dict clears the test excerpt)
                d["inputs"]["budget_overrides"] = inputs["budget_overrides"] or {}
            d["audio"] = str(self.audio)
        self.state.update(put)
        if aspect is not None:
            self.set_format(aspect)
        if band:
            self.set_band(**band)

    # ------------------------------------------------------------------ 1.0.1 format / resolutions
    def aspect(self):
        return self.state.aspect()

    def set_format(self, aspect) -> dict:
        """Classic 16:9 / social 9:16 for the whole P3–P7 pipeline. A change marks the scenario, storyboard and clips
        as 'wymaga aktualizacji' (the Director stages bible → prompts get a new fingerprint, images / clips in the
        other orientation become stale) — nothing is deleted and the music analysis (P1/P2) is never repeated."""
        a = FMT.norm_aspect(aspect)
        old = self.state.aspect()
        self.state.update(lambda d: d["inputs"].update(aspect=a))
        d = self.get_director()
        changed = (d.settings.get("budget") or {}).get("aspect") != a
        if changed:
            if d.accepted:
                d.accept_scenario(value=False)  # the accepted export stays as a version; a new one will be made
            d.update_settings({"budget": FMT.director_budget(a, d.settings.get("budget"))})
            g = self.state.data["gates"].get("scenario")
            if g and g.get("accepted"):
                self.state.unaccept("scenario")
            self.state.update(lambda d: d.setdefault("x_format_history", []).append(
                {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "from": old, "to": a}))
            self.emit("scenario", "format", label_pl=f"Format zmieniony na {FMT.ASPECTS[a]} — scenariusz, storyboard i ujęcia "
                                                     "wymagają aktualizacji (poprzednie wersje zachowane, bez ponownej analizy muzyki).")
        return {"aspect": a, "changed": bool(changed), "previous": old}

    # ------------------------------------------------------------------ 1.0.3 + 1.0.6 + 1.0.13 band performance, ClipBank & Lip-Sync
    BAND_KEYS = ("band_share", "band_venue", "band_concert_ratio", "band_a2v", "band_a2v_vocals",
                 "lipsync_enabled", "lipsync_engine", "lipsync_vocal_gender",
                 "lipsync_vocal_share", "lipsync_use_isolated_vocals",
                 "use_clip_bank", "clip_bank_band_id", "clip_bank_max_share",
                 "clip_bank_generate_missing", "clip_bank_propose_save")

    def band_settings(self) -> dict:
        """Band settings of the project. The Director's budget is the shared source (the advanced Director tab and
        the simple view both write it); the simple-view inputs are used until a scenario exists."""
        from src.director import performance as PERF
        inp = self.state.data["inputs"]
        src_ = {k: inp.get(k) for k in self.BAND_KEYS if inp.get(k) is not None}
        db = ((_read_json(self.pdir / "director" / "work" / "state.json") or {}).get("settings") or {}).get("budget") or {}
        if "band_share" in db:
            src_.update({k: db[k] for k in self.BAND_KEYS if db.get(k) is not None})
        return PERF.settings_of(src_)

    def band_budget(self) -> dict:
        """Director budget keys of the band settings (the same keys the advanced Director tab writes)."""
        return {k: v for k, v in self.band_settings().items() if k in self.BAND_KEYS}

    def set_band(self, **kw) -> dict:
        """Change the band share / venue / ratio / A2V. When the scenario was accepted with other values it needs a
        new acceptance: only the montage and later Director stages are recomputed (Visual Bible and story stay
        unless the band is switched on or off), generated images and clips are kept and reused when they fit."""
        from src.director import performance as PERF
        old = self.band_settings()
        new = PERF.settings_of({**old, **{k: kw[k] for k in self.BAND_KEYS if kw.get(k) is not None}})
        self.state.update(lambda d: d["inputs"].update({k: new[k] for k in self.BAND_KEYS}))
        if (self.pdir / "director" / "work" / "state.json").exists():  # keep the advanced Director tab in step
            d = self.get_director()
            if any(d.settings["budget"].get(k) != new[k] for k in self.BAND_KEYS):
                d.update_settings({"budget": {k: new[k] for k in self.BAND_KEYS}})
        changed = PERF.deps(old, "montage") != PERF.deps(new, "montage")
        if changed:
            if (self.pdir / "director" / "work" / "state.json").exists():
                d = self.get_director()
                if d.accepted:
                    d.accept_scenario(value=False)
            if self.state.gate("scenario").get("accepted"):
                self.state.unaccept("scenario")
                self.emit("scenario", "band", label_pl="Zmieniono ujęcia zespołu / Lip-Sync — scenariusz wymaga aktualizacji planu występu "
                                                       "(bez ponownej analizy muzyki; pasujący materiał zostanie użyty ponownie).")
        return {"changed": changed, "settings": new}

    def clip_kinds(self) -> dict:
        """{clip_id: narrative | performance_concert | performance_studio} of the accepted / latest director plan."""
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        return {(c.get("id") or c.get("clip_id")): c.get("shot_kind") or "narrative" for c in (ep or {}).get("clips") or []}

    def band_plan(self) -> dict:
        """Planner result of the director plan: target vs planned screen-time shares, budget split, line-up."""
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        plan = (ep or {}).get("performance") or {}
        previous = plan.get("clip_bank") or {}
        if previous.get("enabled") and not previous.get("matched") and "reason_pl" not in previous:
            from src.clipbank import integrate as CB
            budget = (ep.get("config") or {}).get("budget") or {}
            clips = [c for c in ep.get("clips") or [] if (c.get("shot_kind") or "narrative") != "narrative"]
            checked = CB.apply_bank_to_performance(clips, ep.get("shots") or [], {}, budget)
            plan["clip_bank"] = {**previous, "reason_pl": checked["reason_pl"] or
                                 "Dostępne są pasujące klipy. Użyj „Dobierz ponownie klipy z banku”."}
        return plan

    BAND_TOLERANCE = 0.05  # 1.0.4: ± 5 percentage points between the set and the planned band share

    def band_report(self) -> dict:
        """1.0.4: set vs planned band participation from the montage of the accepted scenario — screen time of story /
        concert / studio, unique AI clips vs montage shots (never confused), spread over the song (thirds), the AI clip
        limit and a concrete conflict when the band share is more than 5 points off. Never raises the budget."""
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        if not ep:
            return {}
        kinds = ("narrative", "performance_concert", "performance_studio")
        ck = {(c.get("id") or c.get("clip_id")): c.get("shot_kind") or "narrative" for c in ep.get("clips") or []}
        sec = dict.fromkeys(kinds, 0.0)
        shots = dict.fromkeys(kinds, 0)
        r0, r1 = (ep.get("range_seconds") or [0.0, 0.0])[:2]
        third = (float(r1) - float(r0)) / 3.0 if r1 else 0.0
        band_by_third, all_by_third = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        for sh in ep.get("shots") or []:
            k = sh.get("shot_kind") or ck.get(sh.get("clip_id")) or "narrative"
            a, b = float(sh.get("start", 0)), float(sh.get("end", 0))
            sec[k] = sec.get(k, 0.0) + (b - a)
            shots[k] = shots.get(k, 0) + 1
            if third > 0:  # split the shot over the thirds it overlaps
                for i in range(3):
                    lo, hi = r0 + i * third, r0 + (i + 1) * third
                    ov = max(0.0, min(b, hi) - max(a, lo))
                    all_by_third[i] += ov
                    if k != "narrative":
                        band_by_third[i] += ov
        tot = sum(sec.values()) or 1.0
        ai = [c for c in ep.get("clips") or [] if c.get("consumes_ai_budget", True)]
        clips = {k: sum(1 for c in ai if (c.get("shot_kind") or "narrative") == k) for k in kinds}
        perf = ep.get("performance") or {}
        st = perf.get("settings") or {}
        target_share = float(st.get("band_share") or 0.0)
        planned_share = (sec["performance_concert"] + sec["performance_studio"]) / tot
        budget = (ep.get("config") or {}).get("budget") or {}
        max_clips = budget.get("max_clips")
        n_clips = len(ai)
        conflict = None
        dev = planned_share - target_share
        if target_share > 0 and abs(dev) > self.BAND_TOLERANCE:
            pb = perf.get("budget") or {}
            conflict = (f"Udział zespołu {100 * planned_share:.0f} % zamiast {100 * target_share:.0f} % "
                        f"(różnica {100 * dev:+.0f} pkt). Limit klipów AI {max_clips} (fabuła {pb.get('narrative')}, zespół "
                        f"{pb.get('performance')}) nie pozwala na dokładniejszy podział — zwiększ limit klipów albo zmniejsz udział "
                        "zespołu; budżet nie jest zmieniany automatycznie.")
        return {"target": {"band_share": target_share, **(perf.get("stats") or {}).get("target", {})},
                "planned_share": {k: round(v / tot, 4) for k, v in sec.items()}, "planned_band_share": round(planned_share, 4),
                "seconds": {k: round(v, 2) for k, v in sec.items()}, "timeline_seconds": round(tot, 2),
                "unique_clips": clips, "unique_clips_total": n_clips, "montage_shots": shots,
                "montage_shots_total": sum(shots.values()), "max_clips": max_clips,
                "clip_limit_ok": max_clips is None or n_clips <= int(max_clips),
                "band_by_third": [round(b / a, 3) if a else 0.0 for a, b in zip(all_by_third, band_by_third)],
                "deviation_points": round(100 * dev, 1), "within_tolerance": abs(dev) <= self.BAND_TOLERANCE,
                "conflict_pl": conflict, "repetition": self.clip_repetition(ep)}

    def clip_repetition(self, ep=None) -> dict:
        """1.0.5: predicted repetition of the material of the director plan (unique clips, montage shots, average and
        maximum uses of one clip, recommended budget). Informative only — the budget is never raised automatically."""
        from src.director import bandcheck as BC
        if ep is None:
            d = self.state.director_dir()
            ep = _read_json(d / "editing_plan.json") if d else None
        if not ep:
            return {}
        max_clips = ((ep.get("config") or {}).get("budget") or {}).get("max_clips")
        return BC.repetition(ep.get("shots") or [], ep.get("clips") or [], max_clips)

    def band_definitions(self) -> dict:
        """1.0.5: the six independent sections of the Visual Bible and the band check of the current scenario."""
        from src.director import bandcheck as BC
        try:
            d = self.get_director()
            r = d.out("bible") or {}
        except Exception:  # noqa: BLE001
            return {}
        bible = r.get("data") or {}
        if not bible:
            return {}
        return {"sections": BC.sections(bible), "problems": BC.check_definitions(bible),
                "band_on": self.band_settings()["band_share"] > 0, "repairs": (r.get("band_repairs") or [])[-3:]}

    def repair_band(self, only_invalid=False) -> dict:
        """1.0.5: regenerate only the band definitions (musicians, concert stage, studio, instruments) and what depends on
        them (band takes of the montage, band prompts). Story, music analysis, accepted story material and earlier
        scenario versions stay; the scenario then needs a new acceptance (the accepted export stays as a version)."""
        d = self.get_director()
        d.load_context()
        catalog = d.ctx.get("clip_bank")
        if catalog and (catalog["band"] or catalog["explicit"]):
            return self.reselect_bank()
        if d.settings["budget"].get("band_share") != self.band_budget().get("band_share"):
            d.update_settings({"budget": self.band_budget()})
        if d.accepted:
            d.accept_scenario(value=False)
        if self.state.gate("scenario").get("accepted"):
            self.state.unaccept("scenario")
        t0 = time.perf_counter()
        from src.director.engine import STAGES as DST
        d.on_progress = lambda stg, frac, msg: self.emit("scenario", label_pl=f"Poprawa zespołu: {msg}",
                                                          percent=10 + 80 * (DST.index(stg) + frac) / len(DST) if stg in DST else None)
        try:
            rep = d.repair_band(only_invalid=only_invalid)
        except InterruptedError as e:
            raise Cancelled(str(e)) from e
        self._check()
        if rep.get("changed", True):
            d.export(note="1.0.5: poprawa definicji zespołu")
            rep["band_images_refreshed"] = self._refresh_band_images(d)
        try:
            d.stop_llm()
        except Exception:  # noqa: BLE001
            pass
        summary = {k: rep.get(k) for k in ("at", "mode", "check_before", "check_after", "lineup_before", "lineup_after",
                                            "band_clips", "previous_band_clips", "story_clips_unchanged", "changed",
                                            "band_images_refreshed")}
        self.state.update(lambda s: s.setdefault("x_band_repairs", []).append(summary))
        self.state.add_timing("P3_band", time.perf_counter() - t0)
        self.emit("scenario", label_pl="Zespół poprawiony — sprawdź i zaakceptuj scenariusz", percent=100)
        return rep

    def edit_kind_shares(self, plan=None) -> dict:
        """Real screen-time share of the three kinds in the P6 editing plan (what the finished video shows)."""
        if plan is None:
            from src.editing import store as STORE
            plan = STORE.EditingStore(self.pdir).load()
        kinds = self.clip_kinds()
        tot, acc = 0.0, {"narrative": 0.0, "performance_concert": 0.0, "performance_studio": 0.0}
        for sh in (plan or {}).get("shots") or []:
            dur = float(sh.get("duration") or (float(sh.get("end", 0)) - float(sh.get("start", 0))))
            k = sh.get("shot_kind") or kinds.get(sh.get("clip_id")) or "narrative"
            acc[k] = acc.get(k, 0.0) + dur
            tot += dur
        return {k: round(v / tot, 4) for k, v in acc.items()} if tot > 0 else {}

    def profile(self):
        from src.postprocess import profiles as PF
        k = self.state.data["inputs"].get("quality_profile") or "standard"
        return PF.load().get(k, PF.DEFAULTS["standard"])

    def gen_resolution(self):
        from src.postprocess import profiles as PF
        r = self.state.data["inputs"].get("gen_resolution")
        return r if r in FMT.GEN_RESOLUTIONS else PF.gen_tier(self.profile())

    def export_resolution(self):
        r = self.state.data["inputs"].get("export_resolution") or (self.state.data.get("x_edit_ui") or {}).get("resolution")
        return r if r in FMT.EXPORT_RESOLUTIONS else self.profile().get("resolution", "1080p")

    def production_settings(self, overrides=None, preview=False):
        """P7 settings in the project format. 480p (and any export not larger than the AI material) uses FFmpeg
        Lanczos — no AI upscaling; changing only the export resolution never regenerates AI material."""
        from src.postprocess import profiles as PF
        prof = self.profile()
        ov = {"resolution": self.export_resolution(), **(overrides or {})}
        if preview:
            ov.update({"resolution": "480p" if self.export_resolution() == "480p" else "720p", "fps": "24/1",
                       "upscaler": {"kind": "lanczos"}, "interpolator": {"kind": "none"}, "codec": "h264",
                       "container": "mp4", "quality": "draft"})
        res = ov["resolution"]
        if res in FMT.EXPORT_RESOLUTIONS and "upscaler" not in (overrides or {}) and \
                FMT.short_side(res) <= FMT.short_side(self.gen_resolution()):
            ov["upscaler"] = {"kind": "lanczos"}
        out = PF.to_settings(prof, ov, aspect=self.aspect() if self.aspect() in FMT.ASPECTS else None)
        out["resolution_key"] = res
        out["aspect"] = self.aspect()
        return out

    def lyrics_text(self):
        """Text of the song: the text field (filled from the ACE-Step JSON on import and editable afterwards) wins;
        without it, the JSON lyrics. Returns (text, ace_meta | None)."""
        inp = self.state.data["inputs"]
        meta = None
        if inp.get("acestep_json"):
            try:
                meta = ACE.load(inp["acestep_json"])
            except (OSError, ValueError):
                meta = None
        text = (inp.get("lyrics_text") or "").strip()
        if text:
            return text + "\n", meta
        return ((meta or {}).get("lyrics_plain") or None), meta

    def attach_acestep(self, json_path, measured_duration=None) -> dict:
        """Attach an ACE-Step JSON to this project (P7 importer): lyrics into the text field, caption / BPM / key /
        metre / language / sections as auxiliary metadata. The measured audio always wins over the JSON."""
        meta = ACE.load(json_path)
        if measured_duration is None:
            try:
                from src.audio.io import inspect_audio
                measured_duration = inspect_audio(self.audio).get("duration")
            except Exception:  # noqa: BLE001
                measured_duration = None
        rec = ACE.reconcile(meta, measured_duration)
        def put(d):
            inp = d["inputs"]
            inp["acestep_json"] = str(json_path)
            inp["acestep_reconcile"] = rec
            inp["lyrics_text"] = meta["lyrics_plain"] or ""
            if meta.get("vocal_language"):
                inp["language"] = meta["vocal_language"]
        self.state.update(put)
        self.director = None
        return {"meta": meta, "reconcile": rec}

    def detach_acestep(self):
        self.state.update(lambda d: [d["inputs"].pop(k, None) for k in ("acestep_json", "acestep_reconcile")])

    # ------------------------------------------------------------------ STAGE 1: P1 + P2 + P3
    def run_scenario(self, regenerate=False, concept=None, extra_hints=None):
        """P1 analysis, P2 lyrics sync (if text), P3 director up to its last stage + export. No intermediate gates."""
        st = self.state
        st.clear_error("scenario")
        st.set_running("scenario", label_pl="Generowanie scenariusza")
        try:
            text, ace = self.lyrics_text()
            if concept is not None and self._concept_switch_ready():
                # 1.0.17: a concept change rebuilds only the P3 stages that depend on it (Visual Bible → story →
                # montage → shot plan → prompts → consistency); P1, P2 and the three concepts are never repeated
                self.emit("scenario", label_pl="Zmiana koncepcji: analiza muzyki, tekst i koncepcje bez zmian", percent=35)
            else:
                self._p1()
                self._check()
                self._p2(text, ace)
            self._check()
            self._p3(text, ace, regenerate=regenerate, concept=concept, extra_hints=extra_hints)
            st.update(lambda d: d.update(current_stage="scenario"))
            self.emit("scenario", "done", label_pl="Scenariusz gotowy do akceptacji")
        except Cancelled:
            self.emit("scenario", "cancelled", label_pl="Anulowano — ukończone kroki zostały zachowane")
        except Exception as e:  # noqa: BLE001
            from src import logging_hub as LH
            from src.error_classifier import classify_error
            LH.log_exception("orchestrator.scenario", f"Błąd etapu scenario: {e}", e)
            info = classify_error(e)
            st.set_error("scenario", info["summary_pl"], info["hint_pl"])
            self.emit("scenario", "error", label_pl=info["summary_pl"], hint_pl=info["hint_pl"], category=info["category"])
            raise
        finally:
            st.set_running(None)

    def _p1(self):
        try:
            self._p1_run()
        finally:
            self._acestep_compare()

    def _acestep_compare(self):
        """ACE-Step declarations (BPM, key, metre, duration, sections, caption) next to the measured P1 analysis
        (``acestep_metadata.json``); the measurement is authoritative, the caption is extra context for the Director."""
        inp = self.state.data["inputs"]
        if not inp.get("acestep_json") or not (self.pdir / "analysis.json").exists():
            return
        try:
            meta = ACE.load(inp["acestep_json"])
            from src.production.state import atomic_write
            atomic_write(self.pdir / "acestep_metadata.json", ACE.compare_with_analysis(meta, _read_json(self.pdir / "analysis.json")))
        except Exception:  # noqa: BLE001 — auxiliary metadata must never block the scenario
            pass

    PRODUCTION_ENGINES = {"Librosa": "Librosa", "Beat This!": "Beat This!", "SongFormer": "SongFormer",
                          "Music Flamingo": "Music Flamingo 2601", "Qwen": "Qwen3.5 9B"}

    def analysis_missing_engines(self, analysis=None):
        """1.0.2: engines the production needs that an existing analysis.json never ran ("skipped"), e.g. a quick
        analysis made in the advanced "Analizuj" bar (Beat This! + Librosa only, no SongFormer sections).
        Engines that ran and failed are not listed (their result is final; the Director then uses the fallback split)."""
        a = analysis if analysis is not None else _read_json(self.pdir / "analysis.json")
        if not a:
            return []
        meta = a.get("model_metadata") or {}
        out = []
        for name, key in self.PRODUCTION_ENGINES.items():
            rec = meta.get(key) or next((v for k, v in meta.items() if k.startswith(name)), None)
            if rec is None or rec.get("status") == "skipped":
                out.append(name)
        return out

    def _p1_run(self):
        if (self.pdir / "analysis.json").exists():
            missing = self.analysis_missing_engines()
            if not missing:
                self.emit("scenario", label_pl="Analiza muzyki: wynik z cache", percent=20)
                return
            # an incomplete (quick) analysis: run the full one; engine caches make the finished engines instant
            self.emit("scenario", label_pl=f"Analiza muzyki: uzupełnianie ({', '.join(missing)})", percent=2)
        from src.pipeline import Pipeline
        from src.project.result import export
        t0 = time.perf_counter()
        # full analysis for every quality profile: the profile only changes video generation and export
        # (analysis is a small part of the total time and the director needs Music Flamingo + Qwen descriptions)
        inp = self.state.data.get("inputs") or {}
        prof_key = str(inp.get("profile") or "standard").lower()
        umode = inp.get("understanding_mode") or ("acestep" if prof_key in ("fast", "preview", "quick", "szybki") else "auto")
        engines = {"Librosa", "Beat This!", "SongFormer", "Music Flamingo", "Qwen"}
        if umode == "acestep":
            engines = {"Librosa", "Beat This!", "SongFormer", "ACE-Step", "Qwen"}
        pipe = Pipeline(self.audio, engines, "auto", detailed_segments=(umode == "music_flamingo"),
                        progress=lambda label, pct: self.emit("scenario", label_pl=f"Analiza muzyki: {label}", percent=pct * 0.3),
                        cancelled=self.cancelled, understanding_mode=umode)
        try:
            r = pipe.run()
        except InterruptedError as e:
            raise Cancelled(str(e)) from e
        export(r, self.pdir)
        self.state.add_timing("P1", time.perf_counter() - t0)

    def _p2(self, text, ace):
        lp = self.pdir / "lyrics"
        if not text or not text.strip():
            self.emit("scenario", label_pl="Utwór bez tekstu — synchronizacja pominięta", percent=35)
            return
        lp.mkdir(parents=True, exist_ok=True)
        tfile = lp / "lyrics.txt"
        old = tfile.read_text(encoding="utf-8") if tfile.exists() else None
        if old == text and (lp / "lyrics_alignment.json").exists() and self._alignment_matches_analysis(lp / "lyrics_alignment.json"):
            self.emit("scenario", label_pl="Synchronizacja tekstu: wynik z cache", percent=35)
            return
        tfile.write_text(text, encoding="utf-8")
        from src.lyrics.export import export_all
        from src.lyrics.pipeline import LyricsPipeline, load_analysis
        from src.lyrics.text import parse
        t0 = time.perf_counter()
        lang = (ace or {}).get("vocal_language") or self.state.data["inputs"].get("language")
        doc = parse(text, language=lang)
        if not doc.get("language"):
            doc = parse(text, language="pl")
        pipe = LyricsPipeline(self.audio, doc, analysis=load_analysis(str(self.pdir / "analysis.json")),
                              cancelled=self.cancelled)
        pipe._progress = lambda label, pct, eta=None: self.emit("scenario", label_pl=f"Synchronizacja tekstu: {label}",
                                                                 percent=30 + pct * 0.1, eta_s=eta)
        res = pipe.run()
        self._check()
        export_all(res, lp)
        self.state.add_timing("P2", time.perf_counter() - t0)

    def _alignment_matches_analysis(self, path):
        """1.0.2: the cached P2 result was linked to the current P1 analysis (not to an older / quicker one)."""
        try:
            from src.lyrics.pipeline import analysis_id
            al = (_read_json(path) or {}).get("p1_analysis") or {}
            return not al.get("analysis_id") or al["analysis_id"] == analysis_id(_read_json(self.pdir / "analysis.json") or {})
        except Exception:  # noqa: BLE001
            return True

    def _concept_switch_ready(self) -> bool:
        """P1 analysis and the Director's concepts exist: a concept change can skip P1 / P2 entirely."""
        cp = self.pdir / "director" / "work" / "concepts.json"
        return (self.pdir / "analysis.json").is_file() and cp.is_file()

    def concept_selection(self) -> dict:
        """1.0.17: the concept the user / Director chose, read from the Director's state.json (the authoritative store,
        written atomically) — not from the last export, which may be older (a run in progress or a failed run)."""
        st = _read_json(self.pdir / "director" / "work" / "state.json") or {}
        s = st.get("settings") or {}
        i = s.get("chosen_concept")
        i = None if i is None or isinstance(i, bool) else int(i)
        items = ((_read_json(self.pdir / "director" / "work" / "concepts.json") or {}).get("concepts")) or []
        c = items[i] if i is not None and 0 <= i < len(items) else {}
        return {"index": i, "mode": s.get("concept_mode") or "auto", "id": c.get("id"), "title_pl": c.get("title_pl"),
                "literalism_mode": c.get("literalism_mode"), "target_literal_pct": c.get("target_literal_pct")}

    def get_director(self, text=None):
        from src.director.engine import Director
        if self.director is not None and Path(self.director.pdir).resolve() != self.pdir.resolve():
            from src import logging_hub as LH
            LH.log("orchestrator", "WARNING", f"Reżyser wskazywał inny katalog ({self.director.pdir}) niż aktywny projekt "
                                             f"({self.pdir}) — tworzę go ponownie dla aktywnego projektu.")
            self.director = None
        if self.director is None:
            if text is None:
                text, _ = self.lyrics_text()
            self.director = Director(self.audio, cancelled=self.cancelled, lyrics_text=text, project_dir=self.pdir)
        elif not self.worker_running("scenario"):
            self.director.reload_if_changed()  # 1.0.17: never overwrite a newer state.json with a stale copy
        return self.director

    def lipsync_plan_summary(self) -> dict | None:
        """1.0.14: Lip-Sync numbers of the ACCEPTED (exported) scenario — the same values the planner logged
        (``zaplanowany_śpiew``, ``klipy_lipsync``) plus the P5.5 progress; never an independent estimate."""
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        if not ep:
            return None
        alloc = (((ep.get("performance") or {}).get("allocation") or {}).get("lipsync")) or {}
        ls_clips = [c for c in ep.get("clips") or [] if c.get("lipsync_required")]
        ids = {c["id"] for c in ls_clips}
        shot_s = sum(float(sh.get("end") or 0) - float(sh.get("start") or 0) for sh in ep.get("shots") or []
                     if sh.get("clip_id") in ids)
        items = {i["clip_id"]: i for i in self.state.shot_items()}
        done = sum(1 for c in ids if (items.get(c) or {}).get("lipsync_status") == "done")
        review = sum(1 for c in ids if (items.get(c) or {}).get("lipsync_status") == "review")
        return {
            "enabled": bool(alloc.get("enabled", bool(ls_clips))),
            "engine": alloc.get("engine"),
            "resolved_gender": alloc.get("resolved_gender"),
            "active_vocal_band_seconds": alloc.get("active_vocal_band_seconds") or alloc.get("band_vocal_seconds"),
            "planned_singing_seconds": float(alloc.get("planned_singing_seconds") or shot_s),
            "lipsync_clips_count": int(alloc.get("lipsync_clips_count") or len(ls_clips)),
            "lipsync_ops": len(ls_clips),
            "timeline_singing_seconds": round(shot_s, 3),
            "done": done, "review": review,
            "director_version": d.name,
        }

    def lipsync_recalc_readiness(self) -> dict:
        """1.0.14: 'Przelicz ujęcia Lip-Sync' needs P1 analysis, P2 lyrics alignment (when the song has lyrics) and an
        exported scenario of THIS project folder. Returns ``{"ready", "missing_pl": [...]}`` for the GUI."""
        missing = []
        if not (self.pdir / "analysis.json").is_file():
            missing.append("analiza muzyki P1 (analysis.json)")
        has_text = bool((self.lyrics_text()[0] or "").strip())
        if has_text and not (self.pdir / "lyrics" / "lyrics_alignment.json").is_file():
            missing.append("dopasowanie tekstu P2 (lyrics_alignment.json)")
        d = self.state.director_dir()
        if d is None or not (d / "editing_plan.json").is_file():
            missing.append("scenariusz (wyeksportowana wersja Reżysera)")
        return {"ready": not missing, "missing_pl": missing, "project_dir": str(self.pdir)}

    def _p3(self, text, ace, regenerate=False, concept=None, extra_hints=None):
        inp = self.state.data["inputs"]
        d = self.get_director(text)
        if d.accepted and (regenerate or concept is not None or extra_hints):
            d.accept_scenario(value=False)  # the user explicitly asked for a new scenario
            self.state.unaccept("scenario")
        if d.accepted:
            self.emit("scenario", label_pl="Scenariusz zaakceptowany — bez zmian", percent=100)
            return
        analysis = _read_json(self.pdir / "analysis.json") if ace else None
        directions = "\n".join(x for x in (inp.get("hints"), extra_hints, ACE.director_hints(ace, analysis) if ace else None) if x)
        from src.director import budget as DB
        prof = inp.get("budget_profile") or "economy"
        # 1.0.2: values the simple view controls are always set (an earlier override, e.g. a test excerpt or a clip
        # limit, never stays behind when the user switches back to the whole song / the profile's limit)
        base = {"excerpt_start": None, "excerpt_seconds": DB.PROFILES.get(prof, {}).get("excerpt_seconds"),
                "max_clips": DB.PROFILES.get(prof, {}).get("max_clips")}
        settings = {"video_type": inp.get("video_type") or "auto", "directions": directions,
                    "budget": {"profile": prof, **base, **(inp.get("budget_overrides") or {}),
                               **FMT.director_budget(self.aspect(), d.settings.get("budget")), **self.band_budget()}}
        style = (inp.get("style") or "").strip()
        if style:
            settings.update({"aesthetic": "custom", "custom_aesthetic": style})
        d.update_settings(settings)
        if concept is not None:
            ch = d.choose_concept(int(concept), mode="manual")  # one atomic save: chosen_concept + concept_mode
            from src import logging_hub as LH
            LH.log("orchestrator", "INFO", f"Ręczny wybór koncepcji: {ch['id']} (indeks {ch['index']}) „{ch['title_pl']}” — "
                                           f"{ch['label_pl']}, dosłowność={ch['target_literal_pct']}%; przebudowa tylko "
                                           "zależnych etapów P3 (bez P1, P2 i generowania koncepcji)")
        t0 = time.perf_counter()
        from src.director.engine import STAGES as DST
        d.on_progress = lambda stg, frac, msg: self.emit("scenario", label_pl=f"Scenariusz: {msg}",
                                                          percent=40 + 60 * (DST.index(stg) + frac) / len(DST) if stg in DST else None)
        try:
            if regenerate and concept is None:
                d.run(from_stage="interpretation")
            elif concept is not None:
                d.run(from_stage="bible")
            else:
                d.run()
        except InterruptedError as e:
            raise Cancelled(str(e)) from e
        self._check()
        self._repair_prompts(d, min_stage="bible" if concept is not None else None)
        self._repair_band_definitions(d)
        folder, _ = d.export(note="P7.1 tryb prosty")
        self._install_bank_plan(folder)
        try:
            d.stop_llm()  # free VRAM for P4/P5
        except Exception:  # noqa: BLE001
            pass
        self.state.add_timing("P3", time.perf_counter() - t0)

    def _repair_prompts(self, d, min_stage=None) -> list:
        """1.0.3: the prompts stage may finish with a clip that still fails the deterministic check (e.g. a camera
        movement that contradicts the motion prompt after all LLM retries). Every Director stage is then 'done', so
        running the Director again would change nothing: such clips get one fresh regeneration (new variant)."""
        import re
        try:
            v = d.validate_all()
        except Exception:  # noqa: BLE001
            return []
        kinds = {c["id"]: c.get("shot_kind") or "narrative" for c in (d.out("montage") or {}).get("clips") or []}
        bad = sorted({m.group(1) for x in v["errors"] for m in [re.match(r"prompts: (CLIP_\d+)", x)] if m}
                     & {k for k, kind in kinds.items() if kind == "narrative"})
        fixed = []
        for cid in bad:
            self._check()
            self.emit("scenario", label_pl=f"Scenariusz: poprawka promptu {cid}…")
            try:
                if not d.regenerate_clip(cid).get("errors"):
                    fixed.append(cid)
            except Exception:  # noqa: BLE001 — the scenario check reports what is still wrong
                pass
        if bad and d.first_pending():
            from src.director.engine import STAGES as DST
            fp = d.first_pending()
            if min_stage and DST.index(fp) < DST.index(min_stage):
                # 1.0.17: a concept change never repeats interpretation / concepts: the first own stage that is
                # really out of date (normally only the consistency check after the repaired prompts)
                fp = next((st for st in DST[DST.index(min_stage):]
                           if (d.state["stages"].get(st) or {}).get("status") != "done"
                           or d.state["stages"][st].get("deps_fp") != d._deps(st)), None)
            if fp:
                d.run(from_stage=fp)  # stages after prompts (consistency) are brought up to date
        if bad:
            self.state.update(lambda d: d.setdefault("x_prompt_repairs", []).append(
                {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "clips": bad, "fixed": fixed}))
        return fixed

    def _refresh_band_images(self, d) -> list:
        """1.0.5: after „Popraw zespół” the accepted reference images of the band (musicians, concert stage, studio) whose
        definition changed no longer show the band of the scenario: they go back to the storyboard queue as stale (all
        versions stay in the history, a locked image stays as it is). Story images are never touched. Nothing is
        generated here."""
        from src.director import bandcheck as BC
        if self.worker_running("storyboard"):
            return []
        bible = (d.out("bible") or {}).get("data") or {}
        sec = BC.sections(bible)
        ids = {m.get("id") for m in sec["musicians"]} | {(sec[k] or {}).get("id") for k in ("concert_stage", "studio")}
        ids.discard(None)
        if not ids:
            return []
        import contextlib
        import io
        from src.imagegen.runner import Runner
        try:
            with contextlib.redirect_stdout(io.StringIO()):  # the runner reports on stdout (absent under pythonw)
                r = Runner(self.pdir, mode=self.storyboard_mode())
                r.load_queue()
        except FileNotFoundError:
            return []
        out = []
        with r.store.transaction():
            for k in r.q["jobs"]:
                parts = k.split(":")
                if len(parts) < 2 or parts[0] not in ("char", "loc") or parts[1] not in ids:
                    continue
                s = r.store.slot(k)
                if not s or s.get("locked") or not s.get("accepted") or not s.get("scenario_changed"):
                    continue
                s["accepted"] = False
                s["status"] = "stale"
                s["stale_reason_pl"] = "poprawiona definicja zespołu (1.0.5) — referencja nie pasuje do nowego opisu"
                s["band_repair"] = s.pop("scenario_changed")
                out.append(k)
        return sorted(out)

    def _repair_band_definitions(self, d):
        """1.0.5: a band definition that fails the check (e.g. an invisible musician, a story place as the concert stage)
        is regenerated alone, with the band prompts that depend on it — the analysis and the story are not repeated."""
        from src.director import bandcheck as BC
        from src.director import performance as PERF
        try:
            if ((d.out("bible") or {}).get("data", {}).get("band") or {}).get("source") == "clip_bank":
                return None
            if not PERF.enabled(d.settings["budget"]) or not BC.check_definitions((d.out("bible") or {}).get("data") or {}):
                return None
            self.emit("scenario", label_pl="Scenariusz: poprawa błędnych definicji zespołu…")
            rep = d.repair_band(only_invalid=True)
        except (InterruptedError, Cancelled):
            raise
        except Exception as e:  # noqa: BLE001 — the scenario check reports what is still wrong
            rep = {"error": str(e)[:300]}
        self.state.update(lambda s: s.setdefault("x_band_repairs", []).append(
            {k: rep.get(k) for k in ("at", "mode", "check_before", "check_after", "error")}))
        return rep

    def _install_bank_plan(self, folder=None):
        from src.clipbank.integrate import install_plan
        folder = folder or self.state.director_dir()
        if folder:
            install_plan(self.pdir, _read_json(folder / "editing_plan.json") or {})

    def bank_alternatives(self, cid):
        from src.clipbank.integrate import alternatives
        d = self.get_director()
        ctx = d.load_context()
        catalog = ctx.get("clip_bank")
        m = d.out("montage") or {}
        clip = next((c for c in m.get("clips") or [] if c["id"] == cid and c.get("bank_clip_id")), None)
        if not catalog or not clip:
            return []
        uses = [s for s in m["shots"] if s.get("clip_id") == cid]
        return [r for r in alternatives(clip, catalog, uses, ctx) if r["clip_id"] != clip["bank_clip_id"]]

    def bank_coverage(self, prefer_reuse=False) -> dict:
        """1.0.9: bank coverage of the band shots of the current scenario — checked before the scenario is accepted
        and before the storyboard starts. ``planned`` is the plan as it is; the rest is a dry run of a new match of
        the missing shots only (nothing is written)."""
        from src.clipbank import integrate as CB
        d = self.get_director()
        ctx = d.load_context()
        m = d.out("montage") or {}
        perf = [c for c in m.get("clips") or [] if (c.get("shot_kind") or "narrative") != "narrative"]
        budget = d.settings.get("budget") or {}
        if not CB.bank_settings(budget)["use_clip_bank"] or not perf:
            return {"enabled": False, "ok": True, "total": len(perf), "planned": {"blocked": 0}}
        # 1.0.19: the dry-run match is deterministic in (band clips, shots, budget, bank catalogue, prefer_reuse). The
        # GUI asks for it after every task, on every scenario refresh and twice while accepting — it used to repeat the
        # whole match (and its log block) 3–4 times per click with nothing changed. Same inputs -> the cached report.
        import copy
        import hashlib
        key = hashlib.sha1(json.dumps([perf, m.get("shots") or [], budget, ctx.get("clip_bank"), bool(prefer_reuse)],
                                      sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()
        cache = getattr(self, "_bank_cov_cache", None) or {}
        if key in cache:
            rep = copy.deepcopy(cache[key])
        else:
            rep = CB.coverage_report(perf, m.get("shots") or [], ctx, budget, catalog=ctx.get("clip_bank"),
                                     prefer_reuse=prefer_reuse)
            cache = {**cache, key: copy.deepcopy(rep)}
            self._bank_cov_cache = dict(list(cache.items())[-4:])  # prefer_reuse variants of the current / last plan
        blocked = [c["id"] for c in perf if c.get("material") == "bank_unavailable"]
        rep["planned"] = {"from_bank": sum(bool(c.get("bank_clip_id")) for c in perf), "blocked": len(blocked),
                          "blocked_clip_ids": blocked,
                          "to_generate": sum(c.get("consumes_ai_budget", True) and c.get("material") != "bank_unavailable"
                                             for c in perf)}
        rep["repairable"] = bool(blocked) and rep["blocked"] < len(blocked)
        if blocked and rep["repairable"]:
            rep["proposals"].insert(0, {"action": "rematch_missing",
                                        "label_pl": f"Uzupełnij brakujące ujęcia ({len(blocked) - rep['blocked']} z "
                                                    f"{len(blocked)} można dobrać bez powtarzania scenariusza)."})
        rep["ok"] = rep["ok"] and not blocked
        return rep

    @staticmethod
    def coverage_text(rep: dict) -> str:
        if not rep.get("enabled"):
            return ""
        pl = rep.get("planned") or {}
        lines = [f"Bank klipów ({rep.get('band_name') or rep.get('band_id')}, {rep.get('aspect')}): "
                 f"{rep['total']} ujęć zespołu — z banku {pl.get('from_bank', rep['from_bank'])}, "
                 f"nowe generacje {pl.get('to_generate', rep['to_generate'])}, nierozwiązane {pl.get('blocked', rep['blocked'])}."]
        if rep.get("needs_references_pl"):
            lines.append("Brakujące referencje: " + ", ".join(rep["needs_references_pl"]) + ".")
        if rep.get("missing_reference_warnings"):
            from src.clipbank import references as R
            lines.append("Bez zdjęcia referencyjnego (zostanie wygenerowane z opisu): "
                         + ", ".join(R.SLOTS.get(k, (k,))[0] for k in rep["missing_reference_warnings"]) + ".")
        if rep.get("over_cap_note_pl"):
            lines.append(rep["over_cap_note_pl"])
        for p in rep.get("proposals") or []:
            lines.append("• " + p["label_pl"])
        return "\n".join(lines)

    def rematch_missing_bank(self, prefer_reuse=True, resume=True):
        """1.0.9: match ONLY the unresolved band shots again (bank footage first), keep every generated / accepted
        storyboard frame and finished generation, do not repeat music analysis, lyrics sync or the scenario, then
        continue the storyboard queue."""
        report = self.reselect_bank(only_missing=True, prefer_reuse=prefer_reuse, resume=resume)
        return report

    def reselect_bank(self, replacement=None, only_missing=False, prefer_reuse=False, resume=False):
        if any(self.worker_running(stage) for stage in ("storyboard", "shots", "edit")):
            raise RuntimeError("Poczekaj na zakończenie bieżącego etapu produkcji.")
        if self.state.format_mismatch("scenario"):
            raise ValueError("Format scenariusza różni się od formatu projektu. Zaktualizuj scenariusz dla wybranego formatu.")
        d = self.get_director()
        old_bible = (d.out("bible") or {}).get("data") or {}
        old_band = old_bible.get("band") or {}
        gate = self.state.gate("scenario")
        accepted = bool(gate.get("accepted") or d.accepted)
        later = {stage: self.state.gate(stage) for stage in ("storyboard", "shots")}
        report = d.reselect_bank(replacement, only_missing=only_missing, prefer_reuse=prefer_reuse)
        new_band = (d.out("bible") or {}).get("data", {}).get("band") or {}
        folder, _ = d.export(note="Uzupełnienie brakujących ujęć z banku" if only_missing else "Ponowny dobór klipów z banku")
        if new_band.get("source") == "clip_bank" and old_band.get("bank_band_id") != new_band.get("bank_band_id"):
            self._retire_band_selections(old_band, (d.out("montage") or {}).get("clips") or [])
        self._install_bank_plan(folder)
        if accepted:
            d.accept_scenario(version=folder.name)
            self.state.accept("scenario", gate.get("kind") or "manual")
            self.refresh_image_plan(force=True)
        for stage, get_items in (("storyboard", self.state.storyboard_items), ("shots", self.state.shot_items)):
            self.state.unaccept(stage)
            items = get_items()
            if accepted and later[stage].get("accepted") and items and all(i["status"] == "accepted" for i in items):
                self.state.accept(stage, later[stage].get("kind") or "manual")
        blocked = sum(c.get("material") == "bank_unavailable" for c in (d.out("montage") or {}).get("clips") or [])
        report["blocked_after"] = blocked
        # 1.0.9: after a repair of the missing shots the storyboard queue continues by itself (nothing else repeats)
        self.set_storyboard_auto(bool(resume and accepted and not blocked))
        self.state.unaccept("edit")
        self.state.update(lambda s: s.pop("x_edit", None))
        if only_missing:
            label = (f"Uzupełniono brakujące ujęcia: z banku {report['matched']} (w tym ponad limit {report.get('over_cap', 0)}), "
                     f"do wygenerowania {report.get('to_generate', 0)}, nierozwiązane {blocked}.")
        else:
            label = report.get("reason_pl") or f"Dopasowane miejsca w planie: {report['matched']}."
        self.emit("scenario", label_pl=label, percent=100)
        return report

    def _retire_band_selections(self, band, clips):
        sections = band.get("sections") or {}
        ids = set(sections.get("musicians") or []) | {sections.get("concert_stage"), sections.get("studio")}
        perf = {c["id"] for c in clips if c.get("shot_kind") in ("performance_concert", "performance_studio")}
        images = self.image_store()
        videos = self.video_store()
        with images.transaction():
            for slot in images.data["slots"].values():
                if slot.get("target") in (perf if slot.get("kind") == "clip" else ids):
                    slot.update(chosen=None, accepted=False, locked=False, status="pending")
            images.save()
        with videos.transaction():
            for cid in perf:
                slot = videos.clip(cid)
                if slot and not (videos.chosen_video(cid) or {}).get("bank_clip_id"):
                    slot.update(chosen=None, accepted=False, locked=False, status="pending", production_ready=False)
            videos.save()

    def scenario_check(self) -> dict:
        """1.0.2: is the current scenario complete and valid (accept is allowed only then)?
        All Director stages done, scenes, shots and clips present, deterministic validation without errors."""
        out = {"ok": False, "scenes": 0, "shots": 0, "clips": 0, "errors": [], "warnings": [], "segments_source": None}
        try:
            d = self.get_director()
            d.load_context()
        except Exception as e:  # noqa: BLE001
            out["errors"].append(str(e))
            return out
        out["segments_source"] = d.ctx.get("segments_source")
        status = d.status()
        out["stages"] = {k: v.get("status") for k, v in status.items()}
        m = d.out("montage") or {}
        out["scenes"] = len(((d.out("story") or {}).get("data") or {}).get("scenes") or [])
        out["shots"], out["clips"] = len(m.get("shots") or []), len(m.get("clips") or [])
        bad = [k for k, v in status.items() if v.get("status") != "done"]
        if bad:
            first = bad[0]
            err = (d.state["stages"].get(first) or {}).get("error")
            from src.director.engine import STAGES_PL as DPL
            spl = {"needs_update": "wymaga aktualizacji", "pending": "jeszcze nie wykonany", "error": "błąd",
                   "cancelled": "anulowany", "waiting_for_user": "czeka na wybór koncepcji"}
            out["errors"].append(f"Etap reżysera „{DPL.get(first, first)}”: {spl.get(status[first].get('status'), status[first].get('status'))}"
                                 + (f" — {err}" if err else ""))
        for k, n in (("scenes", "scen"), ("shots", "ujęć"), ("clips", "klipów")):
            if not out[k]:
                out["errors"].append(f"Scenariusz nie ma {n}.")
        if not bad:
            v = d.validate_all()
            out["errors"] += v["errors"]
            out["warnings"] = v["warnings"]
        if self.state.format_mismatch("scenario"):
            out["errors"].append("Scenariusz powstał dla innego formatu obrazu.")
        if not bad:  # 1.0.9: bank coverage is known before the scenario is accepted, never at 75 % of the storyboard
            try:
                cov = self.bank_coverage()
            except Exception as e:  # noqa: BLE001 — the check reports, it never hides the scenario
                cov = {"enabled": False, "error": str(e)[:200]}
            out["bank_coverage"] = cov
            if cov.get("enabled"):
                if not cov["ok"]:
                    out["errors"].append("Nierozwiązane ujęcia zespołu: "
                                         + ", ".join((cov.get("planned") or {}).get("blocked_clip_ids") or cov["blocked_clip_ids"])
                                         + ".\n" + self.coverage_text(cov))
                elif cov.get("over_cap") or cov.get("missing_reference_warnings"):
                    out["warnings"].append(self.coverage_text(cov))
            ls_alloc = ((m.get("performance") or {}).get("allocation") or {}).get("lipsync") or {}
            if ls_alloc.get("enabled") and float(ls_alloc.get("vocal_share_target") or 0.0) > 0:
                for cf in m.get("conflicts") or []:
                    if cf.get("kind") == "lipsync_no_vocalist_reference":
                        out["errors"].append(cf.get("message_pl") or "Brak referencji wokalisty dla Lip-Sync.")
                    elif cf.get("kind") == "lipsync_zero_planned":
                        out["warnings"].append(cf.get("message_pl") or "Nie zaplanowano ujęć Lip-Sync.")
                if ls_alloc.get("lipsync_clips_count", 0) == 0 and float(ls_alloc.get("band_vocal_seconds") or ls_alloc.get("active_vocal_band_seconds") or 0.0) > 0.2:
                    msg = (ls_alloc.get("zero_reason_pl")
                           or "Lip-Sync aktywny i wykryto wokal, ale zaplanowano 0 ujęć śpiewających.")
                    if msg not in out["warnings"]:
                        out["warnings"].append(msg)
        out["ok"] = not out["errors"]
        return out

    def accept_scenario(self, kind="manual"):
        if self.state.format_mismatch("scenario"):
            raise ValueError("Scenariusz powstał dla innego formatu obrazu — kliknij „Generuj scenariusz”, aby go zaktualizować.")
        chk = self.scenario_check()
        if not chk["ok"]:
            raise ValueError("Scenariusz jest niekompletny i nie może zostać zaakceptowany:\n• " + "\n• ".join(chk["errors"][:6])
                             + "\n\nKliknij „Generuj scenariusz” — powtórzony zostanie tylko wadliwy etap reżysera.")
        d = self.get_director()
        if not (d.state.get("exports") or []):
            d.export(note="akceptacja")
        if not d.accepted:
            d.accept_scenario()
        self._install_bank_plan()
        self.state.accept("scenario", kind)

    def scenario_view(self):
        """Everything stage 1 shows (from the director's own outputs)."""
        d = self.get_director()
        try:
            d.load_context()
        except Exception:  # noqa: BLE001
            pass
        interp = d.out("interpretation") or {}
        concepts = (d.out("concepts") or {}).get("concepts") or []
        bible = d.out("bible") or {}
        story = d.out("story") or {}
        shot_plan = d.out("shot_plan") or {}
        montage = d.out("montage") or {}
        return {"interpretation": interp, "concepts": concepts, "chosen_concept": d.settings.get("chosen_concept"),
                "bible": bible, "story": story, "shot_plan": shot_plan, "montage": montage, "accepted": d.accepted,
                "estimate": self.estimate(), "settings": d.settings, "status": d.status() if d.ctx else None}

    # ------------------------------------------------------------------ estimates (local benchmarks)
    def estimate(self) -> dict:
        from src.clipbank.integrate import is_bank_material
        from src.director import clipcheck as CC
        from src.postprocess import profiles as PF
        from src.videogen.procedural import classify_procedural
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else {}
        gq = _read_json(d / "generation_queue.json") if d else {}
        shots = len((ep or {}).get("shots") or [])
        all_clips = (gq or {}).get("clips") or []
        clips = [c for c in all_clips if not is_bank_material(c.get("neutral") or c)]
        n_bank = sum(bool((c.get("neutral") or c).get("bank_clip_id")) for c in all_clips)
        video_slots = (self.state.videos() or {}).get("clips") or {}
        ready = {i["clip_id"] for i in self.state.shot_items() if i.get("status") in ("accepted", "review") and not i.get("stale")}
        n_proc = new_ai = 0
        for raw in clips:
            c = raw.get("neutral") or raw
            cid = c.get("clip_id")
            force_ai = bool((video_slots.get(cid) or {}).get("force_ai"))
            kind, details = CC.material_of({**c, "image_prompt_en": c.get("keyframe_prompt_en")})
            procedural = classify_procedural(c, p4_material={"kind": kind, **details}, force_ai=force_ai)[0]
            n_proc += procedural
            new_ai += not procedural and cid not in ready
        n_clips = len(clips)
        ia = self.state.images() or {}
        n_refs = sum(1 for s in (ia.get("slots") or {}).values() if s.get("kind") != "clip") or 6
        prof = PF.load().get(self.state.data["inputs"].get("quality_profile") or "standard", PF.DEFAULTS["standard"])
        clip_s = self._measured("clip", prof.get("video_generator")) or DEFAULT_SECONDS.get(f"clip_{prof.get('video_generator')}", 45.0)
        img_s = self._measured("image") or DEFAULT_SECONDS["image"]
        dur = float((_read_json(self.pdir / "analysis.json") or {}).get("audio", {}).get("duration_seconds") or 180.0)
        p7 = _p7_estimate(prof, dur)
        p4 = DEFAULT_SECONDS["server_start"] + (n_refs * 2 + n_clips) * img_s
        p5 = DEFAULT_SECONDS["server_start"] + (n_clips - n_proc) * clip_s + n_proc * DEFAULT_SECONDS["clip_procedural"]
        return {"shots": shots, "clips": n_clips, "procedural_clips": n_proc, "images": n_refs * 2 + n_clips,
                "new_ai": new_ai, "bank_seconds_saved": round(n_bank * (img_s + clip_s)),
                "seconds": {"P4": round(p4), "P5": round(p5), "P6": DEFAULT_SECONDS["p6"], "P7": round(p7)},
                "total_seconds": round(p4 + p5 + DEFAULT_SECONDS["p6"] + p7), "basis_pl": "pomiary RTX 5070 Ti (P4–P7) i historia projektu"}

    def _measured(self, kind, gen=None):
        if kind == "clip":
            va = self.state.videos() or {}
            t = [(v.get("benchmark") or {}).get("total_seconds") for v in (va.get("videos") or {}).values()
                 if not v.get("procedural") and (gen is None or v.get("model") == gen)]
        else:
            ia = self.state.images() or {}
            t = [(i.get("qc") or {}).get("seconds") or i.get("seconds") for i in (ia.get("images") or {}).values()]
        t = [x for x in t if x]
        return sum(t) / len(t) if t else None

    # ------------------------------------------------------------------ worker processes (P4 / P5)
    def _worker(self, stage, args, control_name, label_pl, progress_fn):
        from src import logging_hub as LH
        from src.process_utils import silent_popen, stream_pipe
        env = paths.child_env({"PYTHONPATH": str(paths.ROOT)})
        assets = self.pdir / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        self.control_file = assets / control_name
        self.control_file.unlink(missing_ok=True)
        LH.log("orchestrator", "INFO", f"Start etapu {stage}: {label_pl}")
        self.proc = silent_popen([str(COMFY_PY), *args, "--parent-pipe"], cwd=str(paths.ROOT), env=env,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 encoding="utf-8", errors="replace",
                                 log_module=f"worker.{stage}", log_cmd=True, log_level="INFO")
        self.state.set_running(stage, label_pl=label_pl, worker_pid=self.proc.pid)
        err = []
        err_t = stream_pipe(self.proc.stderr, log_module=f"worker.{stage}", level="WARNING", collect=err, max_collect=400)
        last = {}
        for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                if line.strip():
                    LH.log(f"worker.{stage}", "DEBUG", line.rstrip())
                continue
            last = ev
            ev_kind = ev.get("event")
            if ev_kind in ("image", "clip_done", "video", "server_ready", "error", "warning", "stage", "model_loaded"):
                LH.log(f"worker.{stage}", "ERROR" if ev_kind == "error" else "INFO",
                       ev.get("message_pl") or ev.get("message") or json.dumps(ev, ensure_ascii=False)[:300])
            progress_fn(ev)
        rc = self.proc.wait()
        err_t.join(timeout=3)
        LH.log("orchestrator", "INFO" if rc in (0, 3) else "ERROR", f"Zakończono worker etapu {stage} (kod={rc})")
        self.state.set_running(None)
        try:
            self.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        self.proc = None
        if self._cancel:
            raise Cancelled("Anulowano")
        if rc not in (0, 3):
            raise RuntimeError(f"Proces {args[1]} zakończył się błędem ({rc}): " + " | ".join(err[-4:]))
        return last

    # ------------------------------------------------------------------ STAGE 2: P4 storyboard
    def bank_zero_match(self) -> dict | None:
        """1.0.14: the bank is enabled with a share > 0, the scenario has band shots, but not one bank clip was
        matched — the storyboard would generate everything. Returns the warning (None when there is nothing to ask)."""
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        if not ep:
            return None
        budget = (ep.get("config") or {}).get("budget") or {}
        from src.clipbank import integrate as CB
        bs = CB.bank_settings(budget)
        try:  # the project's current settings count too: a plan made while the bank was off is not a silent pass
            cur = CB.bank_settings({**budget, **{k: v for k, v in self.band_settings().items() if v is not None}})
        except Exception:  # noqa: BLE001
            cur = bs
        if cur["use_clip_bank"] and cur["clip_bank_max_share"] > 0 and not (bs["use_clip_bank"] and bs["clip_bank_max_share"] > 0):
            bs = {**cur, "_plan_without_bank": True}
        perf = [c for c in ep.get("clips") or [] if (c.get("shot_kind") or "narrative") != "narrative"]
        cb = ((ep.get("performance") or {}).get("clip_bank")) or {}
        if not bs["use_clip_bank"] or bs["clip_bank_max_share"] <= 0 or not perf:
            return None
        matched = cb.get("matched") or sum(bool(c.get("bank_clip_id")) for c in perf)
        if matched:
            return None
        key = f"{ep.get('version') or ''}|{ep.get('created_at') or ''}|{len(perf)}|{bs['clip_bank_max_share']}"
        ack = (self.state.data.get("x_bank_zero_ack") or {}).get("key")
        return {"key": key, "acknowledged": ack == key, "band_shots": len(perf),
                "band_id": cb.get("band_id"), "reason_pl": cb.get("reason_pl") or "brak pasujących klipów",
                "message_pl": (f"Bank klipów jest włączony (limit {100 * bs['clip_bank_max_share']:.0f}%), ale nie dopasowano "
                               f"żadnego klipu do {len(perf)} ujęć zespołu (zespół: {cb.get('band_id') or 'brak'}; "
                               f"powód: {cb.get('reason_pl') or 'brak pasujących klipów'}). Wszystkie ujęcia zespołu "
                               "zostaną wygenerowane przez AI."
                               + (" Plan reżysera powstał przy wyłączonym banku — przelicz plan (Reżyser → montaż), "
                                  "aby użyć banku." if bs.get("_plan_without_bank") else ""))}

    def acknowledge_bank_zero(self):
        """1.0.14: the user's explicit consent to start the storyboard without any bank clip."""
        w = self.bank_zero_match()
        if w:
            self.state.update(lambda d: d.update(x_bank_zero_ack={"key": w["key"], "at": time.strftime("%Y-%m-%d %H:%M:%S")}))
            from src import logging_hub as LH
            LH.log("clipbank", "WARNING", "Użytkownik potwierdził start storyboardu bez klipów z banku: " + w["message_pl"])

    def run_storyboard(self, slots=None, retry_failed=False, force=False, mode="auto", variants=None):
        st = self.state
        if not st.gate("scenario").get("accepted"):
            raise PermissionError("Najpierw zaakceptuj scenariusz (etap 1).")
        zero = self.bank_zero_match()
        if zero and not zero["acknowledged"]:  # 1.0.14: never silently ignore an enabled bank that matched nothing
            self.set_storyboard_auto(False)
            raise BankZeroMatchError(zero["message_pl"] + " Potwierdź start bez banku albo popraw ustawienia banku.")
        blocked = sorted(k for k, c in (st.bank_materials() or {}).items() if c.get("material") == "bank_unavailable")
        if blocked:  # 1.0.9: stop before any image is made, with the repair that resolves it
            self.set_storyboard_auto(False)
            raise PermissionError(f"Ujęcia zespołu bez materiału: {', '.join(blocked)}. Użyj „Uzupełnij brakujące ujęcia” "
                                  "(dobór z banku tego samego zespołu) albo zaimportuj referencje zespołu w Banku klipów "
                                  "(„Edytuj zespół”). Gotowe klatki zostaną zachowane.")
        st.clear_error("storyboard")
        self.apply_a2v_start_images()  # 1.0.15: accepted singer pictures of the band are used, not generated again
        if slots is None and not retry_failed and not force:
            self.set_storyboard_auto(True)  # 1.0.4: one start — the queue continues by itself after every acceptance
        args = ["-m", "src.imagegen.runner", "--project", str(self.pdir), "--mode", mode]
        if slots:
            args += ["--slots", ",".join(slots)]
        if retry_failed:
            args.append("--retry-failed")
        if force:
            args.append("--force")
        if variants:
            args += ["--variants", str(int(variants))]
        t0 = time.perf_counter()
        counter = {"done": 0, "total": None}

        def prog(ev):
            k = ev.get("event")
            if k in ("queue", "plan", "start") and ev.get("total"):
                counter["total"] = ev["total"]
            if k == "image":
                counter["done"] += 1
            pct = 100.0 * counter["done"] / counter["total"] if counter["total"] else None
            self.emit("storyboard", label_pl=_p4_label(ev), percent=pct, event=ev)
        try:
            last = self._worker("storyboard", args, "image_queue.control.json", "Generowanie storyboardu", prog) or {}
            st.add_timing("P4", time.perf_counter() - t0)
            # 1.0.4: the result is judged from the dependency graph, never from "the worker ended": a run that made
            # nothing because everything waits for the user is not a finished storyboard (it used to show 100 %)
            ov = self.storyboard_overview(mode=mode)
            self.last_storyboard = {"overview": ov, "made": int(last.get("done") or 0)}
            if ov["complete"]:
                label = ("Storyboard gotowy — wszystkie klatki zaakceptowane." if ov["frames"]["accepted"] == ov["frames"]["total"]
                         else "Wszystkie klatki storyboardu gotowe — " + (ov["user_action_pl"] or "zaakceptuj je."))
            elif ov["runnable"]:
                label = f"Kolejka storyboardu: {len(ov['runnable'])} obrazów do wygenerowania."
            else:
                label = "Storyboard niekompletny — " + (ov["user_action_pl"] or "brak zadań możliwych do wykonania.")
            self.emit("storyboard", "done", label_pl=label, percent=ov["percent"], complete=ov["complete"],
                      user_action_pl=ov["user_action_pl"], runnable=len(ov["runnable"]), made=int(last.get("done") or 0))
        except Cancelled:
            st.add_timing("P4", time.perf_counter() - t0)
            self.emit("storyboard", "cancelled", label_pl="Anulowano — gotowe obrazy zostały zachowane")
        except Exception as e:  # noqa: BLE001
            from src import logging_hub as LH
            from src.error_classifier import classify_error
            LH.log_exception("orchestrator.storyboard", f"Błąd etapu storyboard: {e}", e)
            info = classify_error(e)
            st.set_error("storyboard", info["summary_pl"], info["hint_pl"])
            self.emit("storyboard", "error", label_pl=info["summary_pl"], hint_pl=info["hint_pl"], category=info["category"])
            raise

    # ------------------------------------------------------------------ 1.0.4 storyboard graph / automatic queue
    def refresh_image_plan(self, force=False) -> bool:
        """Rebuild ``image_queue.json`` from the accepted scenario when it was planned by older code (or ``force``),
        without generating anything. Never while a P4 worker runs (the worker owns the queue then)."""
        q = _read_json(self.pdir / "assets" / "image_queue.json") or {}
        if self.worker_running("storyboard") or not self.state.gate("scenario").get("accepted"):
            return False
        from src.imagegen import plan as P
        version = self.state.director_dir()
        if not force and q.get("planner") == P.PLAN_VERSION and version and q.get("director_version") == version.name:
            return False
        from src.imagegen.runner import Runner
        Runner(self.pdir, mode=self.storyboard_mode()).load_queue()
        return True

    def storyboard_mode(self) -> str:
        """Runner mode of the project: automatic acceptance only in work mode A (auto)."""
        return "auto" if self.state.data["inputs"].get("work_mode") == "auto" else "manual"

    def storyboard_graph(self, mode=None):
        from src.production import sbgraph as G
        from src.imagegen import plan as P
        q = _read_json(self.pdir / "assets" / "image_queue.json") or {}
        ia = self.state.images() or {}
        q.setdefault("jobs", {})
        ia.setdefault("slots", {})
        ia.setdefault("images", {})
        for item in self.state.storyboard_items():
            if not item.get("bank_material"):
                continue
            k = item["slot"]
            ready = item["status"] == "accepted"
            q["jobs"][k] = {"status": "done" if ready else "failed",
                            "last_error": item.get("bank_blocked_pl") or "Dobierz ponownie klipy z banku."}
            ia["slots"][k] = {"chosen": k if ready else None, "accepted": ready}
            if ready:
                ia["images"][k] = {"path": item["path"]}
        names = {}
        vdir = self.state.director_dir()
        if vdir and (vdir / "visual_bible.json").exists():
            names = G.target_names((P.load_export(vdir)["bible"]))
        regen = [t["params"].get("key") for t in self.open_regen("image")]
        running = [k for k, j in (q.get("jobs") or {}).items() if j.get("status") == "running"] if self.worker_running("storyboard") else []
        return G.from_files(ia, q, mode=mode or self.storyboard_mode(), regen_open=regen, names=names, running=running)

    def storyboard_overview(self, mode=None) -> dict:
        try:
            self.refresh_image_plan()
        except Exception:  # noqa: BLE001 — the view must still show what exists
            pass
        return self.storyboard_graph(mode).overview(self.state.clip_order())

    def storyboard_auto_active(self) -> bool:
        return bool((self.state.data.get("x_storyboard_auto") or {}).get("active"))

    def set_storyboard_auto(self, active: bool):
        """One click starts the storyboard session: from then on every acceptance / regeneration continues the queue
        automatically until all required start frames exist. Ends with the storyboard acceptance."""
        cur = self.state.data.get("x_storyboard_auto") or {}
        if bool(cur.get("active")) == bool(active):
            return
        self.state.update(lambda d: d.update(x_storyboard_auto={"active": bool(active),
                                                                "at": time.strftime("%Y-%m-%d %H:%M:%S")}))

    def storyboard_next(self) -> list:
        """Images the automatic session may generate now ([] when nothing is runnable, a worker runs or the session is
        off). The caller starts one worker for them — never a second generator."""
        if not self.storyboard_auto_active() or self.worker_running("storyboard") or self.state.gate("storyboard").get("accepted"):
            return []
        if not self.state.gate("scenario").get("accepted"):
            return []
        return self.storyboard_overview()["runnable"]

    def image_store(self):
        from src.imagegen.assets import AssetStore as ImageStore
        return ImageStore(self.pdir)

    def accept_images(self, slots, value=True):
        """Accept (or un-accept) the CHOSEN existing image of each slot — never generates anything.
        1.0.19: a slot without an image (a frame still waiting for its references) cannot be accepted: it used to be
        marked "accepted" with no picture, which hid it from the queue for good."""
        s = self.image_store()
        if value:
            s.reload()
            empty = [k for k in slots if not s.chosen_image(k)]
            if empty:
                raise ValueError("Nie można zaakceptować elementu bez obrazu: " + ", ".join(empty[:6])
                                 + (" …" if len(empty) > 6 else "") + " — ten obraz jeszcze nie powstał.")
        for k in slots:
            s.set_accepted(k, value)
        from src import logging_hub as LH
        LH.log("production", "INFO", f"Storyboard: {'zaakceptowano' if value else 'cofnięto akceptację'} "
                                     f"{len(slots)} obraz(ów) bez generowania: {', '.join(slots[:8])}"
                                     + (" …" if len(slots) > 8 else ""))

    def accept_all_valid_images(self):
        """Accept every generated clip start frame / reference whose QC passed (not rejected, not stale)."""
        acc = []
        ia = self.state.images() or {}
        imgs = ia.get("images") or {}
        for k, s in (ia.get("slots") or {}).items():
            im = imgs.get(s.get("chosen"))
            if not im or s.get("accepted") or s.get("status") in ("failed", "rejected", "stale", "generating", "queued"):
                continue
            if (im.get("qc") or {}).get("pass", True):
                acc.append(k)
        if acc:
            self.accept_images(acc)
        return acc

    def accept_storyboard(self, kind="manual"):
        items = self.state.storyboard_items()
        wrong = [i["clip_id"] for i in items if i.get("format_mismatch")]
        if wrong:
            raise ValueError(f"Klatki w innym formacie niż projekt ({FMT.ASPECTS.get(self.aspect(), self.aspect())}): "
                             + ", ".join(wrong) + " — użyj „Generuj brakujące”.")
        missing = [i["clip_id"] for i in items if i["status"] in ("missing", "rejected")]
        if missing:
            raise ValueError("Brakujące lub odrzucone klatki: " + ", ".join(missing))
        if kind == "manual":
            self.accept_images([i["slot"] for i in items if i["status"] != "accepted"] +
                               [r["slot"] for r in self.state.reference_items() if r["status"] == "review"])
        self.state.accept("storyboard", kind)
        if kind == "manual":
            self.save_a2v_start_images()
        self.set_storyboard_auto(False)  # 1.0.4: the automatic storyboard session ends with its acceptance

    # ------------------------------------------------------------------ 1.0.15 A2V start images (ClipBank)
    def _a2v_plan(self):
        """(A2V clips of the exported plan in TIMELINE order, bank band the Visual Bible was built from, aspect)."""
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        bible = (_read_json(d / "visual_bible.json") or {}).get("bible") if d else None
        first = {}
        for sh in (ep or {}).get("shots") or []:
            if sh.get("clip_id") and sh["clip_id"] not in first:
                first[sh["clip_id"]] = float(sh.get("start") or 0.0)
        clips = [c for c in (ep or {}).get("clips") or [] if A2V.is_a2v(c)]
        clips.sort(key=lambda c: (first.get(c["id"], 1e9), c["id"]))
        return clips, ((bible or {}).get("band") or {}).get("bank_band_id"), self.aspect()

    @staticmethod
    def _a2v_venue(c) -> str:
        return c.get("performance_venue") or ("concert" if c.get("shot_kind") == "performance_concert" else "studio")

    def _a2v_current(self, store, clips, bank, band_id) -> dict:
        """{clip_id: (sha256 used for the spread, from bank?, chosen manually?)} of the current start pictures."""
        from src.clipbank import a2v_images as AI
        by_file = {r["file"]: r["sha256"] for r in AI.entries(bank, band_id)} if band_id else {}
        out = {}
        for c in clips:
            im = store.chosen_image(f"clip:{c['id']}:start") or {}
            if not im:
                continue
            if im.get("a2v_bank"):
                sha = im.get("a2v_bank_sha256") or by_file.get(im.get("source_file_name")) or im.get("sha256")
                out[c["id"]] = (sha, True, bool(im.get("a2v_manual")))
            else:
                out[c["id"]] = (im.get("sha256"), False, True)
        return out

    def _a2v_import(self, store, cid, row, band_id, manual=False):
        from src.clipbank import a2v_images as AI
        key = f"clip:{cid}:start"
        src = AI.cropped_copy(row, self.pdir / "work" / "a2v_crops") if row.get("crop") else Path(row["path"])
        im = store.add_image(key, src_path=str(src), choose=True, meta={
            "model": "import", "workflow": "import", "a2v_bank": True, "bank_band_id": band_id,
            "source_file_name": Path(row["path"]).name, "a2v_bank_sha256": row["sha256"], "a2v_crop": row.get("crop"),
            "a2v_look": row.get("look"), "a2v_manual": bool(manual), "generation_seconds": 0.0,
            "prompt": "obraz startowy A2V z Banku klipów" + (" (wybrany ręcznie)" if manual else ""),
        })
        store.set_accepted(key, True)
        return im

    def _a2v_inputs(self, bank=None):
        from src.clipbank import a2v_images as AI
        from src.clipbank.store import default_bank
        clips, band_id, aspect = self._a2v_plan()
        for c in clips:
            selected = c.get("bank_band_id") or band_id
            if band_id and selected != band_id:
                raise ValueError("Plan A2V i projekt wskazują różne zespoły.")
        bank = (bank or default_bank()) if band_id else None
        if bank is not None and not bank.get_band(band_id):
            bank = None
        if bank is not None:
            AI.ensure_analysis(bank, band_id, aspect)
        return clips, band_id, aspect, bank

    def apply_a2v_start_images(self, bank=None) -> list[str]:
        """Give every singing shot without a start picture an accepted picture of ITS band from the ClipBank.
        1.0.20: all compatible pictures (venue, singer, orientation or a face-safe crop) are spread evenly in timeline
        order, consecutive shots never share a picture; existing / manual pictures are kept (never an error)."""
        clips, band_id, aspect, bank = self._a2v_inputs(bank)
        if not clips or bank is None:
            return []
        from src.clipbank import a2v_images as AI
        store, done = self.image_store(), []
        for c in clips:
            im = store.chosen_image(f"clip:{c['id']}:start") or {}
            if im.get("bank_band_id") and im["bank_band_id"] != band_id:
                raise ValueError("Klatka startowa należy do innego zespołu.")
        cur = self._a2v_current(store, clips, bank, band_id)
        plan = AI.distribute(bank, band_id, [{**c, "performance_venue": self._a2v_venue(c)} for c in clips], aspect,
                             fixed={cid: v[0] for cid, v in cur.items()})
        for c in clips:
            row = plan.get(c["id"])
            if c["id"] in cur or not row or not Path(row["path"]).is_file():
                continue
            self._a2v_import(store, c["id"], row, band_id)
            done.append(c["id"])
        if done:
            from src import logging_hub as LH
            LH.log("orchestrator.a2v", "INFO", "Obrazy startowe A2V z Banku klipów: " + ", ".join(
                f"{cid}={plan[cid]['sha256'][:10]}" + (" (kadr)" if plan[cid].get("crop") else "") for cid in done))
        return done

    def redistribute_a2v_start_images(self, bank=None, include_manual=False) -> list[dict]:
        """Spread the band pictures evenly over ALL singing shots again (the user's own pictures and pictures chosen
        by hand stay unless ``include_manual``). A changed picture is a new accepted version (history kept); the
        A2V take that used the old one is marked for regeneration."""
        clips, band_id, aspect, bank = self._a2v_inputs(bank)
        if not clips or bank is None:
            return []
        from src.clipbank import a2v_images as AI
        store = self.image_store()
        cur = self._a2v_current(store, clips, bank, band_id)
        keep = {cid: v[0] for cid, v in cur.items() if (v[2] and not include_manual) or not v[1]}
        locked = {c["id"] for c in clips if (store.slot(f"clip:{c['id']}:start") or {}).get("locked")}
        keep.update({cid: cur[cid][0] for cid in locked if cid in cur})
        plan = AI.distribute(bank, band_id, [{**c, "performance_venue": self._a2v_venue(c)} for c in clips], aspect,
                             fixed=keep)
        changes = []
        for c in clips:
            row = plan.get(c["id"])
            if not row or c["id"] in keep or (cur.get(c["id"]) or (None,))[0] == row["sha256"]:
                continue
            self._a2v_import(store, c["id"], row, band_id)
            changes.append({"clip_id": c["id"], "from": (cur.get(c["id"]) or (None,))[0], "to": row["sha256"],
                            "crop": row.get("crop"), "look": row.get("look")})
        from src import logging_hub as LH
        LH.log("orchestrator.a2v", "INFO", f"Równomierny rozkład obrazów startowych A2V: {len(changes)} zmian — "
               + ", ".join(f"{x['clip_id']}→{x['to'][:10]}" for x in changes))
        return changes

    def a2v_bank_candidates(self, clip_id: str, bank=None) -> dict:
        """Compatible bank pictures for one singing shot (for the manual choice), with their use in this project and
        a warning when a neighbouring singing shot already shows the same picture or look."""
        clips, band_id, aspect, bank = self._a2v_inputs(bank)
        c = next((x for x in clips if x["id"] == clip_id), None)
        if c is None or bank is None:
            return {"clip_id": clip_id, "rows": [], "current": None}
        from src.clipbank import a2v_images as AI
        store = self.image_store()
        cur = self._a2v_current(store, clips, bank, band_id)
        rows = AI.compatible(bank, band_id, venue=self._a2v_venue(c), aspect=aspect, gender=c.get("vocalist_gender"),
                             vocalist_id=c.get("vocalist_id"))
        look_of = {r["sha256"]: r["look"] for r in rows}
        i = [x["id"] for x in clips].index(clip_id)
        neigh = [clips[j]["id"] for j in (i - 1, i + 1) if 0 <= j < len(clips)]
        out = []
        for r in rows:
            users = [cid for cid, v in cur.items() if v[0] == r["sha256"]]
            near = [n for n in neigh if n in cur and (cur[n][0] == r["sha256"] or look_of.get(cur[n][0]) == r["look"])]
            out.append({"sha256": r["sha256"], "file": r["file"], "path": r["path"], "aspect": r["aspect"],
                        "venue": r["venue"], "crop": r.get("crop"), "look": r["look"], "used_by": users,
                        "neighbour_conflict": near, "current": (cur.get(clip_id) or (None,))[0] == r["sha256"]})
        return {"clip_id": clip_id, "current": (cur.get(clip_id) or (None,))[0], "rows": out, "aspect": aspect}

    def choose_a2v_bank_image(self, clip_id: str, sha256: str, bank=None) -> dict:
        """Manual choice of an alternative bank start picture for one singing shot (accepted, kept on redistribution)."""
        clips, band_id, aspect, bank = self._a2v_inputs(bank)
        c = next((x for x in clips if x["id"] == clip_id), None)
        if c is None or bank is None:
            raise ValueError(f"{clip_id} nie jest ujęciem A2V zespołu z Banku klipów.")
        from src.clipbank import a2v_images as AI
        row = next((r for r in AI.compatible(bank, band_id, venue=self._a2v_venue(c), aspect=aspect,
                                             gender=c.get("vocalist_gender"), vocalist_id=c.get("vocalist_id"))
                    if r["sha256"] == sha256), None)
        if row is None:
            raise ValueError("Ten obraz nie pasuje do ujęcia (inny zespół, wokalista, miejsce lub orientacja).")
        if (self.image_store().slot(f"clip:{clip_id}:start") or {}).get("locked"):
            raise ValueError(f"Klatka {clip_id} jest zablokowana.")
        im = self._a2v_import(self.image_store(), clip_id, row, band_id, manual=True)
        from src import logging_hub as LH
        LH.log("orchestrator.a2v", "INFO", f"{clip_id}: ręcznie wybrany obraz startowy A2V z banku {sha256[:10]}"
               + (" (kadr wokół twarzy)" if row.get("crop") else ""))
        return im

    def save_a2v_start_images(self, bank=None) -> list[str]:
        """After the user accepted the storyboard: keep the singer keyframes in the definition of the band."""
        clips, band_id, aspect = self._a2v_plan()
        if not (clips and band_id and self.band_settings().get("clip_bank_propose_save")):
            return []
        from src.clipbank import a2v_images as AI
        from src.clipbank.store import default_bank
        bank = bank or default_bank()
        store, saved = self.image_store(), []
        if not bank.get_band(band_id):
            return []
        for c in clips:
            slot = store.slot(f"clip:{c['id']}:start") or {}
            im = (store.data.get("images") or {}).get(slot.get("chosen")) or {}
            gender = c.get("vocalist_gender")
            if not slot.get("accepted") or im.get("a2v_bank") or gender not in AI.GENDERS or not im.get("path"):
                continue
            try:
                AI.add(bank, band_id, store.abs(im["path"]), gender=gender, origin="project", vocalist_id=c.get("vocalist_id"),
                       venue="concert" if c.get("performance_venue") == "concert" else "studio",
                       framing="medium_closeup")
                saved.append(c["id"])
            except (ValueError, OSError) as e:
                from src import logging_hub as LH
                LH.log("orchestrator.a2v", "WARNING", f"Nie zapisano obrazu startowego A2V {c['id']}: {e}")
        return saved

    # ------------------------------------------------------------------ STAGE 3: P5 clips
    def run_shots(self, clips=None, retry_failed=False, force=False):
        st = self.state
        if not st.gate("storyboard").get("accepted"):
            raise PermissionError("Nie rozpoczynam generowania wideo przed akceptacją storyboardu (etap 2).")
        from src.postprocess import profiles as PF
        prof = PF.load().get(st.data["inputs"].get("quality_profile") or "standard", PF.DEFAULTS["standard"])
        st.clear_error("shots")
        args = ["-m", "src.videogen.runner", "--project", str(self.pdir), "--profile", prof.get("video_profile", "standard"),
                "--generator", prof.get("video_generator", "ltx25_int8")]
        gen_res = self.gen_resolution()
        if gen_res != PF.gen_tier(prof):  # 1.0.1: generation resolution chosen apart from the profile
            args += ["--custom-json", json.dumps({"resolution_tier": gen_res})]
        if clips:
            args += ["--clips", ",".join(clips)]
        if retry_failed:
            args.append("--retry-failed")
        if force:
            args.append("--force")
        t0 = time.perf_counter()
        info = {"done": 0, "total": None, "t0": time.perf_counter()}
        a2v_errors = []

        def prog(ev):
            k = ev.get("event")
            if k == "clip_error" and ev.get("a2v"):
                a2v_errors.append(str(ev.get("error")))
            if ev.get("total_jobs") or ev.get("total"):
                info["total"] = ev.get("total_jobs") or ev.get("total")
            if k in ("clip_done", "video", "done_clip"):
                info["done"] += 1
            self.emit("shots", label_pl=_p5_label(ev), percent=ev.get("percent") or (100.0 * info["done"] / info["total"] if info["total"] else None),
                      eta_s=ev.get("eta_s") or ev.get("eta_seconds"), event=ev)
        try:
            self._worker("shots", args, "video_queue.control.json", "Generowanie ujęć wideo", prog)
            st.add_timing("P5", time.perf_counter() - t0)
            self.emit("shots", "done", label_pl="Ujęcia gotowe do akceptacji")
        except Cancelled:
            st.add_timing("P5", time.perf_counter() - t0)
            self.emit("shots", "cancelled", label_pl="Anulowano — gotowe klipy zostały zachowane")
        except Exception as e:  # noqa: BLE001
            from src import logging_hub as LH
            from src.error_classifier import classify_error
            LH.log_exception("orchestrator.shots", f"Błąd etapu shots: {e}", e)
            if a2v_errors:  # 1.0.15: the concrete A2V reason reaches the user, never a generic worker failure
                msg = a2v_errors[0]
                st.set_error("shots", msg, "Usuń przyczynę i użyj „Ponów Lip-Sync”.")
                self.emit("shots", "error", label_pl=msg, hint_pl="Usuń przyczynę i użyj „Ponów Lip-Sync”.", category="a2v")
                raise RuntimeError(msg) from e
            info = classify_error(e)
            st.set_error("shots", info["summary_pl"], info["hint_pl"])
            self.emit("shots", "error", label_pl=info["summary_pl"], hint_pl=info["hint_pl"], category=info["category"])
            raise

    def _vocalist_reference(self, vocalist_id: str | None) -> dict | None:
        """1.0.14: the CURRENT accepted vocalist reference from the image asset registry (never an assumed v001).

        Preference: accepted ``master`` slot, then ``three_quarter``, then any accepted slot of the character,
        then ClipBank band references. Returns ``{"path", "version_id", "slot"}`` or ``None``."""
        if not vocalist_id:
            return None
        ia = self.state.images() or {}
        slots = ia.get("slots") or {}
        imgs = ia.get("images") or {}
        order = {"master": 0, "three_quarter": 1, "full_body": 3}
        cands = []
        for k, s in slots.items():
            if s.get("target") != vocalist_id or not s.get("chosen"):
                continue
            im = imgs.get(s["chosen"]) or {}
            p = self.pdir / im["path"] if im.get("path") else None
            if not p or not p.is_file():
                continue
            accepted = bool(s.get("accepted")) or s.get("status") == "accepted"
            view = k.rsplit(":", 1)[-1]
            cands.append((0 if accepted else 1, order.get(view, 2), k, s["chosen"], p))
        if cands:
            cands.sort(key=lambda t: (t[0], t[1]))
            _, _, slot, vid, p = cands[0]
            return {"path": p, "version_id": vid, "slot": slot}
        d = self.state.director_dir()
        vb = (_read_json(d / "visual_bible.json") or {}).get("bible") if d else None
        for ch in (vb or {}).get("characters") or []:
            if ch.get("id") == vocalist_id:
                for view, p in (ch.get("bank_refs") or {}).items():
                    if p and Path(p).is_file():
                        return {"path": Path(p), "version_id": f"clipbank:{view}", "slot": "clipbank"}
        return None

    def _vocalist_reference_path(self, vocalist_id: str | None) -> Path | None:
        ref = self._vocalist_reference(vocalist_id)
        return ref["path"] if ref else None

    def pending_a2v(self, clips=None, force: bool = False, range_seconds=None) -> list[str]:
        """Singing shots without an A2V take at their song position (``force``: every wanted singing shot)."""
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        if not ep:
            return []
        wanted = set(clips) if clips else None
        if range_seconds is not None:
            rs, re_ = float(range_seconds[0]), float(range_seconds[1])
            in_r = {s.get("clip_id") for s in ep.get("shots") or []
                    if float(s.get("end") or 0.0) > rs and float(s.get("start") or 0.0) < re_}
            wanted = in_r if wanted is None else wanted & in_r
        vs = self.video_store()
        from src.videogen import currency as CUR
        ia, va = self.state.images(), vs.data
        out = []
        for c in ep.get("clips") or []:
            cid = c.get("id") or c.get("clip_id")
            if not cid or not c.get("lipsync_required") or (wanted is not None and cid not in wanted):
                continue
            slot = vs.clip(cid) or {}
            if slot.get("locked") or (slot.get("lipsync_waived") and not (force and clips)):
                continue
            ab = c.get("audio_binding") or {}
            start = float(ab.get("start_s") if ab.get("start_s") is not None else c.get("anchor_s") or 0.0)
            v = vs.chosen_video(cid)
            # 1.0.20: a take bound to the right song position but made from another start image is NOT done
            fresh = CUR.clip_currency(ia, va, cid)["current"] is not False
            if not force and A2V.is_a2v_take(v) and A2V.bound_to(v, start) and fresh:
                continue
            out.append(cid)
        return out

    def run_a2v(self, clips=None, offset_ms: float | None = None, force: bool = False, range_seconds=None) -> dict:
        """1.0.15: (re)generate ONLY the given singing shots with LTX-2.5 A2V from their existing start images."""
        targets = self.pending_a2v(clips, force=force, range_seconds=range_seconds)
        if not targets:
            return {"processed": 0, "skipped": 0, "results": []}
        vs = self.video_store()
        before = {c: (vs.clip(c) or {}).get("chosen") for c in targets}
        if offset_ms is not None:
            for c in targets:
                vs.set_a2v_offset(c, offset_ms)
        self.run_shots(clips=targets, force=True)
        vs = self.video_store()
        done = [c for c in targets if (vs.clip(c) or {}).get("chosen") != before[c] and A2V.is_a2v_take(vs.chosen_video(c))]
        return {"processed": len(done), "clips": targets, "results": [{"clip_id": c} for c in done]}

    def run_lipsync(self, clips=None, offset_ms: float | None = None, force: bool = False, range_seconds=None) -> dict:
        """Lip-Sync of the planned singing shots. Default: LTX-2.5 A2V (``run_a2v``). MuseTalk 1.5 runs only when
        the user selected it as the experimental engine and asked for it — never automatically."""
        if self.band_settings().get("lipsync_engine") != "musetalk_exp":
            return self.run_a2v(clips=clips, offset_ms=offset_ms, force=force, range_seconds=range_seconds)
        from src import logging_hub as LH
        from src.lipsync.runner import LipSyncCancelled, prepare_clip_job, run_lipsync_queue

        st = self.state
        d = st.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        if not ep:
            return {"processed": 0, "skipped": 0, "results": []}
        bs = self.band_settings()

        wanted = set(clips) if clips else None
        if range_seconds is not None:
            rs, re_ = float(range_seconds[0]), float(range_seconds[1])
            in_range = {
                sh.get("clip_id")
                for sh in (ep.get("shots") or [])
                if float(sh.get("end") or 0.0) > rs and float(sh.get("start") or 0.0) < re_
            }
            wanted = (wanted & in_range) if wanted is not None else in_range

        vs = self.video_store()
        jobs = []
        base_versions: dict[str, str | None] = {}
        for c in ep.get("clips") or []:
            cid = c.get("id") or c.get("clip_id")
            if not cid:
                continue
            if wanted is not None and cid not in wanted:
                continue
            is_explicit = clips is not None and cid in (clips or [])
            if not c.get("lipsync_required") and not is_explicit:
                continue
            cslot = vs.clip(cid)
            if not cslot or not cslot.get("chosen"):
                if c.get("lipsync_required"):
                    LH.log("orchestrator.lipsync", "WARNING", f"Pominięto {cid}: brak wygenerowanego klipu bazowego.")
                continue
            if cslot.get("lipsync_waived") and not force and not is_explicit:
                continue
            cur_v = vs.data["videos"].get(cslot["chosen"]) or {}
            ls_cur = cur_v.get("lipsync") or {}
            ab = c.get("audio_binding") or {}
            start_s = float(ab.get("start_s") if ab.get("start_s") is not None else (c.get("anchor_s") or 0.0))
            eff_off = float(offset_ms) if offset_ms is not None else float(ls_cur.get("offset_ms") or 0.0)

            if ls_cur.get("active") and not force and offset_ms is None:
                if abs(float(ls_cur.get("audio_start_s") or 0.0) - start_s) <= 0.12:
                    continue

            # Resolve true base (unsynced) version so re-running never stacks MuseTalk on top of MuseTalk
            if ls_cur.get("active") and ls_cur.get("base_version_id") in (vs.data.get("videos") or {}):
                base_vid = ls_cur["base_version_id"]
                base_rec = vs.data["videos"][base_vid]
            else:
                base_vid = cur_v.get("version_id")
                base_rec = cur_v
            base_mp4 = vs.abs(base_rec["path"])
            if not base_mp4.is_file():
                vs.set_lipsync_error(cid, f"Brak bazowego pliku MP4: {base_mp4}")
                raise FileNotFoundError(f"Brak bazowego pliku MP4 dla {cid}: {base_mp4}")

            dur_s = float(base_rec.get("duration_seconds") or ab.get("clip_duration_s") or c.get("duration_seconds") or 5.0)
            use_iso = bool(c.get("lipsync_use_isolated_vocals", bs.get("lipsync_use_isolated_vocals", True)))
            ref = self._vocalist_reference(c.get("vocalist_id"))
            if not ref:
                msg = (f"Brak zaakceptowanej referencji wokalisty ({c.get('vocalist_id') or '?'}) dla {cid} — "
                       "nie można zidentyfikować właściwej twarzy; Lip-Sync wstrzymany dla tego klipu.")
                vs.set_lipsync_error(cid, msg)
                LH.log("orchestrator.lipsync", "ERROR", msg)
                continue
            ref_img = ref["path"]
            stamp = f"v{len(cslot.get('versions') or []) + 1:03d}_off{int(round(eff_off)):+d}ms"
            out_dir = self.pdir / "assets" / "lipsync" / cid / stamp
            job = prepare_clip_job(
                self.pdir,
                clip_id=cid,
                base_mp4=base_mp4,
                original_audio=self.audio,
                audio_start_s=start_s,
                audio_duration_s=dur_s,
                out_dir=out_dir,
                offset_ms=eff_off,
                use_isolated_vocals=use_iso,
                target_face_ref=ref_img,
                source_frame_range=c.get("required_frame_range"),
                target_face_ref_version=ref["version_id"],
            )
            jobs.append(job)
            base_versions[cid] = base_vid
            LH.log(
                "orchestrator.lipsync",
                "INFO",
                f"Zadanie P5.5 [{cid}]: baza={base_mp4.name}, zakres_audio={start_s:.2f}–{start_s + dur_s:.2f}s "
                f"(offset={eff_off:+.0f}ms, izolowany_wokal={job['use_isolated_vocals']}, "
                f"referencja={ref['version_id']})",
            )

        if not jobs:
            return {"processed": 0, "skipped": 0, "results": []}

        t_ls = time.perf_counter()
        total_jobs = len(jobs)
        done_cnt = {"n": 0}
        st.set_running("shots", label_pl=f"Synchronizacja ust MuseTalk 1.5 (0/{total_jobs})")

        def _ls_prog(ev):
            cid_p = ev.get("clip_id") or ""
            fr, frs = ev.get("frame") or 0, max(1, ev.get("frames") or 1)
            pct = round(100.0 * (done_cnt["n"] + fr / frs) / total_jobs, 1)
            self.emit(
                "shots",
                label_pl=f"Lip-Sync MuseTalk ({done_cnt['n'] + 1}/{total_jobs}) {cid_p}: {fr}/{frs} kl. ({ev.get('fps')} kl./s)",
                percent=pct,
                event=ev,
            )

        try:
            qres = run_lipsync_queue(jobs, use_fp16=True, on_progress=_ls_prog, cancel_check=self.cancelled)
        except LipSyncCancelled as exc:
            raise Cancelled(str(exc)) from exc
        except Exception as exc:
            for j in jobs:
                vs.set_lipsync_error(j["clip_id"], str(exc))
            raise

        for err in qres.get("errors") or []:
            vs.set_lipsync_error(err["clip_id"], err.get("error") or "błąd Lip-Sync")
        registered = []
        for meta in qres.get("results") or []:
            done_cnt["n"] += 1
            cid = meta["clip_id"]
            qc = meta.get("qc") or {}
            # 1.0.14: only a VERIFIED mouth animation replaces the base take automatically. A result whose lips stay
            # closed/static during the vocal (or that barely changed the mouth) is kept as an alternative for review.
            auto_ok = bool(qc.get("auto_accept"))
            rec = vs.register_lipsync_version(
                cid,
                meta["lipsync_mp4"],
                base_versions.get(cid),
                meta,
                choose=auto_ok,
                accept=False,
            )
            registered.append(rec)
            LH.log(
                "orchestrator.lipsync",
                "INFO" if auto_ok else "WARNING",
                f"Zarejestrowano Lip-Sync [{cid} -> {rec['version_id']}]: {self.pdir / rec['path']} "
                f"(inf={meta.get('inference_seconds')}s, zakres={meta.get('audio_start_s')}–{meta.get('audio_end_s')}s, "
                f"status={qc.get('lipsync_status_pl') or '—'}"
                + ("" if auto_ok else "; NIE wybrano automatycznie — wymaga oceny użytkownika") + ")",
            )
        st.add_timing("P5.5_lipsync", time.perf_counter() - t_ls)
        self.emit("shots", "lipsync_done", label_pl=f"Zakończono Lip-Sync ({len(registered)}/{total_jobs} klipów)")
        return {"processed": len(registered), "results": qres.get("results") or [], "queue": qres}

    def check_current_sources(self, preview: bool = False, range_seconds=None, plan=None) -> list[dict]:
        """1.0.20: every film of the montage must be made from the CURRENT accepted start image (SHA-256).
        Final export: refused while any used film is stale. Preview: allowed, with a warning in the log."""
        from src import logging_hub as LH
        from src.videogen import currency as CUR
        d = self.state.director_dir()
        ep = plan or (_read_json(d / "editing_plan.json") if d else None)
        used = {s.get("clip_id") for s in (ep or {}).get("shots") or []
                if range_seconds is None or (float(s.get("end") or 0) > float(range_seconds[0])
                                             and float(s.get("start") or 0) < float(range_seconds[1]))}
        stale = CUR.stale_clips(self.state.images(), self.state.videos(), used)
        if not stale:
            return []
        msg = ("Filmy nieaktualne względem zaakceptowanego obrazu startowego: " + CUR.describe(stale) +
               ". Wygeneruj je ponownie („Generuj brakujące” / „Ponów Lip-Sync”) albo przywróć poprzedni obraz.")
        if preview:
            LH.log("export", "WARNING", "Podgląd z nieaktualnymi ujęciami — " + msg)
            return stale
        LH.log("export", "ERROR", "Eksport zablokowany — " + msg)
        raise RuntimeError("Eksport zablokowany — " + msg)

    def check_pending_lipsync(self, range_seconds=None) -> list[str]:
        """Return clip IDs whose Lip-Sync is required (and not waived) in the project or target excerpt,
        but whose chosen video is NOT a valid Lip-Sync output."""
        bs = self.band_settings()
        if not bs.get("lipsync_enabled"):
            return []
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else None
        if not ep:
            return []
        active_cids = None
        if range_seconds is not None:
            rs, re_ = float(range_seconds[0]), float(range_seconds[1])
            active_cids = {
                sh.get("clip_id")
                for sh in (ep.get("shots") or [])
                if float(sh.get("end") or 0.0) > rs and float(sh.get("start") or 0.0) < re_
            }
        items = {i["clip_id"]: i for i in self.state.shot_items()}
        missing = []
        for c in ep.get("clips") or []:
            cid = c.get("id") or c.get("clip_id")
            if not cid or not c.get("lipsync_required"):
                continue
            if active_cids is not None and cid not in active_cids:
                continue
            it = items.get(cid) or {}
            if it.get("lipsync_status") != "done":
                missing.append(cid)
        return missing

    def replace_lipsync_with_cutaway(self, clip_id: str) -> dict:
        """1.0.13: Explicit user-consented replacement of a Lip-Sync vocal shot with an instrumental cutaway."""
        from src import logging_hub as LH
        from src.clipbank import integrate as CB

        d = self.get_director()
        montage = d.out("montage") or {}
        clip = next((c for c in montage.get("clips") or [] if c.get("id") == clip_id), None)
        if clip:
            clip["lipsync_required"] = False
            clip["vocal_mode"] = "no_vocals"
            clip["vocalist_mouth_visible"] = False
            clip["audio_binding"] = None
            if clip.get("framing") in ("vocalist_mic", "vocalist_profile"):
                clip["framing"] = "full_band"
            uses = [s for s in montage.get("shots") or [] if s.get("clip_id") == clip_id]
            for s in uses:
                s.pop("lipsync_required", None)
                s["audio_locked"] = False
            catalog = CB.inventory(d.ctx or d.load_context(), d.settings.get("budget"))
            if catalog:
                rows = CB.alternatives(clip, catalog, uses, d.ctx or {})
                if rows:
                    pick = rows[0]
                    clip.update(material="clip_bank", bank_clip_id=pick["clip_id"], bank_band_id=pick["band_id"],
                                bank_file_path=pick["file_path"], bank_original_path=pick["original_path"],
                                bank_origin=pick["origin"], consumes_ai_budget=False)
            d._write("montage", montage)
            d.save()
            folder, _ = d.export(note=f"Zastąpienie Lip-Sync {clip_id} przebitką instrumentalną")
            self._install_bank_plan(folder)
        self.video_store().waive_lipsync(clip_id, True)
        LH.log("orchestrator.lipsync", "WARNING", f"Użytkownik zastąpił Lip-Sync {clip_id} przebitką instrumentalną.")
        return {"clip_id": clip_id, "replaced": True}

    def recalculate_lipsync(self, range_seconds=None, run_generation: bool = True) -> dict:
        """1.0.13 §7: 'Przelicz ujęcia Lip-Sync' for an existing project without restarting from scratch.

        1.0.15: the singing shots are generated with LTX-2.5 A2V; faulty MuseTalk takes of THIS project are first
        marked by ``src.lipsync.migrate`` (nothing is deleted).

        Preserves P1/P2, story, accepted narrative images/videos, and valid instrumental ClipBank assignments.
        Recomputes only performance allocation for vocal shots, generates missing base keyframes & LTX clips,
        runs MuseTalk, and invalidates P6 edit cache so montage picks up the new lipsync.mp4 clips.
        """
        from src import logging_hub as LH

        rd = self.lipsync_recalc_readiness()
        if not rd["ready"]:
            raise RuntimeError("„Przelicz ujęcia Lip-Sync” wymaga ukończenia: " + ", ".join(rd["missing_pl"])
                               + f" (projekt: {self.pdir.name}).")
        LH.log("orchestrator.lipsync", "INFO", f"Start 'Przelicz ujęcia Lip-Sync' (fragment={range_seconds})")
        bs = self.band_settings()
        if not bs.get("lipsync_enabled"):
            self.set_band(lipsync_enabled=True)
            bs = self.band_settings()
        if bs.get("band_share", 0) <= 0:
            self.set_band(band_share=0.5)

        d = self.get_director()
        if d.accepted:
            d.accept_scenario(value=False)
        self.state.unaccept("scenario")
        d.update_settings({"budget": {**d.settings.get("budget", {}), **self.band_budget()}})
        # Re-run ONLY from montage (preserves P1, P2, interpretation, concepts, bible, story!)
        d.run(from_stage="montage")
        self._repair_prompts(d)
        self._repair_band_definitions(d)
        folder, _ = d.export(note="1.0.13 Przelicz ujęcia Lip-Sync")
        self._install_bank_plan(folder)
        try:
            d.stop_llm()
        except Exception:
            pass

        ep = _read_json(folder / "editing_plan.json") or {}
        ls_cids = [c["id"] for c in ep.get("clips") or [] if c.get("lipsync_required")]
        if range_seconds is not None:
            rs, re_ = float(range_seconds[0]), float(range_seconds[1])
            in_r = {
                sh.get("clip_id")
                for sh in (ep.get("shots") or [])
                if float(sh.get("end") or 0.0) > rs and float(sh.get("start") or 0.0) < re_
            }
            ls_cids = [cid for cid in ls_cids if cid in in_r]

        cov = self.bank_coverage()
        if not cov.get("ok", True):
            blocked_ls = set(cov.get("blocked_clip_ids") or []) & set(ls_cids)
            if blocked_ls:
                raise RuntimeError(self.coverage_text(cov))

        if bs.get("lipsync_engine") != "musetalk_exp":
            from src.lipsync.migrate import migrate_project
            rows = migrate_project(self.pdir, apply=True)
            if rows:
                LH.log("orchestrator.lipsync", "INFO", "Wyniki MuseTalk do ponownej oceny: "
                       + ", ".join(f"{r['version_id']} ({r['action']})" for r in rows))

        self.state.accept("scenario", "auto")
        if run_generation and ls_cids:
            self.apply_a2v_start_images()
            # Generate ONLY missing keyframes (references + start frames of missing Lip-Sync base clips)
            need_slots = []
            for it in self.state.storyboard_items():
                if it["clip_id"] in ls_cids and it["status"] in ("missing", "stale", "rejected"):
                    need_slots.append(it["slot"])
            for r in self.state.reference_items():
                if r["status"] == "missing":
                    need_slots.append(r["slot"])
            if need_slots:
                self.run_storyboard(slots=need_slots, mode="auto")
            self.state.accept("storyboard", "auto")

            if bs.get("lipsync_engine") == "musetalk_exp":
                shot_map = {i["clip_id"]: i for i in self.state.shot_items()}
                need_vids = [cid for cid in ls_cids if (shot_map.get(cid) or {}).get("status") == "missing"]
                if need_vids:
                    self.run_shots(clips=need_vids)
            # A2V: only shots without a valid A2V take are generated; earlier versions stay in alternatives/
            ls_res = self.run_lipsync(clips=ls_cids)
        else:
            ls_res = {"processed": 0, "results": []}

        # Force P6 editing plan refresh on next export/preview
        self.state.update(lambda data: data.pop("x_edit", None))
        return {"lipsync_clips": ls_cids, "lipsync_result": ls_res, "director_version": folder.name}

    def video_store(self):
        from src.videogen.assets import VideoAssetStore as VideoStore
        return VideoStore(self.pdir)

    def accept_shots(self, kind="manual"):
        items = self.state.shot_items()
        wrong = [i["clip_id"] for i in items if i.get("format_mismatch")]
        if wrong:
            raise ValueError(f"Klipy w innym formacie niż projekt ({FMT.ASPECTS.get(self.aspect(), self.aspect())}): "
                             + ", ".join(wrong) + " — użyj „Generuj brakujące”.")
        bad = [i["clip_id"] for i in items if i["status"] in ("missing", "rejected")]
        if bad:
            raise ValueError("Brakujące lub odrzucone klipy: " + ", ".join(bad))
        pending_ls = self.check_pending_lipsync()
        if pending_ls:
            raise ValueError(
                "Wymagana synchronizacja Lip-Sync nie została wykonana dla: " + ", ".join(pending_ls)
                + ". Użyj „Ponów Lip-Sync”, popraw obraz startowy albo świadomie zastąp ujęcie przebitką instrumentalną."
            )
        if kind == "manual":
            vs = self.video_store()
            for i in items:
                if i["status"] != "accepted":
                    vs.set_accepted(i["clip_id"], True)
        self.state.accept("shots", kind)

    # ------------------------------------------------------------------ STAGE 4: P6 + P7
    def run_edit(self, edit_settings: dict, output_path=None, preview=False, range_seconds=None):
        """P6 plan (only re-planned when intensity / mode changed) + P7 postprocess/export."""
        from src.editing import auto as AUTO
        from src.editing import store as STORE
        from src.postprocess import engine as ENG
        st = self.state
        st.clear_error("edit")
        shots_gate = st.gate("shots")
        draft = not (shots_gate.get("accepted") and shots_gate.get("kind") == "manual")
        st.set_running("edit", label_pl="Montaż i eksport")
        t0 = time.perf_counter()
        try:
            self._install_bank_plan()
            self.check_current_sources(preview=preview, range_seconds=range_seconds)  # P3 plan: fail before re-planning
            pending_ls = self.check_pending_lipsync(range_seconds=range_seconds)
            if pending_ls and not preview:
                raise RuntimeError(
                    "Eksport zablokowany — brak wykonanej synchronizacji Lip-Sync (LTX A2V) dla klipów: "
                    + ", ".join(pending_ls)
                    + ". Ponów synchronizację, zmień bazowy klip lub świadomie zastąp ujęcie przebitką instrumentalną."
                )
            prev = (st.data.get("x_edit") or {}).get("plan_key")
            # 1.0.14: planner revision is part of the key — P6 plans cached by 1.0.13 may have dropped vocal shots
            plan_key = json.dumps({**{k: edit_settings.get(k) for k in ("mode", "intensity", "transitions")},
                                   "planner_rev": "1.0.20-a2v-anchors"}, sort_keys=True)
            cur = STORE.EditingStore(self.pdir).load()
            fp_shots = st.fingerprint("shots")
            settings = edit_settings["production"]
            W, H = FMT.orient_to_project(settings["width"], settings["height"], self.pdir)
            settings = {**settings, "width": W, "height": H}
            if cur is not None and [cur.get("video", {}).get("width"), cur.get("video", {}).get("height")] != [W, H] and \
                    FMT.aspect_of(cur.get("video", {}).get("width"), cur.get("video", {}).get("height")) != FMT.aspect_of(W, H):
                prev = None  # plan made for the other format: re-plan (cheap, no generation)
            cov_missing = (((cur or {}).get("vocal_compliance") or {}).get("lipsync_coverage") or {}).get("missing_clips")
            if cur is not None and (cov_missing or "lipsync_coverage" not in ((cur.get("vocal_compliance") or {}))):
                prev = None  # cached P6 plan without (or missing) planned vocal shots: re-plan, never reuse silently
            if cur is None or prev != plan_key or (st.data.get("x_edit") or {}).get("shots_fp") != fp_shots:
                self.emit("edit", label_pl="Przeliczanie montażu (bez generowania obrazów i wideo)…", percent=2)
                prep = AUTO.prepare_plan(self.pdir, mode=edit_settings.get("mode", "script"), width=W, height=H,
                                         intensity=float(edit_settings.get("intensity", 0.5)),
                                         enable_transitions=bool(edit_settings.get("transitions")),
                                         subtitles_enabled=bool(edit_settings.get("subtitles", True)),
                                         show_lyrics=bool(edit_settings.get("show_lyrics")), allow_draft=True)
                if prep.get("status") == "blocked":
                    raise RuntimeError(prep["message_pl"])
                plan = prep["plan"]
            else:
                plan = cur
                plan["subtitles"]["enabled"] = bool(edit_settings.get("subtitles", True))
                plan["subtitles"]["show_lyrics"] = bool(edit_settings.get("show_lyrics"))
                STORE.EditingStore(self.pdir).save(plan)
            st.update(lambda d: d.update(x_edit={"plan_key": plan_key, "shots_fp": fp_shots, "settings": edit_settings}))
            self.check_current_sources(preview=preview, range_seconds=range_seconds, plan=plan)  # the real montage
            st.add_timing("P6", time.perf_counter() - t0)
            t1 = time.perf_counter()
            ext = settings.get("container", "mp4")
            vert = settings["height"] > settings["width"]
            out = Path(output_path) if output_path else (self.pdir / "exports" /
                                                         f"{self.pdir.name}_{min(settings['width'], settings['height'])}p"
                                                         f"{settings['fps'].split('/')[0]}{'_9x16' if vert else ''}"
                                                         f"{'_ROBOCZY' if draft else ''}{'_PODGLAD' if preview else ''}.{ext}")
            # 1.0.13: Log every active Lip-Sync video file actually routed into the final export
            from src import logging_hub as LH
            cov = (plan.get("vocal_compliance") or {}).get("lipsync_coverage") or {}
            if cov:
                LH.log("export.lipsync", "WARNING" if cov.get("missing_clips") else "INFO",
                       f"Plan montażu: ujęcia śpiewające zaplanowane {cov.get('planned_seconds')}s "
                       f"({cov.get('planned_clips')} klipów), na osi czasu {cov.get('used_seconds')}s "
                       f"({cov.get('used_clips')} klipów)"
                       + (f"; BRAK: {', '.join(cov['missing_clips'])}" if cov.get("missing_clips") else ""))
            va_now = self.state.videos() or {}
            used_cids = {
                sh.get("clip_id")
                for sh in (plan.get("shots") or [])
                if range_seconds is None or (float(sh.get("end") or 0) > float(range_seconds[0]) and float(sh.get("start") or 0) < float(range_seconds[1]))
            }
            for cid_u in sorted(x for x in used_cids if x):
                c_u = (va_now.get("clips") or {}).get(cid_u) or {}
                v_u = (va_now.get("videos") or {}).get(c_u.get("chosen")) or {}
                ls_u = v_u.get("lipsync") or {}
                if ls_u.get("active"):
                    LH.log(
                        "export.lipsync",
                        "INFO",
                        f"Eksport wykorzystuje zsynchronizowany klip [{cid_u} -> {v_u.get('version_id')}]: "
                        f"plik={self.pdir / v_u['path']} (zakres_audio={ls_u.get('audio_start_s')}–{ls_u.get('audio_end_s')}s)",
                    )
            res = ENG.produce(self.pdir, plan, settings, out, range_seconds=range_seconds,
                              on_progress=lambda ev: self.emit("edit", label_pl=_p7_label(ev), percent=ev.get("percent"),
                                                               eta_s=ev.get("eta_s"), event=ev),
                              cancel_check=self.cancelled, allow_stale_sources=preview)
            rend_info = res.get("render") or {}
            if rend_info.get("cancelled"):
                raise Cancelled("Anulowano")
            st.add_timing("P7", time.perf_counter() - t1)
            actual_out = rend_info.get("output_path") or str(out)
            rec = {"path": str(actual_out), "at": time.strftime("%Y-%m-%d %H:%M:%S"), "draft": draft, "preview": preview,
                   "acceptance": shots_gate.get("kind") if shots_gate.get("accepted") else None,
                   "saved_as_new_file": bool(rend_info.get("saved_as_new_file")),
                   "locked_original_path": rend_info.get("locked_original_path"),
                   "width": settings["width"], "height": settings["height"], "fps": settings["fps"],
                   "aspect": FMT.aspect_of(settings["width"], settings["height"]), "gen_resolution": self.gen_resolution(),
                   "codec": res["render"]["encoder"]["actual_encoder"], "size_bytes": res["render"]["output_size_bytes"],
                   "duration_s": res["render"]["expected_duration_s"], "sync_pass": res["render"]["sync_verification"].get("pass"),
                   "seconds": res["total_seconds"], "lipsync_render_check": res.get("lipsync_render_check"),
                   "a2v_sync": _a2v_summary(res["render"].get("a2v_sync")),
                   "postprocess": {k: (res.get("postprocess") or {}).get(k)
                                                                    for k in ("segments", "cache_hits", "processed", "skipped")}}
            if not preview:
                st.data["exports"].append(rec)
                st.save()
            self.emit("edit", "done", label_pl="Eksport zakończony", export=rec)
            return rec
        except Cancelled:
            self.emit("edit", "cancelled", label_pl="Anulowano — przetworzone ujęcia zostały zachowane w cache")
        except Exception as e:  # noqa: BLE001
            from src import logging_hub as LH
            from src.error_classifier import classify_error
            LH.log_exception("orchestrator.edit", f"Błąd etapu edit/eksport: {e}", e)
            info = classify_error(e)
            st.set_error("edit", info["summary_pl"], info["hint_pl"])
            self.emit("edit", "error", label_pl=info["summary_pl"], hint_pl=info["hint_pl"],
                      category=info["category"], offer_no_ai_export=info["offer_no_ai_export"])
            raise
        finally:
            st.set_running(None)

    # ------------------------------------------------------------------ per-item edits (simple UI, same stores as P4/P5 tabs)
    def scenario_summary(self) -> dict:
        """Stage 1 view, read from the exported director version (no LLM needed)."""
        d = self.state.director_dir()
        if d is None:
            return {}

        def body(name, key=None):
            j = _read_json(d / name) or {}
            return j.get(key) if key else j
        concepts = body("concepts.json")
        sp = body("screenplay.json")
        ep = body("editing_plan.json")
        sb = body("storyboard.json")
        bible = body("visual_bible.json", "bible") or {}
        has_lyrics = bool((self.lyrics_text()[0] or "").strip())
        if not has_lyrics:
            al = _read_json(self.pdir / "lyrics" / "lyrics_alignment.json") or {}
            has_lyrics = bool(al.get("lines") or al.get("segments"))
        lit = ep.get("literalism") or sb.get("literalism") or {}
        return {"version": d.name, "interpretation": body("interpretation.json", "interpretation") or {},
                "concepts": concepts.get("concepts") or [], "chosen_concept": concepts.get("chosen_concept"),
                "concept_mode": concepts.get("concept_mode") or ((concepts.get("config") or {}).get("concept_mode")),
                "selection": self.concept_selection(),
                "has_lyrics": has_lyrics, "literalism": lit,
                "logline_pl": sp.get("logline_pl"), "synopsis_pl": sp.get("synopsis_pl"), "scenes": sp.get("scenes") or [],
                "characters": bible.get("characters") or [], "locations": bible.get("locations") or [],
                "statistics": ep.get("statistics") or {}, "plan_estimate": ep.get("estimate") or {},
                "estimate": self.estimate()}

    def storyboard_timeline(self):
        """[(start_s, end_s, clip_id, shot_id)] of the director's editing plan (montage order)."""
        d = self.state.director_dir()
        ep = _read_json(d / "editing_plan.json") if d else {}
        return [(float(s["start"]), float(s["end"]), s.get("clip_id"), s.get("id")) for s in (ep or {}).get("shots") or []]

    def set_image_prompt(self, slot, text):
        s = self.image_store()
        with s.transaction():
            s.ensure_slot(slot, prompt_override=(text or "").strip() or None)

    def replace_image(self, slot, path):
        s = self.image_store()
        s.import_image(slot, path, choose=True, note="własny obraz (tryb prosty)")

    def choose_image(self, slot, iid):
        self.image_store().choose(slot, iid)

    def set_clip_prompt(self, cid, text):
        self._require_editable_video(cid)
        from src.videogen import plan as VP
        vs = self.video_store()
        with vs.transaction():
            c = vs.ensure_clip(cid)
            c["custom_prompt"] = (text or "").strip()
        vs.mark_if_source_changed(cid, prompt_sha=VP.prompt_sha((text or "").strip()))

    def clip_prompt(self, cid):
        vs = self.video_store()
        c = vs.clip(cid) or {}
        v = vs.chosen_video(cid) or {}
        return c.get("custom_prompt") or v.get("prompt") or ""

    def accept_clip(self, cid, value=True):
        self._require_editable_video(cid)
        self.video_store().set_accepted(cid, value)

    def reject_clip(self, cid, reason_pl="odrzucony w trybie prostym"):
        self._require_editable_video(cid)
        self.video_store().set_rejected(cid, reason_pl)

    def _require_editable_video(self, cid):
        if cid in self.state.bank_materials():
            raise ValueError(f"{cid}: zmień źródło ujęcia przez dobór klipów z banku w storyboardzie.")

    # ------------------------------------------------------------------ 1.0.3 automatic regeneration of rejected material
    def auto_regen_enabled(self) -> bool:
        return bool(self.state.data["inputs"].get("auto_regen_rejected", True))

    def reject_image(self, slot, reason_pl="odrzucony w trybie prostym"):
        """Mark the chosen image of ``slot`` rejected. The image stays in the slot history (never deleted)."""
        s = self.image_store()
        with s.transaction():
            sl = s.slot(slot)
            if not sl or not sl.get("chosen"):
                raise ValueError(f"{slot}: brak obrazu do odrzucenia")
            if sl.get("locked"):
                raise PermissionError(f"{slot} jest zablokowany — najpierw odblokuj")
            iid = sl["chosen"]
            sl.update(accepted=False, status="rejected", rejected_reason_pl=reason_pl, rejected_image=iid)
            im = s.data["images"][iid]
            im.update(accepted=False, rejected=True, rejected_at=time.strftime("%Y-%m-%d %H:%M:%S"))
            s.data["history"].append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "event": "reject", "slot": slot,
                                      "image": iid, "reason": reason_pl})
            s.save()
        return iid

    def reject_and_regenerate(self, what, key, reason_pl="odrzucony w trybie prostym"):
        """Odrzuć: mark rejected (kept in history) and — when „Automatycznie regeneruj odrzucone” is on — queue
        exactly one regeneration with a new seed and the same prompt / references. Returns the task (or None)."""
        if what == "image":
            rejected = self.reject_image(key, reason_pl)
        else:
            vs = self.video_store()
            rejected = (vs.clip(key) or {}).get("chosen")
            self.reject_clip(key, reason_pl)
        if not self.auto_regen_enabled():
            return None
        return self.request_regen(what, key, rejected)

    def open_regen(self, what=None):
        kinds = [REGEN.TASK_KIND[what]] if what else list(REGEN.TASK_KIND.values())
        return [t for t in self.state.data["queue"] if t["kind"] in kinds and t["status"] in REGEN.OPEN]

    def request_regen(self, what, key, rejected=None):
        """One regeneration task per rejection; never a duplicate while one for the same item is open."""
        if what == "clip" or key.startswith("clip:"):
            self._require_editable_video(key if what == "clip" else key.split(":")[1])
        st = self.state
        for t in self.open_regen(what):
            if t["params"].get("key") == key:
                t.setdefault("duplicates", 0)
                t["duplicates"] += 1
                st.save()
                return {**t, "duplicate": True}
        n = sum(1 for t in st.data["queue"] if t["kind"] == REGEN.TASK_KIND[what] and t["params"].get("key") == key) + 1
        params = {"key": key, "rejected": rejected, "n": n}
        if what == "clip":  # P5 uses a fixed seed: a new one, same prompt / start frame
            vs = self.video_store()
            seed = REGEN.new_seed(vs.data.get("project_id") or self.pdir.name, key, n)
            with vs.transaction():
                c = vs.ensure_clip(key)
                c.setdefault("override", {})
                c["override"]["seed"] = seed
                vs.save()
            params["seed"] = seed
        t = st.enqueue(REGEN.STAGE[what], REGEN.TASK_KIND[what], params, dedupe=False)
        if self.worker_running(REGEN.STAGE[what]):
            root = (self.image_store() if what == "image" else self.video_store()).root
            REGEN.post(root, what, [key])
            st.task_update(t["id"], status="running", handed_to_worker=True)
            self.emit(REGEN.STAGE[what], "regen", label_pl=f"{key}: dodano do trwającej kolejki (nowy seed)")
        return t

    def worker_running(self, stage) -> bool:
        """A P4/P5 worker of ``stage`` is generating right now (this process or another one)."""
        if self.proc is not None and self.proc.poll() is None and (self.state.data.get("running") or {}).get("stage") == stage:
            return True
        return self.state.status(stage) == "generating"

    def settle_regen(self):
        """Close regeneration tasks whose item has a new chosen version; tasks a finished worker did not reach go
        back to 'pending' (run next). Returns the open tasks per kind."""
        st = self.state
        ia = self.image_store().data
        vs = self.video_store().data
        for t in self.open_regen():
            what = "image" if t["kind"] == REGEN.TASK_KIND["image"] else "clip"
            key, rej = t["params"].get("key"), t["params"].get("rejected")
            rec = (ia.get("slots") or {}).get(key) if what == "image" else (vs.get("clips") or {}).get(key)
            if rec is None:
                st.task_update(t["id"], status="superseded", note_pl="element nie istnieje w aktualnym planie")
            elif rec.get("chosen") and rec.get("chosen") != rej and rec.get("status") not in ("rejected", "generating"):
                st.task_update(t["id"], status="done", result=rec.get("chosen"))
            elif rec.get("accepted") or rec.get("locked"):
                st.task_update(t["id"], status="superseded", note_pl="zaakceptowany ręcznie")
            elif t["status"] != "pending" and not self.worker_running(REGEN.STAGE[what]):
                st.task_update(t["id"], status="pending", handed_to_worker=False)
        return {w: [t["params"]["key"] for t in self.open_regen(w)] for w in ("image", "clip")}

    def run_regen(self, what):
        """Run the open regeneration tasks of one kind in ONE worker (images: P4, clips: P5). Items rejected while
        it runs are handed to the same worker. Tasks are closed when a new version is chosen."""
        keys = self.settle_regen()[what]
        if not keys:
            return []
        for t in self.open_regen(what):
            self.state.task_update(t["id"], status="running")
        try:
            if what == "image":
                self.run_storyboard(slots=keys, mode="manual")
            else:
                self.run_shots(clips=keys)
        finally:
            REGEN.take((self.image_store() if what == "image" else self.video_store()).root, what)  # leftovers stay as tasks
            left = self.settle_regen()[what]
            for t in self.open_regen(what):  # tried once and still no new version: no endless retry loop
                if t["params"].get("key") in keys:
                    self.state.task_update(t["id"], status="failed",
                                           note_pl="nie powstała nowa wersja — użyj „Generuj ponownie” lub „Ponów odrzucone”")
        return [k for k in keys if k not in left]

    def choose_clip(self, cid, vid):
        self._require_editable_video(cid)
        self.video_store().choose(cid, vid)

    # ------------------------------------------------------------------ P7 §8 modes A / B / C
    def run_auto(self, mode="auto", edit_settings=None):
        """A = fully automatic (automatic acceptance, never 'manual'); B = semi-automatic (stops at the gates);
        C = manual (runs nothing on its own beyond the requested stage)."""
        st = self.state
        if mode == "manual":
            return "manual"
        t_all = time.perf_counter()
        gates = st.data["gates"]
        if not st.gate("scenario").get("accepted"):
            self.run_scenario()
            self._check()
            if mode == "semi":
                return "scenario"
            self.accept_scenario(kind="auto")
        if not st.gate("storyboard").get("accepted"):
            self.run_storyboard(mode="manual" if mode == "semi" else "auto")
            self._check()
            if mode == "semi":
                return "storyboard"
            items = st.storyboard_items()
            if any(i["status"] in ("missing", "rejected") for i in items):
                raise RuntimeError("Brakujące obrazy — automatyczna akceptacja niemożliwa (nie zatwierdzam brakujących plików).")
            self.accept_storyboard(kind="auto")
        if not st.gate("shots").get("accepted"):
            self.run_shots()
            self._check()
            if mode == "semi":
                return "shots"
            if any(i["status"] in ("missing", "rejected") for i in st.shot_items()):
                raise RuntimeError("Brakujące klipy — automatyczna akceptacja niemożliwa.")
            self.accept_shots(kind="auto")
        rec = self.run_edit(edit_settings or default_edit_settings(st.data["inputs"].get("quality_profile"), orch=self))
        st.add_timing("total_auto_run", time.perf_counter() - t_all)
        return rec


def default_edit_settings(profile_key="standard", orch=None):
    from src.postprocess import profiles as PF
    prof = PF.load().get(profile_key or "standard", PF.DEFAULTS["standard"])
    return {"mode": "script", "intensity": 0.5, "subtitles": True, "show_lyrics": False, "transitions": False,
            "production": orch.production_settings() if orch is not None else PF.to_settings(prof)}


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def _p7_estimate(prof, duration_s):
    """Seconds for P7 from the local pipeline benchmark (falls back to conservative numbers)."""
    bench = _read_json(paths.REPORTS / "p7_evidence" / "benchmark" / "pipeline_benchmark.json") or {}
    res = prof.get("resolution", "1080p")
    fps = prof.get("fps", "24/1").split("/")[0]
    up = (prof.get("upscaler") or {}).get("kind")
    it = (prof.get("interpolator") or {}).get("kind")
    key = f"{res}{fps}_" + ("lanczos" if up == "lanczos" else "vsr_high" if it in (None, "none") else f"vsr_{it}")
    for k, v in bench.items():
        if k.startswith(key) and v.get("total_s") and v.get("range_s"):
            per = v["total_s"] / (v["range_s"][1] - v["range_s"][0])
            return per * duration_s
    return duration_s * (0.1 if up == "lanczos" else 1.0 if res != "2160p" else 3.0)


def _hint(e) -> str:
    from src.error_classifier import classify_error
    return classify_error(e)["hint_pl"]


def _p4_label(ev):
    k = ev.get("event")
    if k == "image":
        return f"Obraz gotowy: {ev.get('slot')} ({ev.get('seconds')} s)"
    if k == "progress":
        return f"Generowanie {ev.get('slot') or ''} {ev.get('message_pl') or ''}".strip()
    return ev.get("message_pl") or ev.get("message") or f"Storyboard: {k}"


def _p5_label(ev):
    return ev.get("message_pl") or (f"Klip {ev.get('clip_id')}: {ev.get('stage')}" if ev.get("clip_id") else f"Ujęcia: {ev.get('event')}")


def _a2v_summary(a):
    """1.0.20: compact A2V synchronisation evidence of one export (stored in production.json)."""
    if not a:
        return None
    m = a.get("measured") or {}
    return {"plan_pass": (a.get("plan") or {}).get("pass"), "plan_max_error_frames": (a.get("plan") or {}).get("max_abs_error_frames"),
            "ffmpeg_pass": (a.get("ffmpeg") or {}).get("pass"),
            "ffmpeg_max_error_frames": max((abs(r["error_frames"]) for r in (a.get("ffmpeg") or {}).get("rows") or []), default=None),
            "measured_pass": m.get("pass"), "measured_max_drift_frames": m.get("max_abs_drift_frames"),
            "measured_shots": len(m.get("shots") or []), "stale_sources": a.get("stale_sources")}


def _p7_label(ev):
    if ev.get("stage") == "postprocess":
        return f"Skalowanie / interpolacja AI: {ev.get('frame')}/{ev.get('total_frames')} kl. ({ev.get('fps')} kl./s)"
    if ev.get("stage") == "render":
        return f"Kodowanie teledysku: {ev.get('frame')}/{ev.get('total_frames')} kl."
    return "Montaż"
