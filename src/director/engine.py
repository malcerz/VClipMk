"""Director orchestration (P3): stages, resume, locks, staleness, edits.

Work folder: ``projects/<stem>_<sha8>/director/work`` (state.json, one JSON per
finished stage, LLM cache). A cancelled or failed run resumes from the first
stage that is not done (finished LLM calls come back from the cache).
Exports go to ``director/versions/v###`` and are never deleted here.

Stage dependencies (a stage is ``needs_update`` when the fingerprint of its
inputs differs from the one it was produced with)::

    inputs(text, P1, P2 sync) ─┬─ 1 interpretation ── 2 concepts ── 3 bible ─┐
                               └──────────────────────────────── 4 story ◄─┘
    4 story + budget ── montage (deterministic) ── 5 shot plan ── 6 prompts ── 7 consistency

Element level: editing a character marks only the scenes and clips that use
it; editing a scene marks its own clips. Locked and approved items are kept
verbatim by every regeneration.
"""
import copy
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from src import __version__, paths
from src.director import budget as B
from src.director import planner as P
from src.director import stages as ST
from src.director import validate as V
from src.director.context import fingerprint, load_inputs
from src.director.llm import CachedLLM, OllamaBackend

MIN_SPLIT = 2.0  # s — minimal part of a segment on each side of an anchor-line scene start
STAGES = ["interpretation", "concepts", "bible", "story", "montage", "shot_plan", "prompts", "consistency"]
STAGES_PL = {"interpretation": "1. Interpretacja", "concepts": "2. Koncepcje", "bible": "3. Visual Bible",
             "story": "4. Historia i sceny", "montage": "Montaż (deterministyczny)", "shot_plan": "5. Plan ujęć",
             "prompts": "6. Prompty klipów", "consistency": "7. Spójność"}
