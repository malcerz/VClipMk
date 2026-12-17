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
import os
import threading
import math
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from src import __version__, paths
from src.director import budget as B
from src.director import performance as PERF
from src.clipbank import integrate as CB_INT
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


_WRITE_LOCK = threading.Lock()


def _atomic_text(p, text):
    """1.0.17: atomic write (temp file per thread + replace) that survives a reader holding the file for a moment —
    Windows refuses ``os.replace`` with WinError 5 / 32 then (the GUI thread reads state.json while the scenario
    task saves it); retried for up to ~5 s like ``production.state.atomic_write``."""
    p = Path(p)
    with _WRITE_LOCK:
        tmp = p.with_name(f"{p.name}.{os.getpid()}_{threading.get_ident()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        for attempt in range(50):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                if attempt == 49:
                    tmp.unlink(missing_ok=True)
                    raise
                time.sleep(0.1)


def _concept_index(v):
    """1.0.17: 0 is a valid concept index (C1); only None / invalid values mean 'no choice'."""
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


class Director:
    def __init__(self, audio_path, settings=None, backend=None, cancelled=None, on_progress=None, on_call=None,
                 lyrics_text=None, alignment_path=None, analysis_path=None, subdir="director", project_dir=None):
        self.audio = Path(audio_path)
        # 1.0.14: the caller's project folder is authoritative — several projects may exist for the same MP3
        # (``..._fdb0067d`` and ``..._fdb0067d_20261211_1008``); never fall back to the default folder silently.
        self.pdir = paths.ensure_inside(Path(project_dir), "folder projektu") if project_dir else paths.project_dir(self.audio)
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
        self._state_mtime = None
        if p.exists():
            self._state_mtime = p.stat().st_mtime_ns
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
        _atomic_text(p, json.dumps(self.state, ensure_ascii=False, indent=1))
        self._state_mtime = p.stat().st_mtime_ns

    def reload_if_changed(self) -> bool:
        """1.0.17: another Director object (the advanced Director tab) saved state.json: take its version instead of
        overwriting it later with a stale in-memory copy (e.g. an old concept choice)."""
        p = self.work / "state.json"
        try:
            m = p.stat().st_mtime_ns
        except OSError:
            return False
        if m == getattr(self, "_state_mtime", None):
            return False
        self.state = self._load_state()
        return True

    def out(self, stage):
        p = self.work / f"{stage}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def _write(self, stage, data):
        _atomic_text(self.work / f"{stage}.json", json.dumps(data, ensure_ascii=False, indent=1))

    def update_settings(self, settings, save=True):
        s = self.state["settings"]
        for k, v in settings.items():
            if k == "budget":
                prof = v.get("profile", s["budget"].get("profile"))
                base = B.make(prof) if prof != s["budget"].get("profile") else s["budget"]
                s["budget"] = {**base, **v}
            else:
                if k == "model" and v != s.get(k) and self._llm is not None and self.backend is None:
                    try:  # 1.0.18: another director model — release the previous one and build a new client
                        self._llm.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    self._llm = None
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
        self.ctx = load_inputs(self.audio, analysis, alignment, text, {"directions": self.settings.get("directions")},
                               project_dir=self.pdir)
        from src.production import formats as FMT  # 1.0.1 project format (16:9 / 9:16) -> composition instruction
        self.ctx["framing_pl"] = FMT.framing_pl(self.settings["budget"].get("aspect"))
        if self.settings["budget"].get("use_clip_bank"):
            self.ctx["clip_bank"] = CB_INT.inventory(self.ctx, self.settings["budget"])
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
        band = PERF.deps(b, "bible")  # 1.0.3: empty when the band is off (fingerprints of earlier projects unchanged)
        catalog = self.ctx.get("clip_bank")
        if band and catalog:
            # 1.0.9: reference pictures are not part of the scenario's identity (adding them never repeats the story);
            # an empty ``references`` key keeps the fingerprints of earlier projects unchanged
            band["definition"] = {k: v for k, v in (catalog["band"] or {}).items() if k != "references"} \
                if catalog["band"] else catalog["band"]
        if stage == "bible":
            return fingerprint([fp("concepts"), s.get("chosen_concept"), b["max_characters"], b["max_locations"], b.get("aspect"), b.get("width"), b.get("height")]
                               + ([band] if band else []))
        if stage == "story":
            a = b.get("aspect")
            return fingerprint([fp("bible"), self.ctx["inputs_fingerprint"], fp("interpretation")] + ([a] if a not in (None, "16:9") else [])
                               + ([band] if band else []))
        if stage == "montage":
            keys = ("fps", "clip_seconds", "max_clips", "max_reuse_ratio", "target_shot_seconds", "min_shot_seconds",
                    "max_shot_seconds", "excerpt_seconds", "excerpt_start")
            deps = {k: b.get(k) for k in keys}
            # 0.4.0 keys count only when changed from neutral, so montages of 0.3.0 stay valid
            deps.update({k: b.get(k) for k, neutral in (("edit_intensity", "auto"), ("fill_clip_budget", False))
                         if b.get(k) not in (None, neutral)})
            if PERF.deps(b):  # 1.0.3: band share / venue / A2V (only when the band is on)
                deps["band"] = PERF.deps(b)
            if catalog:
                deps["bank_inventory"] = [
                    [c[k] for k in ("clip_id", "aspect", "status", "accepted", "venue", "vocal_mode",
                                    "duration_seconds", "framing", "instruments", "visible_musicians", "bpm")]
                    for c in sorted(catalog["clips"], key=lambda c: c["clip_id"])
                ]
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
                if st == "bible":
                    from src import logging_hub as LH
                    ch = self.concept_choice()
                    LH.log("director", "INFO", f"Koncepcja dla etapów P3 (Visual Bible → historia → plan ujęć → prompty): "
                                               f"{ch['id']} (indeks {ch['index']}) „{ch['title_pl']}” — {ch['label_pl']}, "
                                               f"dosłowność={ch['target_literal_pct']}%, tryb={ch['mode']}")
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
        ch = _concept_index(self.settings.get("chosen_concept"))
        if self.settings.get("concept_mode") == "manual":
            # 1.0.17: a manual choice is a literalism SLOT (C1 = dosłowny, C2 = 50 %, C3 = artystyczny) — new concepts
            # keep the user's slot; it is never replaced by the automatic choice
            self.settings["chosen_concept"] = ch if ch is not None and ch < len(r["concepts"]) else None
        elif ch is None or ch not in keep:
            self.settings["chosen_concept"] = self._auto_concept(r["concepts"])
        self._finish("concepts", r, self._calls_since(n0), t0)

    def _auto_concept(self, items=None):
        items = items or self.out("concepts")["concepts"]
        rank = {"low": 0, "medium": 1, "high": 2}
        return min(range(len(items)), key=lambda i: (rank.get(items[i].get("generation_difficulty"), 1), i))

    def concept(self):
        c = self.out("concepts")
        i = _concept_index(self.settings.get("chosen_concept"))
        if c is None or i is None or not 0 <= i < len(c.get("concepts") or []):
            return None
        return c["concepts"][i]

    def concept_choice(self) -> dict:
        """1.0.17: the active concept as one record (index 0 is a valid choice, never 'no choice')."""
        from src.director import literalism as LIT
        i = _concept_index(self.settings.get("chosen_concept"))
        c = self.concept()
        rec = {"index": i, "id": None, "title_pl": None, "mode": self.settings.get("concept_mode") or "auto",
               "literalism_mode": None, "target_literal_pct": None, "label_pl": None}
        if c is not None:
            has_text = bool(((self.ctx or {}).get("lyrics") or {}).get("has_text", True))
            spec = LIT.concept_spec(c, {"lyrics": {"has_text": has_text}}, index=i)
            rec.update(id=c.get("id") or f"C{i + 1}", title_pl=c.get("title_pl"), literalism_mode=spec.get("mode"),
                       target_literal_pct=spec.get("target_pct"), label_pl=spec.get("numbered_label_pl") or spec.get("label_pl"))
        return rec

    def _locked_items(self, group, data):
        keep = set(self._locked(group)) | set(self._approved(group))
        return [x for x in (data or {}).get(group) or [] if x.get("id") in keep]

    def _stage_bible(self, nonce=None):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        prev = (self.out("bible") or {}).get("data")
        locked = {g: self._locked_items(g, prev) for g in ("characters", "locations", "props")}
        r = ST.bible(self.llm, self.ctx, self._user(), self.out("interpretation"), self.concept(), self.settings["budget"],
                     locked=locked, nonce=nonce)
        if PERF.enabled(self.settings["budget"]):  # 1.0.3: musicians, concert stage and studio
            r["data"], r["band_validation"] = self._band_bible(r["data"], nonce)
        self._finish("bible", r, self._calls_since(n0), t0)

    # ----------------------------------------------------------- 1.0.3 band
    def analysis(self):
        try:
            return json.loads(self.analysis_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def band_profile(self):
        return PERF.music_profile(self.analysis(), self.ctx, self.settings.get("directions") or "")

    def _band_bible(self, bible_data, nonce=None):
        """Line-up from the music; the LLM describes the musicians, stage and studio in the video's aesthetics.
        Invalid LLM items fall back to deterministic descriptions (never an empty band). 1.0.5: the band is described
        without the story's characters and places, then every definition is checked (role, instrument, visibility,
        purpose of the venue, no copy of a story character / location) and only a faulty one is regenerated."""
        story_only = _story_only(bible_data)
        catalog = self.ctx.get("clip_bank")
        if catalog and (catalog["band"] or catalog["explicit"]):
            return CB_INT.band_bible(story_only, catalog), {"errors": [], "fallback_items": []}
        prof = self.band_profile()
        lineup = PERF.lineup(prof)
        style = _band_style_text(story_only)
        members = [PERF.fallback_member(m, i, style) for i, m in enumerate(lineup)]
        venues = PERF.fallback_venues(style)
        meta = {"lineup": [{k: m[k] for k in ("id", "role", "role_pl", "instrument_en", "sings")} for m in lineup],
                "music_profile": {k: prof[k] for k in ("genre_text", "instrumentation_text", "vocals_text", "has_vocals",
                                                       "electronic", "solo_genre", "rock", "instruments", "solos")},
                "performance_lighting_en": None, "performance_style_en": None, "source": "deterministic"}
        val = {"errors": [], "fallback_items": []}
        try:
            got = ST.band(self.llm, self.ctx, self._user(), self.concept(), story_only, lineup, self.settings["budget"], nonce=nonce)
            members, venues, extra, val = PERF.merge_llm(members, venues, got)
            meta.update(extra)
            meta["source"] = "llm" if not val["fallback_items"] else "llm+deterministic"
        except Exception as e:  # noqa: BLE001 — the band never blocks the scenario
            val["errors"].append(f"opis zespołu przez model: {e}"[:300])
        data = PERF.merge_band(story_only, members, venues, meta)
        data, fix = self._fix_band(data, lineup, style, nonce)
        val.update(fix)
        return data, val

    def _fix_band(self, data, lineup, style, nonce=None, rounds=2):
        """1.0.5: check the band definitions; regenerate ONLY the faulty ones (≤ ``rounds`` model attempts each), then
        fall back to the deterministic description for what is still wrong. Story items are never touched."""
        from src.director import bandcheck as BC
        problems = BC.check_definitions(data)
        log = {"check_before": BC.flat(problems), "regenerated": [], "fallback_after_check": []}
        lineup_by_id = {m["id"]: (i, m) for i, m in enumerate(lineup)}
        for rnd in range(rounds):
            todo = {k: v for k, v in problems.items() if k != "band" and not k.startswith("INSTR_")}
            if not todo:
                break
            for item_id, errs in todo.items():
                item, kind = _band_item(data, item_id)
                if item is None:
                    continue
                if self.cancelled():
                    raise InterruptedError("Generowanie anulowane.")
                self.on_progress("bible", 0.5, f"Poprawa definicji zespołu {item_id}")
                got = ST.band_item(self.llm, self.ctx, self.concept(), data, item, kind, errs,
                                   nonce=(f"{nonce or ''}fix{rnd}" if (nonce or rnd) else None))
                if not got:
                    continue
                if kind == "member":
                    new, _, _, v = PERF.merge_llm([item], [], {"members": [{**got, "role": item.get("band_role")}]})
                    if not v["fallback_items"]:
                        data = _replace_item(data, "characters", new[0])
                else:
                    key = "concert_stage" if kind == "concert" else "studio"
                    _, new, _, v = PERF.merge_llm([], [item], {key: got})
                    if not v["fallback_items"]:
                        data = _replace_item(data, "locations", new[0])
                log["regenerated"].append({"id": item_id, "round": rnd + 1, "errors": errs})
            data = PERF.merge_band(_story_only(data), PERF.band_members(data), _venues(data), data.get("band") or {})
            problems = BC.check_definitions(data)
        todo = {k: v for k, v in problems.items() if k != "band" and not k.startswith("INSTR_")}
        if todo:  # still wrong after the model: deterministic definitions (always valid)
            members, venues = PERF.band_members(data), _venues(data)
            fb_venues = {v["performance_venue"]: v for v in PERF.fallback_venues(style)}
            for item_id in todo:
                item, kind = _band_item(data, item_id)
                if kind == "member" and item_id in lineup_by_id:
                    i, m = lineup_by_id[item_id]
                    members = [PERF.fallback_member(m, i, style) if x["id"] == item_id else x for x in members]
                elif kind in ("concert", "studio"):
                    venues = [{**fb_venues[kind], "id": x["id"]} if x["id"] == item_id else x for x in venues]
                log["fallback_after_check"].append(item_id)
            meta = dict(data.get("band") or {})
            if log["fallback_after_check"]:
                meta["source"] = "llm+deterministic"
            data = PERF.merge_band(_story_only(data), members, venues, meta)
            problems = BC.check_definitions(data)
        log["check_after"] = BC.flat(problems)
        return data, log

    # ----------------------------------------------------------- 1.0.5 band repair of an existing scenario
    def repair_band(self, only_invalid=False, nonce=None):
        """Regenerate only the band part of the Visual Bible (musicians, concert stage, studio, instruments) and what
        depends on it: the band takes of the montage (story shots, cuts and story clips stay exactly as they are) and the
        band clip prompts (story prompts stay). Analysis (P1/P2), interpretation, concepts and story are not repeated.
        ``only_invalid``: regenerate only the definitions that fail the check (nothing when all are valid)."""
        from src.director import bandcheck as BC
        self._guard_accepted()
        if self.ctx is None:
            self.load_context()
        if not PERF.enabled(self.settings["budget"]):
            raise ValueError("Udział zespołu wynosi 0 % — nie ma zespołu do poprawy.")
        status = self.status()
        missing = [s for s in ("bible", "story", "montage", "shot_plan", "prompts") if status[s]["status"] != "done"]
        if missing:
            raise ValueError("Najpierw wygeneruj cały scenariusz (niegotowe etapy: " + ", ".join(STAGES_PL[s] for s in missing) + ").")
        t0 = time.perf_counter()
        n0 = len(self.llm.calls)
        r = self.out("bible")
        old = r["data"]
        before = BC.check_definitions(old)
        lineup = PERF.lineup(self.band_profile())
        old_roles = [m.get("band_role") for m in PERF.band_members(old)]
        if only_invalid and not before:
            return {"changed": False, "mode": "only_invalid", "check_before": [], "check_after": []}
        full = (not only_invalid) or "band" in before or old_roles != [m["role"] for m in lineup]
        self.on_progress("bible", 0.1, "Zespół: nowe definicje muzyków, sceny i studia" if full else "Zespół: poprawa błędnych definicji")
        if full:
            data, val = self._band_bible(_story_only(old), nonce=nonce or _nonce())
        else:
            data, fix = self._fix_band(old, lineup, _band_style_text(old), nonce=nonce or _nonce())
            val = {**(r.get("band_validation") or {}), **fix}
        rep = {"at": now(), "mode": "full" if full else "only_invalid", "check_before": BC.flat(before),
               "check_after": BC.flat(BC.check_definitions(data)), "lineup_before": old_roles,
               "lineup_after": [m.get("band_role") for m in PERF.band_members(data)],
               "story_fingerprint": fingerprint(_story_only(old)) == fingerprint(_story_only(data))}
        r["data"] = data
        r["band_validation"] = val
        r.setdefault("band_repairs", []).append(rep)
        self._write("bible", r)
        self._mark_output_changed("bible", r, keep_downstream=True)
        # dependents: the band takes of the montage and the band prompts — nothing of the story
        self.on_progress("montage", 0.0, "Zespół: ujęcia występu w montażu")
        m_old = self.out("montage")
        m = self._rebuild_band_takes(m_old, data)
        self._write("montage", m)
        self._mark_output_changed("montage", m, keep_downstream=True)
        self.on_progress("prompts", 0.0, "Zespół: prompty ujęć występu")
        pr = self.out("prompts") or {"clips": {}}
        keep = set(self._locked("clips")) | set(self._approved("clips"))
        kinds = {c["id"]: c.get("shot_kind") or "narrative" for c in m["clips"]}
        old_perf = {c["id"] for c in m_old.get("clips") or [] if (c.get("shot_kind") or "narrative") != "narrative"}
        new_perf = {cid for cid, k in kinds.items() if k != "narrative"}
        pval = pr.setdefault("validation", {"errors": {}, "warnings": {}, "retries": 0})
        for cid in list(pr["clips"]):  # prompts of band clips that no longer exist (earlier versions keep them)
            if cid in old_perf and cid not in new_perf and cid not in keep:
                pr["clips"].pop(cid)
                pval.get("errors", {}).pop(cid, None)
                pval.get("warnings", {}).pop(cid, None)
        perf = [c for c in m["clips"] if kinds[c["id"]] != "narrative" and c["id"] not in keep]
        rp = ST.performance_prompts(self.llm, self.ctx, self.concept(), data, perf)
        for cid in [c["id"] for c in perf]:
            pval.get("errors", {}).pop(cid, None)
            pval.get("warnings", {}).pop(cid, None)
        pr["clips"].update(rp["clips"])
        pr["validation"].setdefault("errors", {}).update(rp["validation"]["errors"])
        pr["validation"].setdefault("warnings", {}).update(rp["validation"]["warnings"])
        pr["performance_prompt_sources"] = rp["sources"]
        pr["signatures"] = PERF.signatures(m["clips"])
        pr["basis"] = {k: (self.state["stages"].get(k) or {}).get("output_fp") for k in ("story", "bible")}
        for cid in [c["id"] for c in perf]:
            self.state["item_flags"].pop(cid, None)
        self._write("prompts", pr)
        self._mark_output_changed("prompts", pr, keep_downstream=True)
        cons = self.out("consistency") or {}
        cons["validation"] = self.validate_all()
        cons["band_repair_at"] = now()
        self._write("consistency", cons)
        self._mark_output_changed("consistency", cons, keep_downstream=True)
        rep.update({"band_clips": sorted(c["id"] for c in perf), "previous_band_clips": sorted(old_perf),
                    "story_clips_unchanged": _story_part(m_old) == _story_part(m), "llm": self._calls_since(n0),
                    "seconds": round(time.perf_counter() - t0, 1), "validation_errors": cons["validation"]["errors"]})
        self.state["history"].append({"stage": "bible", "at": now(), "event": "band_repair", "mode": rep["mode"]})
        self.save()
        return rep

    def _rebuild_band_takes(self, m, bible_d):
        """Performance clips of the existing montage for the (new) band: same shots, same shot kinds and cuts, same
        number of band clips; framings / musicians / angles follow the new line-up. Story clips keep their ids."""
        m = copy.deepcopy(m)
        b = self.settings["budget"]
        st = PERF.settings_of(b)
        fps, clip_s = int(m["fps"]), float(b["clip_seconds"])
        narr = [c for c in m["clips"] if (c.get("shot_kind") or "narrative") == "narrative"]
        perf_old = [c for c in m["clips"] if (c.get("shot_kind") or "narrative") != "narrative"]
        pb = ((m.get("performance") or {}).get("budget") or {}).get("performance") or len(perf_old)
        prof = self.band_profile()
        self.ctx["_band_solos"] = prof.get("solos") or []
        try:
            pclips, pinfo, pconf = PERF.allocate_performance(m["shots"], pb, clip_s, fps, self.ctx, PERF.band_members(bible_d),
                                                             st, id_of=lambda i: f"PERF_{i + 1:03d}")
        finally:
            self.ctx.pop("_band_solos", None)
        clips = narr + pclips
        prev = [dict(c) for c in m["clips"]]
        mapping = PERF.stable_ids(clips, m["shots"], prev)
        m["clips"] = clips
        perf = m.setdefault("performance", {})
        perf["allocation"] = pinfo
        perf["reused_clip_ids"] = sorted(set(mapping.values()) & {c["id"] for c in prev})
        perf["lineup"] = (bible_d.get("band") or {}).get("lineup")
        m["conflicts"] = [c for c in m.get("conflicts") or [] if c.get("kind") not in ("no_clip_budget_for_band",)] + pconf
        m["timeline_errors"] = P.validate_timeline(m["shots"], m["clips"], fps, *m["range_frames"])
        m["band_repair"] = {"at": now(), "band_clips": len(pclips)}
        return m

    def _stage_story(self, nonce=None):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        prev = (self.out("story") or {}).get("data")
        locked = [s for s in (prev or {}).get("scenes") or [] if s["id"] in set(self._locked("scenes")) | set(self._approved("scenes"))]
        band = None
        if PERF.enabled(self.settings["budget"]):
            st = PERF.settings_of(self.settings["budget"])
            band = {"members": PERF.band_members(self.out("bible")["data"]), "venue": st["band_venue"]}
            catalog = self.ctx.get("clip_bank")
            if catalog:
                band["bank_name"] = (catalog["band"] or {}).get("name") or catalog["requested"]
                band["bank_clips"] = [
                    {k: c[k] for k in ("clip_id", "venue", "framing", "instruments", "vocal_mode", "duration_seconds")}
                    for c in catalog["clips"] if c["aspect"] == catalog["aspect"] and c["accepted"]
                    and c["status"] == "accepted" and c["vocal_mode"] == "no_vocals"
                    and Path(c["file_path"]).is_file()
                ]
        r = ST.story(self.llm, self.ctx, self._user(), self.out("interpretation"), self.concept(), self.out("bible")["data"],
                     locked_scenes=locked, nonce=nonce, band=band)
        # 1.0.2: scenes that do not cover the music segments make an unusable scenario (no shots, no clips):
        # the stage ends with an error, so the next run repeats only this stage (earlier stages stay cached)
        scenes = (r.get("data") or {}).get("scenes") or []
        broken = [e for e in (r.get("validation") or {}).get("errors") or []
                  if ".segment_ids:" in e or e.startswith("segmenty bez sceny") or "kolejności segmentów" in e]
        if not scenes or broken:
            self._write("story", r)
            raise ValueError("Scenariusz niekompletny: sceny nie obejmują segmentów muzyki ("
                             + ("; ".join(broken[:3]) if broken else "brak scen") + "). Ponów generowanie — powtórzony "
                             "zostanie tylko etap scen.")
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
        for s in shots:  # lines are needed by the band weights; recomputed identically below
            s["lines"] = [l["id"] for l in self.ctx["lines"] if l["start"] is not None and s["start"] - 1e-6 <= l["start"] < s["end"]]
        prev = self.out("montage") or {}
        prev_band = any((c.get("shot_kind") or "narrative") != "narrative" for c in prev.get("clips") or [])
        perf_info = None
        if PERF.enabled(b) or prev_band or self.ctx.get("clip_bank"):
            clips, cinfo, conflicts, perf_info = self._montage_with_band(sf, shots, fps, b, scenes, prev)
        else:
            clips, cinfo, conflicts = P.allocate_clips(sf, shots, fps, b)
        f0, f1 = round(t_range[0] * fps), round(t_range[1] * fps)
        errs = P.validate_timeline(shots, clips, fps, f0, f1)
        bible_d = self.out("bible")["data"]
        new_clips = sum(c.get("consumes_ai_budget", True) for c in clips)
        est, warns = B.estimate(b, new_clips, len(shots), len(bible_d.get("characters") or []),
                                len(bible_d.get("locations") or []), len(sf), t_range[1] - t_range[0])
        if new_clips > int(b["max_clips"]):
            conflicts.append({"kind": "clips_over_budget", "message_pl": f"{new_clips} klipów AI > budżet {b['max_clips']}"})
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
                "statistics": P.cut_statistics(shots, fps), **({"performance": perf_info} if perf_info else {})}

    def _montage_with_band(self, sf, shots, fps, b, story_scenes, prev):
        """1.0.3: shot kinds by screen time, one clip budget for story + band, stable clip ids (material reuse)."""
        st = PERF.settings_of(b)
        clip_s = float(b["clip_seconds"])
        clip_f = round(clip_s * fps)
        by_id = {s["id"]: s for s in story_scenes}
        kstats = PERF.assign_kinds(shots, self.ctx, st, by_id)
        narr = [s for s in shots if s["shot_kind"] == "narrative"]
        n_perf_need = len(PERF.perf_windows(shots, clip_f))
        need_n = {}
        for s in narr:
            need_n[s["scene_id"]] = need_n.get(s["scene_id"], 0) + s["duration_frames"]
        n_narr_need = sum(max(1, math.ceil(v / clip_f)) for v in need_n.values())
        nb, pb = PERF.split_budget(int(b["max_clips"]), n_narr_need, n_perf_need, st["band_share"])
        clips, cinfo, conflicts = (P.allocate_clips(sf, narr, fps, {**b, "max_clips": max(1, nb)}) if narr else ([], {}, []))
        for c in clips:
            c["shot_kind"] = "narrative"
        bible_d = (self.out("bible") or {}).get("data") or {}
        members = PERF.band_members(bible_d)
        prof = self.band_profile()
        self.ctx["_band_solos"] = prof.get("solos") or []
        pclips, pinfo, pconf = PERF.allocate_performance(shots, pb, clip_s, fps, self.ctx, members, st,
                                                         id_of=lambda i: f"PERF_{i + 1:03d}")
        self.ctx.pop("_band_solos", None)
        self.ctx["project_band_members"] = members  # 1.0.14: fallback for a bank band without references
        bank_info = CB_INT.apply_bank_to_performance(pclips, shots, self.ctx, b, catalog=self.ctx.get("clip_bank"))
        conflicts += pconf
        clips = clips + pclips
        prev_clips = [dict(c) for c in prev.get("clips") or []]
        mapping = PERF.stable_ids(clips, shots, prev_clips)
        kept = sorted(set(mapping.values()) & {c["id"] for c in prev_clips})
        ai_clips_used = sum(c.get("consumes_ai_budget", True) for c in clips)
        if ai_clips_used > int(b["max_clips"]):
            conflicts.append({"kind": "band_clips_over_budget", "message_pl": f"{ai_clips_used} klipów AI > budżet {b['max_clips']}"})
        ls_info = pinfo.get("lipsync") or {}
        if st.get("lipsync_enabled"):
            ls_note = (f"Synchronizacja ust aktywna ({'MuseTalk 1.5, eksperymentalnie' if st.get('lipsync_engine') == 'musetalk_exp' else 'LTX-2.5 A2V'}): "
                       f"zaplanowano {ls_info.get('lipsync_clips_count', 0)} klipów wokalnych "
                       f"({ls_info.get('planned_singing_seconds', 0.0):.1f} s śpiewu z {ls_info.get('band_vocal_seconds', 0.0):.1f} s aktywnego wokalu zespołu).")
            if ls_info.get("zero_reason_pl"):
                ls_note += " Uwaga: " + ls_info["zero_reason_pl"]
        elif not st.get("band_lipsync_confirmed"):
            ls_note = ("Synchronizacja ust wyłączona — zamiast frontalnych zbliżeń śpiewającego wokalisty "
                       "używane są ujęcia instrumentalne, z profilu, sylwetki i plany ogólne.")
        else:
            ls_note = "Synchronizacja ust oznaczona przez użytkownika jako potwierdzona."
        info = {"settings": st, "stats": kstats, "allocation": pinfo, "clip_bank": bank_info,
                "budget": {"max_clips": int(b["max_clips"]), "narrative": nb, "performance": pb,
                           "narrative_needed": n_narr_need, "performance_takes": n_perf_need,
                           "used": len(clips), "ai_used": ai_clips_used, "from_bank": bank_info.get("matched", 0)},
                "reused_clip_ids": kept, "previous_clip_signatures": PERF.signatures(prev_clips),
                "lineup": (bible_d.get("band") or {}).get("lineup"),
                "lipsync_note_pl": ls_note}
        return clips, cinfo, conflicts, info

    def reselect_bank(self, replacement=None, only_missing=False, prefer_reuse=False):
        """Reassign performance material in the current plan without calling the LLM.

        1.0.9 ``only_missing``: clips that already use bank footage keep it; only the unresolved band shots are
        matched again (``prefer_reuse``: reuse compatible footage of the same band before generating anything)."""
        self.load_context()
        montage = self.out("montage")
        bible = self.out("bible")
        prompts = self.out("prompts")
        if not (montage and bible and prompts and self.out("consistency")):
            raise ValueError("Najpierw ukończ scenariusz.")
        catalog = self.ctx.get("clip_bank")
        source_band = (bible["data"].get("band") or {}).get("bank_band_id")
        perf = [c for c in montage["clips"] if (c.get("shot_kind") or "narrative") != "narrative"]
        previous = {c["id"]: c.get("bank_clip_id") for c in perf}
        if replacement:
            cid, wanted = replacement
            clip = next((c for c in perf if c["id"] == cid and c.get("bank_clip_id")), None)
            uses = [s for s in montage["shots"] if s.get("clip_id") == cid]
            if not clip or not catalog or wanted not in {r["clip_id"] for r in CB_INT.alternatives(clip, catalog, uses, self.ctx)}:
                raise ValueError("Wybrany klip nie pasuje do ujęcia.")
            previous[cid] = wanted
        locked = {c["id"]: c["bank_clip_id"] for c in perf if c.get("bank_clip_id")} if only_missing else None
        info = CB_INT.apply_bank_to_performance(perf, montage["shots"], self.ctx, self.settings["budget"],
                                               catalog=catalog, replacements=previous if replacement else None,
                                               locked=locked, prefer_reuse=prefer_reuse)
        if replacement and clip.get("bank_clip_id") != wanted:
            raise ValueError("Wybrany klip nie mieści się w limicie udziału banku.")
        if catalog and (catalog["band"] or catalog["explicit"]):
            bible["data"] = CB_INT.band_bible(bible["data"], catalog)
            band = bible["data"]["band"]
            members = PERF.band_members(bible["data"])
            target_band = band.get("bank_band_id")
            member_ids_known = {m["id"] for m in members}
            for c in perf:
                # 1.0.9 + 1.0.13: a shot planned while the band had no musicians (or synthetic vocalist placeholder)
                # gets the musicians defined by its newly added references
                needs_singer_bind = (
                    c.get("lipsync_required")
                    and members
                    and not (set(c.get("member_ids") or []) & member_ids_known)
                )
                gains_members = (
                    (members and not c.get("member_ids") and c.get("consumes_ai_budget", True)
                     and c.get("material") != "bank_unavailable")
                    or (needs_singer_bind and c.get("material") != "bank_unavailable")
                )
                if source_band != target_band or gains_members:
                    if c.get("lipsync_required"):
                        want_g = c.get("vocalist_gender")
                        singers = [m for m in members if m.get("sings") and (not want_g or want_g == "uncertain" or m.get("gender") == want_g)]
                        if not singers:
                            singers = [m for m in members if m.get("sings")]
                        if singers:
                            c["member_ids"] = [singers[0]["id"]]
                            c["vocalist_id"] = singers[0]["id"]
                    else:
                        c["member_ids"] = [m["id"] for m in members if not c.get("audio_binding") or m.get("sings")]
                        if c.get("framing") != "vocalist_profile" and not c.get("audio_binding"):
                            c["framing"] = "full_band" if members else "gear_detail"
                had_prompt = bool((prompts["clips"].get(c["id"]) or {}).get("image_prompt_en"))
                if (source_band != target_band or gains_members or previous.get(c["id"])
                        or c.get("consumes_ai_budget") is False
                        or (c.get("consumes_ai_budget", True) and not had_prompt)):
                    prompts["clips"][c["id"]] = self.performance_prompt(c, bible["data"])
            self._write("bible", bible)
            self._mark_output_changed("bible", bible, keep_downstream=True)
            self.state["stages"]["bible"]["deps_fp"] = self._deps("bible")
            montage.setdefault("performance", {})["lineup"] = band["lineup"]
        for c in perf:
            if previous.get(c["id"]) and c.get("consumes_ai_budget", True):
                prompts["clips"][c["id"]] = self.performance_prompt(c, bible["data"])
        performance = montage.setdefault("performance", {})
        performance.update(clip_bank=info, settings=PERF.settings_of(self.settings["budget"]))
        performance.setdefault("budget", {}).update(from_bank=info["matched"],
                                                     ai_used=sum(c.get("consumes_ai_budget", True) for c in montage["clips"]))
        for stage, data in (("montage", montage), ("prompts", prompts)):
            self._write(stage, data)
            self._mark_output_changed(stage, data, keep_downstream=True)
            self.state["stages"][stage]["deps_fp"] = self._deps(stage)
        self.save()
        return info

    @staticmethod
    def performance_prompt(clip, bible):
        if clip.get("consumes_ai_budget", True):
            return PERF.template_prompt(clip, bible)
        origin = "BANK — Google Flow" if clip.get("bank_origin") == "Veo" else "BANK"
        return {"clip_id": clip["id"], "description_pl": origin if clip.get("bank_clip_id") else clip["bank_blocked_pl"]}

    def _stage_shot_plan(self):
        from src.director import literalism as LIT
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        m = self.out("montage")
        story_d = self.out("story")["data"]
        scenes = {s["id"]: s for s in story_d["scenes"]}
        res = {"scenes": {}, "validation": {}}
        ids = [s["id"] for s in m["scenes"]]
        for k, sid in enumerate(ids):
            if self.cancelled():
                raise InterruptedError("Generowanie anulowane.")
            self.on_progress("shot_plan", k / max(1, len(ids)), f"Plan ujęć {sid}")
            r = ST.shot_plan(self.llm, self.ctx, self.concept(), self.out("bible")["data"], scenes[sid], m["shots"],
                             [c for c in m["clips"] if (c.get("shot_kind") or "narrative") == "narrative"])
            res["scenes"][sid] = r["data"]
            res["validation"][sid] = r["validation"]
        # 1.0.14: Populate per-shot/clip literalism metadata and synchronize timeline annotations before Stage 6 prompts
        lit_rep, chron_w = LIT.enrich_and_audit(self.ctx, self.concept(), story_d, m, res)
        res["literalism"] = lit_rep
        if chron_w:
            res["validation"]["chronology_warnings"] = chron_w
        self._write("montage", m)
        self._mark_output_changed("montage", m, keep_downstream=True)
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
        # 1.0.3: band mode — performance clips get their own prompts; a narrative clip whose signature (scene, position)
        # and basis (story + bible) did not change keeps its prompt, so its generated images / videos stay valid
        band_mode = bool(m.get("performance"))
        carry = set()
        if band_mode:
            sigs = PERF.signatures(m["clips"])
            basis = {k: (self.state["stages"].get(k) or {}).get("output_fp") for k in ("story", "bible")}
            prev_sigs = prev.get("signatures") or {}
            if prev.get("basis") == basis:
                carry = {cid for cid, sg in sigs.items() if cid in prev["clips"] and prev_sigs.get(cid) == sg}
            res["signatures"], res["basis"] = sigs, basis
            res["carried_over"] = sorted(carry)
        perf = [c for c in m["clips"] if (c.get("shot_kind") or "narrative") != "narrative"]
        sids = [s["id"] for s in m["scenes"]]
        for k, sid in enumerate(sids):
            if self.cancelled():
                raise InterruptedError("Generowanie anulowane.")
            self.on_progress("prompts", k / max(1, len(sids)), f"Prompty {sid}")
            own = [c for c in m["clips"] if c["scene_id"] == sid and c["id"] not in keep
                   and (c.get("shot_kind") or "narrative") == "narrative"]
            for c in m["clips"]:
                if c["scene_id"] == sid and c["id"] in keep and c["id"] in prev["clips"]:
                    res["clips"][c["id"]] = prev["clips"][c["id"]]
            for c in [c for c in own if c["id"] in carry]:
                res["clips"][c["id"]] = prev["clips"][c["id"]]
            own = [c for c in own if c["id"] not in carry]
            if not own:
                continue
            r = ST.clip_prompts(self.llm, self.ctx, self.concept(), self.out("bible")["data"], scenes[sid], self._plan_for(sid), own)
            res["clips"].update(r["clips"])
            res["validation"]["errors"].update(r["validation"]["errors"])
            res["validation"]["warnings"].update(r["validation"]["warnings"])
            res["validation"]["retries"] += r["validation"]["retries"]
        if perf:
            self.on_progress("prompts", 0.95, "Prompty ujęć zespołu")
            todo = []
            for c in perf:
                if not c.get("consumes_ai_budget", True):
                    res["clips"][c["id"]] = self.performance_prompt(c, self.out("bible")["data"])
                elif c["id"] in prev["clips"] and prev["clips"][c["id"]].get("image_prompt_en") and (c["id"] in keep or c["id"] in carry):
                    res["clips"][c["id"]] = prev["clips"][c["id"]]
                else:
                    todo.append(c)
            r = ST.performance_prompts(self.llm, self.ctx, self.concept(), self.out("bible")["data"], todo)
            res["clips"].update(r["clips"])
            res["validation"]["errors"].update(r["validation"]["errors"])
            res["validation"]["warnings"].update(r["validation"]["warnings"])
            res["validation"]["retries"] += r["validation"]["retries"]
            res["performance_prompt_sources"] = r["sources"]
        for cid in list(self.state["item_flags"]):
            if cid in res["clips"] and cid not in keep:
                self.state["item_flags"].pop(cid, None)
        self._finish("prompts", res, self._calls_since(n0), t0)

    def _stage_consistency(self):
        t0, n0 = time.perf_counter(), len(self.llm.calls)
        pr = self.out("prompts")
        bible_d = self.out("bible")["data"]
        issues = ST.consistency(self.llm, bible_d, {cid: p for cid, p in pr["clips"].items() if p.get("image_prompt_en")})
        fixed = []
        m = self.out("montage")
        scenes = {s["id"]: s for s in self.out("story")["data"]["scenes"]}
        keep = set(self._locked("clips")) | set(self._approved("clips"))
        high = {}
        perf_ids = {c["id"] for c in (self.out("montage") or {}).get("clips") or [] if (c.get("shot_kind") or "narrative") != "narrative"}
        for it in issues:
            if it.get("severity") == "high" and it["clip_id"] not in keep and it["clip_id"] not in perf_ids:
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
        # 1.0.14: Re-enrich literalism metadata using finalized Stage 6 clip descriptions without mutating band/Lip-Sync
        from src.director import literalism as LIT
        lit_rep, chron_w = LIT.enrich_and_audit(
            self.ctx, self.concept(), self.out("story")["data"], m, self.out("shot_plan"), prompts_data=pr
        )
        self._write("montage", m)
        self._mark_output_changed("montage", m, keep_downstream=True)
        self._finish("consistency", {"llm_issues": issues, "regenerated_after_review": fixed, "validation": det,
                                     "literalism": lit_rep, "chronology_warnings": chron_w},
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
        from src.director import bandcheck as BC  # 1.0.5: band defined independently of the story, checked per item
        if (bible_d.get("band") or {}).get("source") != "clip_bank":
            out["errors"] += [f"zespół: {x}" for x in BC.flat(BC.check_definitions(bible_d))]
        out["errors"] += [f"story: {x}" for x in V.story_structure(story_d.get("scenes") or [], self.ctx)]
        for s in scenes.values():
            out["errors"] += [f"story: {x}" for x in V.scene(s, self.ctx, bible_d)]
        out["warnings"] += [f"story: {x}" for x in ((self.out("story") or {}).get("validation") or {}).get("warnings") or []]
        if m:
            out["errors"] += [f"timeline: {x}" for x in m.get("timeline_errors") or []]
            out["errors"] += [f"timeline: {x}" for x in P.validate_timeline(m["shots"], m["clips"], m["fps"], *m["range_frames"])]
            for c in m["clips"]:
                if not c.get("consumes_ai_budget", True):
                    continue
                p = pr["clips"].get(c["id"])
                if p is None:
                    out["errors"].append(f"prompts: brak promptu dla {c['id']}")
                    continue
                narrative = (c.get("shot_kind") or "narrative") == "narrative"
                e, w = V.clip_prompt(p, scenes.get(c["scene_id"]) if narrative else None, bible_d)
                e += BC.check_prompt({**p, "clip_id": p.get("clip_id") or c["id"]}, bible_d, c.get("shot_kind") or "narrative")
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

    def choose_concept(self, idx, mode="manual"):
        """1.0.17: the user's choice wins over the automatic one: ``chosen_concept`` and ``concept_mode`` are written in
        ONE atomic save of state.json (tmp + replace). Index 0 (C1 „Dosłowny — 100%”) is a valid choice."""
        self._guard_accepted()
        i = _concept_index(idx)
        items = (self.out("concepts") or {}).get("concepts") or []
        if i is None or (items and not 0 <= i < len(items)):
            raise ValueError(f"Nieprawidłowy indeks koncepcji: {idx!r} (dostępne: 0–{max(len(items) - 1, 0)}).")
        prev = (self.settings.get("chosen_concept"), self.settings.get("concept_mode"))
        self.settings["chosen_concept"] = i
        self.settings["concept_mode"] = mode
        ch = self.concept_choice()
        self.state["history"].append({"stage": "concepts", "at": now(), "event": "concept_chosen", "index": i,
                                      "concept_id": ch["id"], "mode": mode, "literalism_mode": ch["literalism_mode"],
                                      "target_literal_pct": ch["target_literal_pct"], "previous": list(prev)})
        self.save()
        from src import logging_hub as LH
        LH.log("director", "INFO", f"Wybrana koncepcja: {ch['id']} (indeks {i}) „{ch['title_pl']}” — {ch['label_pl']}, "
                                   f"tryb={mode} (poprzednio: indeks {prev[0]}, tryb={prev[1]})")
        return ch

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


# ----------------------------------------------------------- 1.0.5 band helpers
def _story_only(bible_data):
    """The Visual Bible without its band part (musicians, performance venues, band metadata)."""
    b = dict(bible_data or {})
    b["characters"] = [c for c in b.get("characters") or [] if not c.get("performer")]
    b["locations"] = [l for l in b.get("locations") or [] if not l.get("performance_venue")]
    b.pop("band", None)
    return b


def _band_style_text(bible_data):
    return " ".join(x for x in ((bible_data or {}).get("lens_and_texture_en"), (bible_data or {}).get("cinematography_en"))
                    if x)[:300]


def _venues(bible_data):
    return [l for l in (bible_data or {}).get("locations") or [] if l.get("performance_venue")]


def _band_item(bible_data, item_id):
    for c in PERF.band_members(bible_data):
        if c.get("id") == item_id:
            return c, "member"
    for l in _venues(bible_data):
        if l.get("id") == item_id:
            return l, l.get("performance_venue")
    return None, None


def _replace_item(bible_data, group, item):
    b = copy.deepcopy(bible_data)
    b[group] = [item if x.get("id") == item["id"] else x for x in b.get(group) or []]
    return b


def _story_part(m):
    """Story shots and clips of a montage (what a band repair must never change)."""
    m = m or {}
    narr = {c["id"] for c in m.get("clips") or [] if (c.get("shot_kind") or "narrative") == "narrative"}
    return fingerprint([[s for s in m.get("shots") or [] if (s.get("shot_kind") or "narrative") == "narrative"],
                        [c for c in m.get("clips") or [] if c["id"] in narr], m.get("scenes")])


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