LOCK_KINDS = ("concepts", "characters", "locations", "props", "scenes", "shots", "clips")
DEFAULT_SETTINGS = {"video_type": "auto", "aesthetic": "auto", "custom_aesthetic": "", "directions": "",
                    "concept_mode": "auto", "chosen_concept": None, "model": None, "budget": B.make("standard")}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Director:
    def __init__(self, audio_path, settings=None, backend=None, cancelled=None, on_progress=None, on_call=None,
                 lyrics_text=None, alignment_path=None, analysis_path=None, subdir="director"):
        self.audio = Path(audio_path)
        self.pdir = paths.project_dir(self.audio)
        self.dir = paths.ensure_inside(self.pdir / subdir, "folder reżysera")
        self.work = self.dir / "work"
        self.work.mkdir(parents=True, exist_ok=True)
        self.cancelled = cancelled or (lambda: False)
        self.on_progress = on_progress or (lambda *a: None)
        self.state = self._load_state()
        if settings:
            self.update_settings(settings, save=False)
        self.backend = backend
        self.on_call = on_call
        self._llm = None
        self.analysis_path = Path(analysis_path) if analysis_path else self.pdir / "analysis.json"
        self.alignment_path = Path(alignment_path) if alignment_path else self.pdir / "lyrics" / "lyrics_alignment.json"
        self.lyrics_text = lyrics_text
        self.ctx = None

    # ----------------------------------------------------------- state
    def _load_state(self):
        p = self.work / "state.json"
        if p.exists():
            st = json.loads(p.read_text(encoding="utf-8"))
        else:
            st = {"format": "vclipmk.director.state", "format_version": 1, "created_at": now(),
                  "settings": copy.deepcopy(DEFAULT_SETTINGS), "stages": {}, "locks": {k: [] for k in LOCK_KINDS},
                  "approved": {k: [] for k in LOCK_KINDS}, "item_flags": {}, "history": [], "exports": []}
        for k in LOCK_KINDS:
            st["locks"].setdefault(k, [])
            st["approved"].setdefault(k, [])
        st["settings"] = {**copy.deepcopy(DEFAULT_SETTINGS), **st.get("settings", {})}
        st["settings"]["budget"] = {**B.make(st["settings"]["budget"].get("profile", "standard")), **st["settings"]["budget"]}
        return st

    def save(self):
        p = self.work / "state.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    def out(self, stage):
        p = self.work / f"{stage}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def _write(self, stage, data):
        p = self.work / f"{stage}.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    def update_settings(self, settings, save=True):
        s = self.state["settings"]
        for k, v in settings.items():
            if k == "budget":
                prof = v.get("profile", s["budget"].get("profile"))
                base = B.make(prof) if prof != s["budget"].get("profile") else s["budget"]
                s["budget"] = {**base, **v}
            else:
                s[k] = v
        if save:
            self.save()

    @property
    def settings(self):
        return self.state["settings"]

    @property
    def llm(self):
        if self._llm is None:
            self._llm = CachedLLM(self.backend or OllamaBackend(model=self.settings.get("model")), self.work / "llm_cache",
                                  cancelled=self.cancelled, on_call=self.on_call)
        return self._llm

    # ----------------------------------------------------------- inputs
    def load_context(self):
        if not self.analysis_path.exists():
            raise FileNotFoundError("Brak analizy P1 (analysis.json) dla tego pliku — najpierw uruchom analizę.")
        analysis = json.loads(self.analysis_path.read_text(encoding="utf-8"))
        alignment = None
        if self.alignment_path and self.alignment_path.exists():
            alignment = json.loads(self.alignment_path.read_text(encoding="utf-8"))
        text = self.lyrics_text
        if text is None and alignment is None:
            tp = self.pdir / "lyrics" / "lyrics.txt"
            text = tp.read_text(encoding="utf-8") if tp.exists() else None
        self.ctx = load_inputs(self.audio, analysis, alignment, text, {"directions": self.settings.get("directions")})
        from src.production import formats as FMT  # 1.0.1 project format (16:9 / 9:16) -> composition instruction
        self.ctx["framing_pl"] = FMT.framing_pl(self.settings["budget"].get("aspect"))
        return self.ctx

    def time_range(self):
        return B.time_range(self.settings["budget"], self.ctx["duration"])

    # ----------------------------------------------------------- dependencies
    def _deps(self, stage):
        s, b = self.settings, self.settings["budget"]
        user = {k: s.get(k) for k in ("video_type", "aesthetic", "custom_aesthetic", "directions")}
        fp = lambda st: (self.state["stages"].get(st) or {}).get("output_fp")
        if stage == "interpretation":
            return fingerprint([self.ctx["lyrics"]["text_sha256"], [l["id"] for l in self.ctx["lines"]], self.ctx["p1"]["analysis_id"], user])
        if stage == "concepts":
            return fingerprint([fp("interpretation"), user])
        if stage == "bible":
            return fingerprint([fp("concepts"), s.get("chosen_concept"), b["max_characters"], b["max_locations"], b.get("aspect"), b.get("width"), b.get("height")])
        if stage == "story":
            a = b.get("aspect")
            return fingerprint([fp("bible"), self.ctx["inputs_fingerprint"], fp("interpretation")] + ([a] if a not in (None, "16:9") else []))
        if stage == "montage":
            keys = ("fps", "clip_seconds", "max_clips", "max_reuse_ratio", "target_shot_seconds", "min_shot_seconds",
                    "max_shot_seconds", "excerpt_seconds", "excerpt_start")
            deps = {k: b.get(k) for k in keys}
            # 0.4.0 keys count only when changed from neutral, so montages of 0.3.0 stay valid
            deps.update({k: b.get(k) for k, neutral in (("edit_intensity", "auto"), ("fill_clip_budget", False))
                         if b.get(k) not in (None, neutral)})
            return fingerprint([fp("story"), self.ctx["inputs_fingerprint"], deps])
        if stage == "shot_plan":
            a = b.get("aspect")
            return fingerprint([fp("montage"), fp("bible")] + ([a] if a not in (None, "16:9") else []))
        if stage == "prompts":
            return fingerprint([fp("shot_plan"), fp("bible"), b.get("aspect"), b.get("width"), b.get("height")])
        if stage == "consistency":
            return fingerprint([fp("prompts")])

    def status(self):
        """Per stage: done / needs_update / pending (+ stats)."""
        if self.ctx is None:
            self.load_context()
        out, broken = {}, False
        for st in STAGES:
            rec = self.state["stages"].get(st)
            if rec is None or rec.get("status") != "done" or broken:
                out[st] = {"status": (rec or {}).get("status", "pending") if not broken or rec is None else "needs_update"}
                if rec is None or rec.get("status") != "done":
                    broken = True
                continue
            if rec.get("deps_fp") != self._deps(st):
                out[st] = {**rec, "status": "needs_update"}
                broken = True
            else:
                out[st] = rec
        return out

    def first_pending(self):
        for st, r in self.status().items():
            if r["status"] != "done":
                return st
        return None

    def _finish(self, stage, data, stats, t0, extra=None):
        self._write(stage, data)
        self.state["stages"][stage] = {"status": "done", "finished_at": now(), "seconds": round(time.perf_counter() - t0, 1),
                                       "deps_fp": self._deps(stage), "output_fp": fingerprint(data), "llm": stats, **(extra or {})}
        self.state["history"].append({"stage": stage, "at": now(), "event": "done"})
        self.save()

    # ----------------------------------------------------------- run
    def run(self, until=None, from_stage=None):
        """Run (or resume) the pipeline up to ``until`` (inclusive). Idle sleep
        is blocked while it runs (same mechanism as P1/P2)."""
        from src.power import keep_awake
        with keep_awake() as active:
            self.state["keep_awake_active"] = active
            return self._run(until, from_stage)

    # ----------------------------------------------------------- accepted scenario (0.4.0)
    def accept_scenario(self, version=None, value=True):
        """Mark the current scenario (and its export) as accepted: later runs never
        overwrite its stages; a new scenario needs an explicit ``unaccept``."""
        if value:
            self.state["accepted"] = {"at": now(), "version": version or (self.state.get("exports") or [{}])[-1].get("version"),
                                      "stages": {k: (v or {}).get("output_fp") for k, v in self.state["stages"].items()}}
        else:
            self.state.pop("accepted", None)
        self.save()

    @property
    def accepted(self):
        return self.state.get("accepted")

    def _guard_accepted(self):
        if self.accepted:
            raise PermissionError(f"Scenariusz jest zaakceptowany ({self.accepted.get('version')}) — edycja zablokowana. "
                                  "Cofnij akceptację, aby go zmienić.")

    def _run(self, until=None, from_stage=None):
        self.load_context()
        if self.accepted:
            raise PermissionError(f"Scenariusz jest zaakceptowany ({self.accepted.get('version')}) — nie zostanie nadpisany. "
                                  "Cofnij akceptację, aby wygenerować nową wersję.")
        start = from_stage or self.first_pending()
        if start is None:
            return self.status()
        i0 = STAGES.index(start)
        i1 = STAGES.index(until) if until else len(STAGES) - 1
        try:
            for st in STAGES[i0:i1 + 1]:
                if self.cancelled():
                    raise InterruptedError("Generowanie anulowane.")
                if st == "bible" and self.settings.get("chosen_concept") is None:
                    if self.settings.get("concept_mode") == "auto":
                        self.settings["chosen_concept"] = self._auto_concept()
                    else:
                        self.state["stages"]["bible"] = {"status": "waiting_for_user",
                                                         "message_pl": "Wybierz koncepcję w zakładce Koncepcja."}
                        self.save()
                        return self.status()
                self.on_progress(st, 0.0, f"{STAGES_PL[st]}…")
                if self.cancelled():
                    raise InterruptedError("Generowanie anulowane.")
                getattr(self, f"_stage_{st}")()
                self.on_progress(st, 1.0, f"{STAGES_PL[st]} — gotowe")
        except InterruptedError:
            self.state["history"].append({"stage": st, "at": now(), "event": "cancelled"})
            self.state["stages"].setdefault(st, {})["status"] = "cancelled"
            self.save()
            raise
        except Exception as e:
            self.state["history"].append({"stage": st, "at": now(), "event": "error", "error": str(e)[:500]})
            self.state["stages"].setdefault(st, {})["status"] = "error"
            self.state["stages"][st]["error"] = str(e)[:500]
            self.save()
            raise
        return self.status()

    def stop_llm(self):
        if self._llm is not None:
            return self._llm.stop()
        return {}

    def _calls_since(self, n0):
        calls = self.llm.calls[n0:]
        live = [c for c in calls if not c.get("cache_hit")]
        tok = sum(c.get("output_tokens") or 0 for c in live)
        sec = sum(c.get("seconds") or 0 for c in live)
        vr = [c.get(k) or 0 for c in live for k in ("vram_used_before_bytes", "vram_used_after_bytes")]
        return {"calls": len(calls), "cache_hits": len(calls) - len(live), "output_tokens": tok,
                "prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in live), "llm_seconds": round(sec, 1),
                "tokens_per_second": round(tok / sec, 1) if sec else None,
                "global_vram_peak_sampled_bytes": max(vr) if vr else None}

    def _user(self):
        s = self.settings
        return {k: s.get(k) for k in ("video_type", "aesthetic", "custom_aesthetic", "directions")}

    # ----------------------------------------------------------- stages
    def _stage_interpretation(self, nonce=None):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        r = ST.interpretation(self.llm, self.ctx, self._user(), nonce=nonce)
        self._finish("interpretation", r, self._calls_since(n0), t0)

    def _stage_concepts(self, nonce=None):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        prev = self.out("concepts")
        keep = {}
        if prev:
            for i in self._locked("concepts") + self._approved("concepts"):
                if isinstance(i, int) and i < len(prev["concepts"]):
                    keep[i] = prev["concepts"][i]
        r = ST.concepts(self.llm, self.ctx, self._user(), self.out("interpretation"), keep=keep, nonce=nonce)
        if self.settings.get("concept_mode") == "auto" or self.settings.get("chosen_concept") is not None:
            if self.settings.get("chosen_concept") is None or self.settings["chosen_concept"] not in keep:
                self.settings["chosen_concept"] = self._auto_concept(r["concepts"]) if self.settings.get("concept_mode") == "auto" else None
        self._finish("concepts", r, self._calls_since(n0), t0)

    def _auto_concept(self, items=None):
        items = items or self.out("concepts")["concepts"]
        rank = {"low": 0, "medium": 1, "high": 2}
        return min(range(len(items)), key=lambda i: (rank.get(items[i].get("generation_difficulty"), 1), i))

    def concept(self):
        c = self.out("concepts")
        i = self.settings.get("chosen_concept")
        return None if c is None or i is None else c["concepts"][i]

    def _locked_items(self, group, data):
        keep = set(self._locked(group)) | set(self._approved(group))
        return [x for x in (data or {}).get(group) or [] if x.get("id") in keep]

    def _stage_bible(self, nonce=None):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        prev = (self.out("bible") or {}).get("data")
        locked = {g: self._locked_items(g, prev) for g in ("characters", "locations", "props")}
        r = ST.bible(self.llm, self.ctx, self._user(), self.out("interpretation"), self.concept(), self.settings["budget"],
                     locked=locked, nonce=nonce)
        self._finish("bible", r, self._calls_since(n0), t0)

    def _stage_story(self, nonce=None):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        prev = (self.out("story") or {}).get("data")
        locked = [s for s in (prev or {}).get("scenes") or [] if s["id"] in set(self._locked("scenes")) | set(self._approved("scenes"))]
        r = ST.story(self.llm, self.ctx, self._user(), self.out("interpretation"), self.concept(), self.out("bible")["data"],
                     locked_scenes=locked, nonce=nonce)
        self._finish("story", r, self._calls_since(n0), t0)

    def _stage_montage(self):
        t0 = time.perf_counter()
        prev = self.out("montage")
        locked_shots = set(self._locked("shots"))
        if prev and locked_shots and (self.state["stages"].get("montage") or {}).get("status") == "done":
            # keep a montage that has locked (manually edited) shots; only report
            r = dict(prev)
            r["notes"] = list(prev.get("notes") or []) + ["Montaż zawiera zablokowane ujęcia — nie przeliczono automatycznie "
                                                          "(odblokuj ujęcia, aby przeliczyć)."]
            self._finish("montage", r, None, t0)
            return
        r = self.compute_montage()
        self._finish("montage", r, None, t0)

    def compute_montage(self):
        b = self.settings["budget"]
        fps = int(b["fps"])
        scenes = self.out("story")["data"]["scenes"]
        t_range = self.time_range()
        timed, notes = scene_times(scenes, self.ctx, t_range)
        sf = P.scene_frames(timed, fps, t_range)
        # 0.4.0: scene pace from several cues (not BPM alone), calm-song profile, user intensity
        from src.director import pacing
        song = pacing.apply(sf, self.ctx, fps, b.get("edit_intensity") or "auto")
        shots, info = P.plan_shots(self.ctx, sf, fps, float(b["clip_seconds"]), user=b, t_range=t_range)
        clips, cinfo, conflicts = P.allocate_clips(sf, shots, fps, b)
        f0, f1 = round(t_range[0] * fps), round(t_range[1] * fps)
        errs = P.validate_timeline(shots, clips, fps, f0, f1)
        bible_d = self.out("bible")["data"]
        est, warns = B.estimate(b, len(clips), len(shots), len(bible_d.get("characters") or []),
                                len(bible_d.get("locations") or []), len(sf), t_range[1] - t_range[0])
        if len(clips) > int(b["max_clips"]):
            conflicts.append({"kind": "clips_over_budget", "message_pl": f"{len(clips)} klipów > budżet {b['max_clips']}"})
        for s in shots:
            s["timecode_in"] = timecode(s["start_frame"], fps)
            s["timecode_out"] = timecode(s["end_frame"], fps)
            s["lines"] = [l["id"] for l in self.ctx["lines"] if l["start"] is not None and s["start"] - 1e-6 <= l["start"] < s["end"]]
        return {"fps": fps, "range_seconds": list(t_range), "range_frames": [f0, f1],
                "scenes": [{k: sc.get(k) for k in ("id", "start", "end", "start_frame", "end_frame", "pace", "pace_llm",
                                                    "pace_reasons_pl", "cut_density", "reuse_clips_from_scene", "timing_source")}
                           for sc in sf],
                "song_profile": song, "planner_version": "0.4.0",
                "shots": shots, "clips": clips, "planner": info, "allocation": cinfo, "conflicts": conflicts,
                "timeline_errors": errs, "estimate": est, "budget_warnings": warns, "notes": notes + info.get("notes", []),
                "statistics": P.cut_statistics(shots, fps)}

    def _stage_shot_plan(self):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        m = self.out("montage")
        scenes = {s["id"]: s for s in self.out("story")["data"]["scenes"]}
        res = {"scenes": {}, "validation": {}}
        ids = [s["id"] for s in m["scenes"]]
        for k, sid in enumerate(ids):
            if self.cancelled():
                raise InterruptedError("Generowanie anulowane.")
            self.on_progress("shot_plan", k / max(1, len(ids)), f"Plan ujęć {sid}")
            r = ST.shot_plan(self.llm, self.ctx, self.concept(), self.out("bible")["data"], scenes[sid], m["shots"], m["clips"])
            res["scenes"][sid] = r["data"]
            res["validation"][sid] = r["validation"]
        self._finish("shot_plan", res, self._calls_since(n0), t0)

    def _plan_for(self, sid):
        return {"data": self.out("shot_plan")["scenes"][sid]}

    def _stage_prompts(self):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        m = self.out("montage")
        scenes = {s["id"]: s for s in self.out("story")["data"]["scenes"]}
        prev = self.out("prompts") or {"clips": {}}
        keep = set(self._locked("clips")) | set(self._approved("clips"))
        res = {"clips": {}, "validation": {"errors": {}, "warnings": {}, "retries": 0}, "orphaned_locked": prev.get("orphaned_locked", [])}
        clip_ids = {c["id"] for c in m["clips"]}
        for cid in keep:
            if cid in prev["clips"] and cid not in clip_ids:
                res["orphaned_locked"].append({"clip": prev["clips"][cid], "note_pl": "zablokowany klip nie występuje w nowym montażu"})
        sids = [s["id"] for s in m["scenes"]]
        for k, sid in enumerate(sids):
            if self.cancelled():
                raise InterruptedError("Generowanie anulowane.")
            self.on_progress("prompts", k / max(1, len(sids)), f"Prompty {sid}")
            own = [c for c in m["clips"] if c["scene_id"] == sid and c["id"] not in keep]
            for c in m["clips"]:
                if c["scene_id"] == sid and c["id"] in keep and c["id"] in prev["clips"]:
                    res["clips"][c["id"]] = prev["clips"][c["id"]]
            if not own:
                continue
            r = ST.clip_prompts(self.llm, self.ctx, self.concept(), self.out("bible")["data"], scenes[sid], self._plan_for(sid), own)
            res["clips"].update(r["clips"])
            res["validation"]["errors"].update(r["validation"]["errors"])
            res["validation"]["warnings"].update(r["validation"]["warnings"])
            res["validation"]["retries"] += r["validation"]["retries"]
        for cid in list(self.state["item_flags"]):
            if cid in res["clips"] and cid not in keep:
                self.state["item_flags"].pop(cid, None)
        self._finish("prompts", res, self._calls_since(n0), t0)

    def _stage_consistency(self):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        pr = self.out("prompts")
        bible_d = self.out("bible")["data"]
        issues = ST.consistency(self.llm, bible_d, pr["clips"])
        fixed = []
        m = self.out("montage")
        scenes = {s["id"]: s for s in self.out("story")["data"]["scenes"]}
        keep = set(self._locked("clips")) | set(self._approved("clips"))
        high = {}
        for it in issues:
            if it.get("severity") == "high" and it["clip_id"] not in keep:
                high.setdefault(it["clip_id"], []).append(f"{it.get('field')}: {it.get('issue_pl')}")
        for cid, errs in list(high.items())[:12]:
            clip = next((c for c in m["clips"] if c["id"] == cid), None)
            if clip is None:
                continue
            sc = scenes[clip["scene_id"]]
            plan = self._plan_for(sc["id"])
            brief = {c["clip_id"]: c for c in plan["data"].get("clips") or []}
            c = ST.regenerate_clip(self.llm, self.ctx, self.concept(), bible_d, sc, plan, clip, brief, prev=pr["clips"].get(cid),
                                   errors=errs)
            e, _ = V.clip_prompt(c, sc, bible_d) if c else (["brak odpowiedzi"], [])
            if c and not e:
                pr["clips"][cid] = c
                fixed.append(cid)
        if fixed:
            self._write("prompts", pr)
            self.state["stages"]["prompts"]["output_fp"] = fingerprint(pr)
        det = self.validate_all()
        self._finish("consistency", {"llm_issues": issues, "regenerated_after_review": fixed, "validation": det},
                     self._calls_since(n0), t0)

    # ----------------------------------------------------------- validation
    def validate_all(self):
        """Deterministic checks of the whole package (JSON links, timeline, prompts)."""
        out = {"errors": [], "warnings": []}
        bible_d = (self.out("bible") or {}).get("data") or {}
        story_d = (self.out("story") or {}).get("data") or {}
        m = self.out("montage")
        pr = self.out("prompts") or {"clips": {}}
        scenes = {s["id"]: s for s in story_d.get("scenes") or []}
        e, w = V.bible(bible_d, self.settings["budget"], set(self._locked("characters")) | set(self._locked("locations")))
        out["errors"] += [f"bible: {x}" for x in e]
        out["errors"] += [f"story: {x}" for x in V.story_structure(story_d.get("scenes") or [], self.ctx)]
        for s in scenes.values():
            out["errors"] += [f"story: {x}" for x in V.scene(s, self.ctx, bible_d)]
        out["warnings"] += [f"story: {x}" for x in ((self.out("story") or {}).get("validation") or {}).get("warnings") or []]
        if m:
            out["errors"] += [f"timeline: {x}" for x in m.get("timeline_errors") or []]
            out["errors"] += [f"timeline: {x}" for x in P.validate_timeline(m["shots"], m["clips"], m["fps"], *m["range_frames"])]
            for c in m["clips"]:
                p = pr["clips"].get(c["id"])
                if p is None:
                    out["errors"].append(f"prompts: brak promptu dla {c['id']}")
                    continue
                e, w = V.clip_prompt(p, scenes.get(c["scene_id"]), bible_d)
                out["errors"] += [f"prompts: {x}" for x in e]
                out["warnings"] += [f"prompts: {x}" for x in w]
            for s in m["shots"]:
                if s["scene_id"] not in scenes:
                    out["errors"].append(f"montage: {s['id']} wskazuje nieistniejącą scenę {s['scene_id']}")
        for st in ("interpretation", "concepts", "bible", "story", "shot_plan", "prompts"):
            cnt = [0, []]
            V.normalize(self.out(st), cnt)
            if cnt[1]:
                out["warnings"].append(f"{st}: słowa w obcym alfabecie: {', '.join(sorted(set(cnt[1]))[:8])}")
        return out

    # ----------------------------------------------------------- locks / edits
    def _locked(self, kind):
        return self.state["locks"].get(kind, [])

    def _approved(self, kind):
        return self.state["approved"].get(kind, [])

    def set_lock(self, kind, item_id, value=True):
        lst = self.state["locks"][kind]
        if value and item_id not in lst:
            lst.append(item_id)
        if not value and item_id in lst:
            lst.remove(item_id)
        self.save()

    def set_approved(self, kind, item_id, value=True):
        lst = self.state["approved"][kind]
        if value and item_id not in lst:
            lst.append(item_id)
        if not value and item_id in lst:
            lst.remove(item_id)
        self.save()

    def is_locked(self, kind, item_id):
        return item_id in self._locked(kind)

    def _flag(self, ids, reason):
        for i in ids:
            self.state["item_flags"][i] = {"status": "needs_update", "reason_pl": reason, "at": now()}

    def dependents_of(self, kind, item_id):
        """IDs (scenes, clips) that use a bible element / scene."""
        story_d = (self.out("story") or {}).get("data") or {}
        pr = (self.out("prompts") or {}).get("clips") or {}
        m = self.out("montage") or {"clips": []}
        scenes, clips = [], []
        if kind in ("characters", "locations", "props"):
            key = {"characters": "character_ids", "locations": "location_id", "props": "prop_ids"}[kind]
            for s in story_d.get("scenes") or []:
                v = s.get(key)
                if (item_id == v) if isinstance(v, str) else (item_id in (v or [])):
                    scenes.append(s["id"])
            for cid, p in pr.items():
                v = (p or {}).get(key)
                if (item_id == v) if isinstance(v, str) else (item_id in (v or [])):
                    clips.append(cid)
        elif kind == "scenes":
            scenes = [item_id]
            clips = [c["id"] for c in m["clips"] if c["scene_id"] == item_id]
        return {"scenes": scenes, "clips": clips}

    def edit_bible_item(self, group, item):
        self._guard_accepted()
        """Replace one character / location / prop (user edit). Only its dependents are marked."""
        r = self.out("bible")
        items = r["data"][group]
        for i, x in enumerate(items):
            if x["id"] == item["id"]:
                items[i] = item
                break
        else:
            items.append(item)
        self._write("bible", r)
        self._mark_output_changed("bible", r, keep_downstream=True)
        dep = self.dependents_of(group, item["id"])
        self._flag(dep["scenes"] + dep["clips"], f"zmieniono {item['id']}")
        self.save()
        return dep

    def regenerate_bible_item(self, group, item_id, instruction=None):
        self._guard_accepted()
        if self.is_locked(group, item_id):
            raise PermissionError(f"{item_id} jest zablokowany.")
        self.load_context() if self.ctx is None else None
        bible_d = self.out("bible")["data"]
        item = ST.regenerate_bible_item(self.llm, self.ctx, self.concept(), bible_d, group, item_id,
                                        nonce=_nonce(), instruction=instruction)
        return self.edit_bible_item(group, item)

    def edit_scene(self, scene):
        self._guard_accepted()
        r = self.out("story")
        for i, s in enumerate(r["data"]["scenes"]):
            if s["id"] == scene["id"]:
                r["data"]["scenes"][i] = scene
        self._write("story", r)
        timing_changed = True
        self._mark_output_changed("story", r, keep_downstream=not timing_changed)
        dep = self.dependents_of("scenes", scene["id"])
        self._flag(dep["clips"], f"zmieniono scenę {scene['id']}")
        self.save()
        return dep

    def regenerate_scene(self, scene_id, instruction=None):
        self._guard_accepted()
        if self.is_locked("scenes", scene_id):
            raise PermissionError(f"{scene_id} jest zablokowana.")
        self.load_context() if self.ctx is None else None
        scenes = self.out("story")["data"]["scenes"]
        s = ST.regenerate_scene(self.llm, self.ctx, self._user(), self.concept(), self.out("bible")["data"], scenes, scene_id,
                                nonce=_nonce(), instruction=instruction)
        return self.edit_scene(s)

    def edit_clip_prompt(self, clip_id, prompt):
        self._guard_accepted()
        r = self.out("prompts")
        r["clips"][clip_id] = prompt
        self._write("prompts", r)
        self._mark_output_changed("prompts", r, keep_downstream=False)
        self.state["item_flags"].pop(clip_id, None)
        self.save()

    def regenerate_clip(self, clip_id, instruction=None):
        self._guard_accepted()
        if self.is_locked("clips", clip_id):
            raise PermissionError(f"{clip_id} jest zablokowany.")
        self.load_context() if self.ctx is None else None
        m = self.out("montage")
        clip = next(c for c in m["clips"] if c["id"] == clip_id)
        sc = next(s for s in self.out("story")["data"]["scenes"] if s["id"] == clip["scene_id"])
        plan = self._plan_for(sc["id"])
        brief = {c["clip_id"]: c for c in plan["data"].get("clips") or []}
        bible_d = self.out("bible")["data"]
        prev = (self.out("prompts") or {}).get("clips", {}).get(clip_id)
        e0 = V.clip_prompt(prev, sc, bible_d)[0] if prev else []  # tell the model what is wrong with the current version
        c = ST.regenerate_clip(self.llm, self.ctx, self.concept(), bible_d, sc, plan, clip, brief, prev=prev, errors=e0,
                               nonce=_nonce(), instruction=instruction)
        e, w = V.clip_prompt(c, sc, bible_d) if c is not None else (["brak klipu w odpowiedzi"], [])
        k = 0
        while e and k < ST.MAX_RETRY:
            k += 1
            c2 = ST.regenerate_clip(self.llm, self.ctx, self.concept(), bible_d, sc, plan, clip, brief, prev=c, errors=e, attempt=k)
            if c2 is not None:
                c = c2
                e, w = V.clip_prompt(c, sc, bible_d)
        if c is None:
            raise RuntimeError(f"{clip_id}: model nie zwrócił klipu — poprzednia wersja bez zmian.")
        self.edit_clip_prompt(clip_id, c)
        return {"errors": e, "warnings": w}

    def regenerate_concept(self, idx):
        self._guard_accepted()
        if idx in self._locked("concepts"):
            raise PermissionError(f"Koncepcja {idx + 1} jest zablokowana.")
        self.load_context() if self.ctx is None else None
        r = self.out("concepts")
        r["concepts"] = ST.regenerate_concept(self.llm, self.ctx, self._user(), self.out("interpretation"), r["concepts"], idx, _nonce())
        e, w, sims = V.concepts(r["concepts"], self.ctx, self._user())
        r["validation"] = {"errors": e, "warnings": w, "retries": 0,
                           "similarity": [{"pair": list(p), "jaccard": round(s, 3)} for p, s in sims]}
        self._write("concepts", r)
        self._mark_output_changed("concepts", r, keep_downstream=self.settings.get("chosen_concept") != idx)
        self.save()
        return r

    def edit_concept(self, idx, concept):
        self._guard_accepted()
        r = self.out("concepts")
        concept["id"] = f"C{idx + 1}"
        r["concepts"][idx] = concept
        self._write("concepts", r)
        self._mark_output_changed("concepts", r, keep_downstream=self.settings.get("chosen_concept") != idx)
        self.save()

    def choose_concept(self, idx):
        self._guard_accepted()
        self.settings["chosen_concept"] = idx
        self.save()

    def _mark_output_changed(self, stage, data, keep_downstream):
        """Update the stage's output fingerprint. With ``keep_downstream`` the
        dependent stages are re-pinned to the new fingerprint (element-level
        flags mark what really needs an update instead)."""
        rec = self.state["stages"].get(stage)
        if not rec:
            return
        rec["output_fp"] = fingerprint(data)
        rec["edited_at"] = now()
        if keep_downstream:
            i = STAGES.index(stage)
            for st in STAGES[i + 1:]:
                r = self.state["stages"].get(st)
                if r and r.get("status") == "done":
                    r["deps_fp"] = self._deps(st)
                    r["output_fp"] = r.get("output_fp")

    # ----------------------------------------------------------- storyboard edits
    def move_cut(self, shot_id, new_start_frame):
        self._guard_accepted()
        """Move the cut at the start of ``shot_id`` (between it and the previous shot)."""
        m = self.out("montage")
        sh = m["shots"]
        i = next(k for k, s in enumerate(sh) if s["id"] == shot_id)
        if i == 0:
            raise ValueError("Początek pierwszego ujęcia jest początkiem osi czasu.")
        a, b = sh[i - 1], sh[i]
        if self.is_locked("shots", a["id"]) or self.is_locked("shots", b["id"]):
            raise PermissionError("Ujęcie jest zablokowane.")
        f = int(new_start_frame)
        if not (a["start_frame"] < f < b["end_frame"]):
            raise ValueError("Cięcie musi pozostać między sąsiednimi cięciami.")
        clip_f = round(float(self.settings["budget"]["clip_seconds"]) * m["fps"])
        if f - a["start_frame"] > clip_f or b["end_frame"] - f > clip_f:
            raise ValueError("Ujęcie byłoby dłuższe niż klip.")
        old = copy.deepcopy((a, b))
        a["end_frame"] = f
        b["start_frame"] = f
        for s in (a, b):
            _retime(s, m["fps"], clip_f)
        if a["scene_id"] != b["scene_id"]:
            for sc in m["scenes"]:
                if sc["id"] == b["scene_id"]:
                    sc["start_frame"] = f
                    sc["start"] = round(f / m["fps"], 4)
                if sc["id"] == a["scene_id"]:
                    sc["end_frame"] = f
                    sc["end"] = round(f / m["fps"], 4)
        errs = P.validate_timeline(sh, m["clips"], m["fps"], *m["range_frames"])
        if errs:
            a.clear(); a.update(old[0]); b.clear(); b.update(old[1])
            raise ValueError("; ".join(errs[:3]))
        self._after_montage_edit(m, [a["id"], b["id"]])
        return a, b

    def reassign_clip(self, shot_id, clip_id):
        self._guard_accepted()
        m = self.out("montage")
        s = next(x for x in m["shots"] if x["id"] == shot_id)
        if self.is_locked("shots", shot_id):
            raise PermissionError("Ujęcie jest zablokowane.")
        c = next(x for x in m["clips"] if x["id"] == clip_id)
        old = next(x for x in m["clips"] if x["id"] == s["clip_id"])
        old["used_by_shots"] = [x for x in old["used_by_shots"] if x != shot_id]
        old["uses"] = [u for u in old["uses"] if u["shot"] != shot_id]
        d = s["duration_frames"]
        if d > c["duration_frames"]:
            raise ValueError("Ujęcie dłuższe niż klip.")
        end = max([u["source_out_frame"] for u in c["uses"]] + [0])
        a = end if end + d <= c["duration_frames"] else 0
        s.update({"clip_id": clip_id, "source_in_frame": a, "source_out_frame": a + d, "source_in": round(a / m["fps"], 4),
                  "source_out": round((a + d) / m["fps"], 4), "reuses_material": a == 0 and end > 0 or c["scene_id"] != s["scene_id"],
                  "manual_clip": True})
        c["used_by_shots"].append(shot_id)
        c["uses"].append({"shot": shot_id, "source_in_frame": a, "source_out_frame": a + d})
        self._after_montage_edit(m, [shot_id])
        return s

    def _after_montage_edit(self, m, shot_ids):
        m["timeline_errors"] = P.validate_timeline(m["shots"], m["clips"], m["fps"], *m["range_frames"])
        m["statistics"] = P.cut_statistics(m["shots"], m["fps"])
        for s in m["shots"]:
            if s["id"] in shot_ids:
                s["manual"] = True
                s["timecode_in"] = timecode(s["start_frame"], m["fps"])
                s["timecode_out"] = timecode(s["end_frame"], m["fps"])
                s["lines"] = [l["id"] for l in (self.ctx or self.load_context())["lines"]
                              if l["start"] is not None and s["start"] - 1e-6 <= l["start"] < s["end"]]
        m.setdefault("manual_edits", []).append({"at": now(), "shots": shot_ids})
        self._write("montage", m)
        self._mark_output_changed("montage", m, keep_downstream=True)
        for sid in shot_ids:
            self.set_lock("shots", sid, True)
        self.save()

    # ----------------------------------------------------------- export
    def export(self, note=None):
        from src.director.export import export_version
        if self.ctx is None:
            self.load_context()
        return export_version(self, note=note)


def _retime(s, fps, clip_f):
    s["duration_frames"] = s["end_frame"] - s["start_frame"]
    s["start"] = round(s["start_frame"] / fps, 4)
    s["end"] = round(s["end_frame"] / fps, 4)
    s["duration"] = round(s["duration_frames"] / fps, 4)
    a = s["source_in_frame"]
    if a + s["duration_frames"] > clip_f:
        a = clip_f - s["duration_frames"]
    s["source_in_frame"], s["source_out_frame"] = a, a + s["duration_frames"]
    s["source_in"], s["source_out"] = round(a / fps, 4), round((a + s["duration_frames"]) / fps, 4)


def _nonce():
    return hashlib.sha1(str(time.time_ns()).encode()).hexdigest()[:6]


def timecode(frame, fps):
    s, f = divmod(int(frame), int(fps))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"


def scene_times(scenes, ctx, t_range):
    """Scene start = start of its first segment, or of its anchor line
    (aligned/manual only). Uncertain and unmatched lines never set a time.
    Scenes are contiguous: each ends where the next starts."""
    segs = {s["id"]: s for s in ctx["segments"]}
    lines = {l["id"]: l for l in ctx["lines"]}
    t0, t1 = t_range
    starts, notes, sources = [], [], []
    for sc in scenes:
        ss = [segs[x] for x in sc.get("segment_ids") or [] if x in segs]
        st = min(s["start"] for s in ss) if ss else None
        src = "segment"
        ln = lines.get(sc.get("start_line_id") or "")
        if ln and ln["tier"] == "anchor" and ln["start"] is not None and ss:
            first = min(ss, key=lambda s: s["start"])
            # the anchor splits the first segment only when it leaves a real part on both sides;
            # a line sung right at a segment boundary (pickup) keeps the segment start
            if first["start"] + MIN_SPLIT <= ln["start"] <= first["end"] - MIN_SPLIT:
                st, src = ln["start"], f"wers {ln['id']} (anchor)"
            else:
                notes.append(f"{sc['id']}: wers {ln['id']} ({ln['start']:.2f}s) przy granicy segmentu {first['id']} — "
                             "początek sceny = początek segmentu")
        starts.append(st)
        sources.append(src)
    out = []
    prev = None
    for sc, st, src in zip(scenes, starts, sources):
        if st is None:
            notes.append(f"{sc['id']}: brak segmentów — scena pominięta w osi czasu")
            continue
        if prev is not None and st <= prev + 0.5:
            notes.append(f"{sc['id']}: początek {st:.2f}s nie jest po poprzedniej scenie — scalono z poprzednią")
            continue
        out.append({**sc, "start": st, "timing_source": src})
        prev = st
    if not out:
        raise ValueError("Sceny nie wskazują żadnych segmentów muzyki.")
    out[0]["start"] = min(out[0]["start"], 0.0)
    for a, b in zip(out, out[1:]):
        a["end"] = b["start"]
    out[-1]["end"] = ctx["duration"]
    res = [s for s in out if s["end"] > t0 and s["start"] < t1]
    for s in res:
        s["start"] = max(s["start"], t0)
        s["end"] = min(s["end"], t1)
    return res, notes
