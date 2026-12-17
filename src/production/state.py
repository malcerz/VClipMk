"""Persistent production state of one project (P7 §8/§10, P7.1 §2/§3/§5).

Single source of truth stays in the existing engines (Director state, image_assets.json, video_assets.json,
final_editing_plan.json). ``projects/<p>/production/production.json`` only adds what they do not store:
user inputs of the simple flow, acceptance *gates* of the four stages (manual / automatic / draft) with the
fingerprints they were accepted at, the persistent task queue and measured stage timings.

Stage status (derived on every read, never stale):
  not_started · generating · review ("do akceptacji") · accepted · needs_update ("wymaga aktualizacji") · error
A gate never deletes downstream results: when an upstream fingerprint changes, the downstream stage is only
marked ``needs_update`` and per-item staleness tells exactly which images / clips must be refreshed.
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from src import paths

STAGES = ("scenario", "storyboard", "shots", "edit")
STAGES_PL = {"scenario": "Scenariusz", "storyboard": "Storyboard", "shots": "Ujęcia", "edit": "Montaż"}
STATUS_PL = {"not_started": "nie rozpoczęto", "generating": "generowanie", "review": "do akceptacji",
             "accepted": "zaakceptowany", "needs_update": "wymaga aktualizacji", "error": "błąd", "paused": "wstrzymano"}
ACCEPT_KINDS = ("manual", "auto", "draft")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


def _read(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_WRITE_LOCK = threading.Lock()


def atomic_write(p: Path, data):
    """Atomic JSON write, safe for the GUI thread and task threads of one process (shared lock, temp name per
    thread) and for a reader in another process holding the file for a moment (Windows refuses the replace with
    WinError 5 / 32 then — retried for up to ~5 s)."""
    paths.ensure_inside(p, "stan produkcji")
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=1)
    with _WRITE_LOCK:
        tmp = p.with_name(p.name + f".{os.getpid()}_{threading.get_ident()}.tmp")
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


DEFAULT = {
    "format": "vclipmk.production", "format_version": 1,
    "audio": None, "inputs": {"lyrics_source": None, "lyrics_text": None, "acestep_json": None, "style": "", "hints": "",
                              "video_type": "auto", "quality_profile": "standard", "budget_profile": "economy",
                              "work_mode": "semi",
                              # 1.0.1: picture format + separate AI generation / final export resolutions
                              # (None = the quality profile decides)
                              "aspect": "16:9", "gen_resolution": None, "export_resolution": None,
                              # 1.0.3: automatic regeneration of rejected material + band performance shots
                              "auto_regen_rejected": True, "band_share": 0.0, "band_venue": "concert",
                              "band_concert_ratio": 0.5, "band_a2v": False, "band_a2v_vocals": True,
                              # 1.0.13: Lip-Sync (P5.5) & ClipBank defaults
                              "lipsync_enabled": True, "lipsync_engine": "ltx_a2v",
                              "lipsync_vocal_gender": "auto", "lipsync_vocal_share": 0.40,
                              "lipsync_use_isolated_vocals": True,
                              "use_clip_bank": False, "clip_bank_band_id": "auto", "clip_bank_max_share": 0.5,
                              "clip_bank_generate_missing": True, "clip_bank_propose_save": True},
    "gates": {s: None for s in STAGES},
    "current_stage": "scenario",
    "queue": [],
    "timings": {},
    "exports": [],
    "errors": {},
    "running": None,
}


_MISSING = object()


def _txn(fn):
    """Mutator of the state: under the per-file lock, on the current (reloaded) state; its save() merges."""
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        with self._lock:
            self.reload()
            return fn(self, *a, **kw)
    return wrapper
_STATE_LOCKS: dict[str, threading.RLock] = {}
_STATE_LOCKS_GUARD = threading.Lock()


def _state_lock(file: Path) -> threading.RLock:
    """One re-entrant lock per production.json in this process (GUI thread, task threads, every ProductionState)."""
    key = os.path.normcase(str(Path(file).absolute()))
    with _STATE_LOCKS_GUARD:
        return _STATE_LOCKS.setdefault(key, threading.RLock())


def _snapshot(obj):
    for _ in range(20):  # another thread may be inserting a key this very moment
        try:
            return copy.deepcopy(obj)
        except RuntimeError:
            time.sleep(0.005)
    return copy.deepcopy(obj)


def _id_list(x):
    return isinstance(x, list) and all(isinstance(i, dict) and "id" in i for i in x)


def merge3(base, ours, theirs):
    """1.0.5: three-way merge of the production state. ``base`` = what this instance last read / wrote, ``ours`` = its
    data now, ``theirs`` = the file now. A change made here is kept, a change saved meanwhile by another thread or
    instance is kept too (dicts key by key, task lists by task id); when both changed the same value, ours wins."""
    if ours == base:
        return copy.deepcopy(theirs)
    if theirs == base or theirs == ours:
        return copy.deepcopy(ours)
    if isinstance(ours, dict) and isinstance(theirs, dict):
        b = base if isinstance(base, dict) else {}
        out = {}
        for k in list(theirs) + [k for k in ours if k not in theirs]:
            o, t, bb = ours.get(k, _MISSING), theirs.get(k, _MISSING), b.get(k, _MISSING)
            if o is _MISSING:
                if bb is not _MISSING and t == bb:
                    continue  # removed here, unchanged there
                out[k] = copy.deepcopy(t)
            elif t is _MISSING:
                if bb is not _MISSING and o == bb:
                    continue  # removed there, unchanged here
                out[k] = copy.deepcopy(o)
            else:
                out[k] = merge3(None if bb is _MISSING else bb, o, t)
        return out
    if _id_list(ours) and _id_list(theirs) and (base is None or _id_list(base)):
        bi = {x["id"]: x for x in base or []}
        oi = {x["id"]: x for x in ours}
        out = []
        for t in theirs:
            o = oi.get(t["id"], _MISSING)
            if o is _MISSING:
                if t["id"] in bi and t == bi[t["id"]]:
                    continue  # removed here
                out.append(copy.deepcopy(t))
            else:
                out.append(merge3(bi.get(t["id"]), o, t))
        tid = {t["id"] for t in theirs}
        out += [copy.deepcopy(o) for o in ours if o["id"] not in tid and o["id"] not in bi]
        return out
    return copy.deepcopy(ours)


def _assign(dst: dict, src: dict):
    """Replace the content of ``dst`` by ``src`` keeping the identity of ``dst`` and of its nested dicts (a reference such
    as ``inp = state.data['inputs']`` held by a task thread stays the live object after a reload)."""
    for k in [k for k in dst if k not in src]:
        del dst[k]
    for k, v in src.items():
        if isinstance(dst.get(k), dict) and isinstance(v, dict):
            _assign(dst[k], v)
        else:
            dst[k] = v


class ProductionState:
    """1.0.5: one safe update mechanism for the GUI thread and task threads. ``save()`` merges, under a per-file lock,
    the changes made in this instance onto the current file (three-way — never overwriting what another thread or
    instance saved meanwhile); ``reload()`` merges the file into ``data`` in place and keeps unsaved local changes;
    ``update(fn)`` / ``transaction()`` is the read-modify-write used by every mutator."""

    def __init__(self, project_dir: str | Path):
        self.pdir = Path(project_dir)
        self.file = self.pdir / "production" / "production.json"
        self._lock = _state_lock(self.file)
        with self._lock:
            self._base = None
            self.data = self._load()
            self._base = _snapshot(self.data)

    def _load(self):
        d = _read(self.file)
        if d is None and self.file.exists():  # being replaced by another thread / process: retry, never fall back
            for _ in range(50):                # to defaults (a later save would wipe the project state)
                time.sleep(0.1)
                d = _read(self.file)
                if d is not None:
                    break
            else:
                if getattr(self, "_base", None) is not None:
                    return _snapshot(self._base)  # unreadable: as last known (local changes are kept by the merge)
                raise OSError(f"Nie można odczytać stanu produkcji: {self.file}")
        return self._normalize(d)

    @staticmethod
    def _normalize(d):
        d = d or {}
        base = copy.deepcopy(DEFAULT)
        base.update({k: v for k, v in d.items() if k in base or k.startswith("x_") or k == "updated_at"})
        base["inputs"] = {**DEFAULT["inputs"], **(d.get("inputs") or {})}
        base["gates"] = {**DEFAULT["gates"], **(d.get("gates") or {})}
        return base

    def reload(self):
        """Read the file; local changes not saved yet are kept (merged) and ``data`` keeps its identity."""
        with self._lock:
            disk = self._load()
            _assign(self.data, merge3(self._base, _snapshot(self.data), disk))
            self._base = _snapshot(disk)
        return self

    def save(self):
        """Merge this instance's changes onto the current file and write it atomically (under the per-file lock)."""
        with self._lock:
            ours = _snapshot(self.data)
            ours["updated_at"] = now()
            disk = _read(self.file) if self.file.exists() else None
            merged = merge3(self._base, ours, self._normalize(disk)) if disk is not None else ours
            merged["updated_at"] = ours["updated_at"]
            atomic_write(self.file, merged)
            _assign(self.data, merged)
            self._base = _snapshot(merged)

    def transaction(self):
        """``with state.transaction() as d: d[...] = ...`` — current state in, saved on exit (re-entrant)."""
        import contextlib

        @contextlib.contextmanager
        def _tx():
            with self._lock:
                self.reload()
                yield self.data
                self.save()
        return _tx()

    def update(self, fn):
        """Atomic read-modify-write: ``fn(data)`` on the current state, then saved. Returns what ``fn`` returns."""
        with self.transaction() as d:
            return fn(d)

    # ------------------------------------------------------------------ fingerprints of stage outputs
    def director_dir(self):
        vers = self.pdir / "director" / "versions"
        if not vers.exists():
            return None
        acc = _read(self.pdir / "director" / "work" / "state.json") or {}
        accepted = (acc.get("accepted") or {}) if isinstance(acc.get("accepted"), dict) else {}
        v = accepted.get("version")
        if v and (vers / v).exists():
            return vers / v
        import re
        all_v = sorted(p for p in vers.iterdir() if p.is_dir() and re.fullmatch(r"v\d{3,}", p.name))
        return all_v[-1] if all_v else None

    def scenario_accepted_version(self):
        st = _read(self.pdir / "director" / "work" / "state.json") or {}
        a = st.get("accepted")
        return a.get("version") if isinstance(a, dict) and a.get("version") else None

    def fp_scenario(self):
        d = self.director_dir()
        if d is None:
            return None
        parts = [d.name]
        for f in ("storyboard.json", "generation_queue.json", "editing_plan.json"):
            p = d / f
            parts.append(p.stat().st_mtime_ns if p.exists() else None)
        return _h(parts)

    def images(self):
        return _read(self.pdir / "assets" / "image_assets.json")

    def videos(self):
        return _read(self.pdir / "assets" / "video_assets.json")

    def fp_storyboard(self):
        ia = self.images()
        if not ia:
            return None
        imgs = ia.get("images") or {}
        return _h({k: (imgs.get(s.get("chosen")) or {}).get("sha256") for k, s in sorted((ia.get("slots") or {}).items())})

    def fp_shots(self):
        va = self.videos()
        if not va:
            return None
        vids = va.get("videos") or {}
        return _h({k: (vids.get(c.get("chosen")) or {}).get("sha256") for k, c in sorted((va.get("clips") or {}).items())})

    def fp_edit(self):
        p = self.pdir / "editing" / "final_editing_plan.json"
        if not p.exists():
            return None
        d = _read(p) or {}
        return _h({"shots": [(s.get("id"), s.get("clip_id"), s.get("start_frame"), s.get("end_frame"), s.get("source_in_frame"))
                             for s in d.get("shots") or []], "subs": d.get("subtitles"), "color": d.get("color_grading")})

    FP = {"scenario": "fp_scenario", "storyboard": "fp_storyboard", "shots": "fp_shots", "edit": "fp_edit"}

    def fingerprint(self, stage):
        return getattr(self, self.FP[stage])()

    def upstream(self, stage):
        i = STAGES.index(stage)
        return STAGES[i - 1] if i > 0 else None

    # ------------------------------------------------------------------ 1.0.1 project format
    def aspect(self):
        from src.production import formats as FMT
        return FMT.project_aspect(self.pdir) or FMT.norm_aspect(self.data["inputs"].get("aspect"))

    def scenario_aspect(self):
        """Format the exported Director version was made for (None = no export)."""
        d = self.director_dir()
        gq = _read(d / "generation_queue.json") if d else None
        if not gq:
            return None
        return (((gq.get("config") or {}).get("budget")) or {}).get("aspect") or "16:9"

    def format_mismatch(self, stage) -> bool:
        """Output of the stage made for the other picture format (16:9 <-> 9:16). Never deletes anything: the stage
        only shows 'wymaga aktualizacji' and the items in the wrong orientation are regenerated as new versions."""
        from src.production import formats as FMT
        cur = self.aspect()
        if cur not in FMT.ASPECTS:
            return False
        if stage == "scenario":
            a = self.scenario_aspect()
            return bool(a) and a != cur
        if stage == "storyboard":
            return any(i.get("format_mismatch") for i in self.storyboard_items())
        if stage == "shots":
            return any(i.get("format_mismatch") for i in self.shot_items())
        return False

    # ------------------------------------------------------------------ per-item details
    def storyboard_items(self):
        """Clip start frames in montage order with status (generated / accepted / rejected / missing / stale)."""
        from src.production import formats as FMT
        ia = self.images() or {}
        slots, imgs = ia.get("slots") or {}, ia.get("images") or {}
        order = self.clip_order()
        materials = self.bank_materials()
        videos = self.videos() or {}
        cur_fmt = self.aspect()
        out = []
        for cid in order:
            key = f"clip:{cid}:start"
            material = materials.get(cid)
            if material:
                slot = (videos.get("clips") or {}).get(cid) or {}
                video = (videos.get("videos") or {}).get(slot.get("chosen")) or {}
                ready = bool(material.get("bank_clip_id") and video.get("bank_clip_id") == material["bank_clip_id"]
                             and video.get("thumbnail") and (self.pdir / video["thumbnail"]).is_file()
                             and video.get("path") and (self.pdir / video["path"]).is_file()
                             and FMT.aspect_of(video.get("width"), video.get("height")) == cur_fmt)
                out.append({"clip_id": cid, "slot": key, "status": "accepted" if ready else "missing",
                            "path": video.get("thumbnail") if ready else None,
                            "bank_video": video.get("path") if ready else None, "bank_clip_id": material.get("bank_clip_id"),
                            "bank_origin": material.get("bank_origin"), "bank_blocked_pl": material.get("bank_blocked_pl"),
                            "bank_material": True})
                continue
            s = slots.get(key)
            if s is None:
                out.append({"clip_id": cid, "slot": f"clip:{cid}:start", "status": "missing"})
                continue
            im = imgs.get(s.get("chosen")) or {}
            wrong = bool(im) and cur_fmt in FMT.ASPECTS and FMT.aspect_of(im.get("width"), im.get("height")) not in (None, cur_fmt)
            st = "stale" if wrong and not s.get("locked") else (
                "accepted" if s.get("accepted") else ("rejected" if s.get("status") == "rejected" else
                                                       "missing" if not im else "stale" if s.get("status") == "stale" else "review"))
            out.append({"clip_id": cid, "slot": s["key"], "status": st, "path": im.get("path"), "sha256": im.get("sha256"),
                        "format_mismatch": wrong, "width": im.get("width"), "height": im.get("height"),
                        "prompt": im.get("prompt"), "versions": s.get("versions") or [], "chosen": s.get("chosen"),
                        "locked": bool(s.get("locked")), "stale_reason_pl": s.get("stale_reason_pl")})
        return out

    def bank_materials(self):
        from src.clipbank.integrate import is_bank_material
        version = self.director_dir()
        ep = (_read(version / "editing_plan.json") or {}) if version else {}
        return {c["id"]: c for c in ep.get("clips") or [] if is_bank_material(c)}

    def reference_items(self):
        ia = self.images() or {}
        slots, imgs = ia.get("slots") or {}, ia.get("images") or {}
        out = []
        for k, s in slots.items():
            if s.get("kind") == "clip":
                continue
            im = imgs.get(s.get("chosen")) or {}
            out.append({"slot": k, "kind": s.get("kind"), "target": s.get("target"), "view": s.get("view"),
                        "status": "accepted" if s.get("accepted") else ("missing" if not im else "review"),
                        "path": im.get("path"), "label_pl": s.get("label_pl")})
        return out

    def clip_order(self):
        """Clip ids in montage (first-use) order from the director's editing plan."""
        d = self.director_dir()
        ep = _read(d / "editing_plan.json") if d else None
        seen = []
        for sh in (ep or {}).get("shots") or []:
            c = sh.get("clip_id")
            if c and c not in seen:
                seen.append(c)
        for c in (ep or {}).get("clips") or []:
            cid = c.get("id") or c.get("clip_id")
            if cid and cid not in seen:
                seen.append(cid)
        return seen

    def plan_clips(self) -> dict[str, dict]:
        version = self.director_dir()
        ep = (_read(version / "editing_plan.json") or {}) if version else {}
        return {(c.get("id") or c.get("clip_id")): c for c in ep.get("clips") or [] if (c.get("id") or c.get("clip_id"))}

    def shot_items(self):
        va = self.videos() or {}
        clips, vids = va.get("clips") or {}, va.get("videos") or {}
        ia = self.images() or {}
        kf = {}
        for s in (ia.get("slots") or {}).values():
            if s.get("kind") == "clip" and s.get("view") == "start":
                im = (ia.get("images") or {}).get(s.get("chosen"), {})
                kf[s.get("target")] = {im.get("sha256"), (im.get("video_ready") or {}).get("sha256")} - {None}
        from src.production import formats as FMT
        cur_fmt = self.aspect()
        materials = self.bank_materials()
        pclips = self.plan_clips()
        out = []
        for cid in self.clip_order():
            c = clips.get(cid)
            v = vids.get((c or {}).get("chosen")) or {}
            material = materials.get(cid)
            pc = pclips.get(cid) or {}
            ls_req = bool(pc.get("lipsync_required")) and not bool((c or {}).get("lipsync_waived"))
            ab = pc.get("audio_binding") or {}
            ls_rec = v.get("lipsync") or {}
            ls_done = bool(ls_rec.get("active"))
            if ls_done and ab.get("start_s") is not None and ls_rec.get("audio_start_s") is not None:
                if abs(float(ab["start_s"]) - float(ls_rec["audio_start_s"])) > 0.12:
                    ls_done = False  # bound to a different song timestamp -> needs re-sync
            if not c or not v or (material and not ls_done and (not material.get("bank_clip_id")
                                                                or material["bank_clip_id"] != v.get("bank_clip_id"))):
                out.append({"clip_id": cid, "status": "missing", "bank_material": bool(material),
                            "lipsync_required": ls_req, "lipsync_status": "pending" if ls_req else None,
                            "audio_start_s": ab.get("start_s"), "audio_end_s": ab.get("end_s")})
                continue
            wrong = cur_fmt in FMT.ASPECTS and FMT.aspect_of(v.get("width"), v.get("height")) not in (None, cur_fmt)
            # 1.0.20: the film must come from the CURRENT start image (SHA-256) — for an A2V take too; a take made
            # from a replaced picture is not a valid Lip-Sync result and is never shown as accepted
            kf_changed = bool(v.get("start_frame_sha256") and kf.get(cid) and v["start_frame_sha256"] not in kf[cid]
                              and not v.get("procedural") and "clip_bank" not in (v.get("generator"), v.get("mode")))
            if kf_changed:
                ls_done = False
            stale = bool(c.get("stale_reason_pl") or v.get("stale")) or wrong or kf_changed
            ls_err = (c or {}).get("lipsync_error")
            # 1.0.14: a finished MuseTalk take whose QC did not verify mouth animation waits for the user's decision
            ls_review = (c or {}).get("lipsync_review_pending")
            ls_review_rec = vids.get(ls_review) or {} if ls_review else {}
            if ls_req:
                ls_status = "done" if ls_done else ("review" if ls_review_rec else "error" if ls_err else "pending")
            else:
                ls_status = "done" if ls_done else None
            st = ("stale" if (wrong and not c.get("locked")) or kf_changed else
                  "review" if (ls_req and not ls_done and ls_review_rec) else
                  "stale" if (ls_req and not ls_done) else
                  "accepted" if c.get("accepted") else
                  "rejected" if c.get("status") == "rejected" else "stale" if stale else "review")
            orig_p = ls_rec.get("original_mp4")
            if not orig_p and ls_rec.get("base_version_id"):
                bv = vids.get(ls_rec["base_version_id"]) or {}
                if bv.get("path"):
                    orig_p = str(self.pdir / bv["path"])
            out.append({"clip_id": cid, "status": st, "path": v.get("path"), "versions": c.get("versions") or [],
                        "chosen": c.get("chosen"), "prompt": v.get("prompt"), "model": v.get("model"),
                        "procedural": bool(v.get("procedural")), "seconds": v.get("duration_seconds") or (v.get("benchmark") or {}).get("total_seconds"),
                        "locked": bool(c.get("locked")), "stale": bool(stale), "format_mismatch": wrong,
                        "start_image_changed": kf_changed,
                        "stale_reason_pl": c.get("stale_reason_pl") or ("zmieniono obraz startowy — film wymaga "
                                                                         "regeneracji" if kf_changed else None),
                        "width": v.get("width"), "height": v.get("height"),
                        "bank_material": bool(material) and not ls_req,
                        "bank_clip_id": v.get("bank_clip_id") or (material or {}).get("bank_clip_id"),
                        "bank_origin": v.get("bank_origin") or (material or {}).get("bank_origin"),
                        "lipsync_required": ls_req, "lipsync_status": ls_status, "lipsync_error": ls_err,
                        "lipsync_engine": ls_rec.get("engine") if ls_done else None,
                        "lipsync_path": str(self.pdir / v["path"]) if (ls_done and v.get("path")) else None,
                        "lipsync_original_path": orig_p or (str(self.pdir / v["path"]) if v.get("path") else None),
                        "lipsync_offset_ms": float(ls_rec.get("offset_ms") or 0.0),
                        "lipsync_review_version": ls_review if ls_review_rec else None,
                        "lipsync_qc_status": ((ls_rec.get("qc") or v.get("qc") or {}) if ls_done else
                                              (ls_review_rec.get("qc") or {})).get("lipsync_status"),
                        "audio_start_s": ab.get("start_s"), "audio_end_s": ab.get("end_s"),
                        "vocal_mode": pc.get("vocal_mode") or v.get("vocal_mode")})
        return out

    # ------------------------------------------------------------------ status
    def has_output(self, stage):
        if stage == "scenario":
            return self.director_dir() is not None
        if stage == "storyboard":
            items = self.storyboard_items()
            return bool(items) and all(i["status"] != "missing" for i in items)
        if stage == "shots":
            items = self.shot_items()
            return bool(items) and all(i["status"] != "missing" for i in items)
        if stage == "edit":
            return bool(self.data.get("exports"))
        return False

    def any_output(self, stage):
        if stage == "storyboard":  # references waiting for acceptance count as output to review
            return (any(i["status"] != "missing" for i in self.storyboard_items())
                    or any(r["status"] != "missing" for r in self.reference_items()))
        if stage == "shots":
            return any(i["status"] != "missing" for i in self.shot_items())
        return self.has_output(stage)

    def status(self, stage):
        run = self.data.get("running") or {}
        if run.get("stage") == stage and run.get("pid") and owner_alive(run, self.pdir)[0]:
            return "paused" if run.get("paused") else "generating"
        if (self.data.get("errors") or {}).get(stage):
            return "error"
        if stage != "edit" and self.any_output(stage) and self.format_mismatch(stage):
            return "needs_update"  # 1.0.1: made for the other picture format (16:9 <-> 9:16)
        gate = self.data["gates"].get(stage) or self.implicit_gate(stage)
        up = self.upstream(stage)
        up_fp = self.fingerprint(up) if up else None
        if gate and gate.get("accepted"):
            if up and gate.get("upstream_fp") and up_fp != gate.get("upstream_fp"):
                return "needs_update"
            if stage != "edit" and gate.get("fp") and self.fingerprint(stage) != gate.get("fp"):
                return "review"  # accepted, then the user changed an item: needs a new acceptance, nothing lost
            return "accepted"
        if not self.any_output(stage):
            return "not_started"
        if stage in ("storyboard", "shots"):
            items = self.storyboard_items() if stage == "storyboard" else self.shot_items()
            if any(i["status"] == "stale" for i in items):
                return "needs_update"
        if up and self.data["gates"].get(up) and self.data["gates"][up].get("accepted") is False:
            return "needs_update"
        return "review"

    def gate(self, stage):
        return self.data["gates"].get(stage) or self.implicit_gate(stage) or {}

    def implicit_gate(self, stage):
        """Acceptance made in the advanced tabs (P3 director / per-item P4–P5) counts in the simple view too.
        Never written to production.json: an explicit gate (manual / auto / draft) always wins."""
        if stage == "scenario":
            acc = (_read(self.pdir / "director" / "work" / "state.json") or {}).get("accepted")
            if acc:
                return {"accepted": True, "kind": "manual", "implicit": True}
        elif stage in ("storyboard", "shots"):
            items = self.storyboard_items() if stage == "storyboard" else self.shot_items()
            if items and all(i["status"] == "accepted" for i in items):
                return {"accepted": True, "kind": "manual", "implicit": True}
        return None

    def summary(self):
        return {s: self.status(s) for s in STAGES}

    # ------------------------------------------------------------------ gates
    @_txn
    def accept(self, stage, kind="manual", note=None):
        assert kind in ACCEPT_KINDS
        up = self.upstream(stage)
        self.data["gates"][stage] = {"accepted": True, "kind": kind, "at": now(), "fp": self.fingerprint(stage),
                                     "upstream_fp": self.fingerprint(up) if up else None, "note": note}
        self.data["errors"].pop(stage, None)
        i = STAGES.index(stage)
        if i + 1 < len(STAGES) and self.data.get("current_stage") == stage:
            self.data["current_stage"] = STAGES[i + 1]
        self.save()

    @_txn
    def unaccept(self, stage):
        g = self.data["gates"].get(stage)
        if g:
            g["accepted"] = False
            g["revoked_at"] = now()
        self.save()

    @_txn
    def set_error(self, stage, message_pl, hint_pl=None):
        self.data["errors"][stage] = {"at": now(), "message_pl": message_pl, "hint_pl": hint_pl}
        self.save()

    @_txn
    def clear_error(self, stage):
        if self.data["errors"].pop(stage, None) is not None:
            self.save()

    # ------------------------------------------------------------------ persistent task queue
    @_txn
    def enqueue(self, stage, kind, params=None, dedupe=True):
        q = self.data["queue"]
        if dedupe:
            for t in q:
                if t["stage"] == stage and t["kind"] == kind and t["params"] == (params or {}) and t["status"] in ("pending", "running", "paused"):
                    return t
        t = {"id": f"T{int(time.time() * 1000)}_{len(q)}", "stage": stage, "kind": kind, "params": params or {},
             "status": "pending", "created_at": now()}
        q.append(t)
        self.save()
        return next((x for x in self.data["queue"] if x["id"] == t["id"]), t)

    @_txn
    def task_update(self, tid, **fields):
        for t in self.data["queue"]:
            if t["id"] == tid:
                t.update(fields)
                if fields.get("status") in ("done", "failed", "cancelled", "superseded", "interrupted"):
                    t["finished_at"] = now()
                    _ACTIVE_TASKS.discard(tid)
        self.save()

    def pending_tasks(self):
        return [t for t in self.data["queue"] if t["status"] in ("pending", "running", "paused", "interrupted")]

    def task_start(self, tid, **fields):
        """Mark a queue task running in *this* process: PID + process creation time identify the owner,
        the in-process registry tells whether its task thread is still alive (see ``owner_alive``)."""
        _ACTIVE_TASKS.add(tid)
        self.task_update(tid, status="running", **process_identity(), **fields)

    @_txn
    def recover_after_crash(self) -> list[dict]:
        """P7.1 orphan recovery. A task / running record whose owner is gone (crash, kill, reboot, PID reused by
        another program, or a task thread of this process that no longer runs) becomes 'interrupted' (resumable:
        finished items are kept, only the missing ones are computed again). An orphaned worker process that
        still runs without its owner is stopped (verified by PID + creation time, never a foreign process).
        Returns what was recovered (empty list = nothing to do)."""
        found = []
        run = self.data.get("running")
        if run:
            ok, why = owner_alive(run, self.pdir)
            if not ok:
                found.append({"what": "running", "stage": run.get("stage"), "reason": why,
                              "worker_stopped": _stop_orphan_worker(run)})
                self.data["running"] = None
        for t in self.data["queue"]:
            if t["status"] in ("running", "paused"):
                ok, why = owner_alive(t, None)
                if not ok:
                    t["status"] = "interrupted"
                    t["interrupted_at"] = now()
                    t["interrupted_reason"] = why
                    found.append({"what": "task", "id": t["id"], "stage": t.get("stage"), "kind": t.get("kind"), "reason": why})
        if found:
            self.save()
        return found

    @_txn
    def set_running(self, stage, pid=None, label_pl=None, paused=False, worker_pid=None):
        """Running record of the stage. Owner = this process (PID + creation time); ``worker_pid`` = the worker
        subprocess (P4/P5) with its creation time, so a restart can tell a live worker from a reused PID."""
        key = str(self.pdir.resolve())
        if stage:
            rec = {"stage": stage, **process_identity(pid), "label_pl": label_pl, "paused": paused, "at": now()}
            if worker_pid:
                w = process_identity(worker_pid)
                rec.update(worker_pid=w["pid"], worker_create_time=w["create_time"])
            self.data["running"] = rec
            _ACTIVE_RUNS.add(key)
        else:
            self.data["running"] = None
            _ACTIVE_RUNS.discard(key)
        self.save()

    @_txn
    def add_timing(self, key, seconds):
        self.data["timings"][key] = round(float(self.data["timings"].get(key, 0.0)) + float(seconds), 2)
        self.save()


# ---------------------------------------------------------------------- process liveness (P7.1 orphan recovery)
_ACTIVE_TASKS: set[str] = set()   # queue task ids whose task thread runs in this process
_ACTIVE_RUNS: set[str] = set()    # project dirs with a running record owned by this process
CREATE_TIME_TOLERANCE = 1.0       # s (psutil create_time is rounded differently on some Windows builds)


def task_finished(tid):
    _ACTIVE_TASKS.discard(tid)


def process_identity(pid=None) -> dict:
    pid = int(pid or os.getpid())
    try:
        import psutil
        ct = round(psutil.Process(pid).create_time(), 3)
    except Exception:  # noqa: BLE001
        ct = None
    return {"pid": pid, "create_time": ct}


def _iso_ts(s):
    try:
        return datetime.fromisoformat(str(s).replace(" ", "T")).timestamp()
    except (TypeError, ValueError):
        return None


def _proc_matches(pid, create_time, started_iso=None):
    """(alive, reason). Same PID *and* same creation time = the same process. Records written before P7.1 have no
    creation time: then the process must at least be older than the task start (otherwise the PID was reused)."""
    if not pid:
        return False, "brak PID"
    try:
        import psutil
        p = psutil.Process(int(pid))
        ct = p.create_time()
        if p.status() == psutil.STATUS_ZOMBIE:
            return False, "proces zakończony (zombie)"
    except Exception:  # noqa: BLE001 — NoSuchProcess / AccessDenied of a foreign process
        return False, f"proces {pid} nie istnieje"
    if create_time is not None:
        if abs(ct - float(create_time)) > CREATE_TIME_TOLERANCE:
            return False, f"PID {pid} należy teraz do innego procesu (inny czas utworzenia)"
        return True, "ok"
    t0 = _iso_ts(started_iso)
    if t0 is not None and ct > t0 + CREATE_TIME_TOLERANCE:
        return False, f"PID {pid} należy teraz do innego procesu (utworzony po starcie zadania)"
    return True, "ok"


def owner_alive(rec: dict, pdir=None):
    """Is the process that owns a running record / queue task still working on it?
    Another process: PID + creation time. This process: only while its task thread is registered as running."""
    pid = rec.get("pid")
    ok, why = _proc_matches(pid, rec.get("create_time"), rec.get("started_at") or rec.get("at") or rec.get("created_at"))
    if not ok:
        return False, why
    if int(pid) == os.getpid():
        if "id" in rec:  # queue task
            alive = rec["id"] in _ACTIVE_TASKS
        else:
            alive = pdir is not None and str(Path(pdir).resolve()) in _ACTIVE_RUNS
        return (True, "ok") if alive else (False, "wątek zadania w tym procesie już nie działa")
    return True, "ok"


def _stop_orphan_worker(run: dict):
    """Stop a worker subprocess left without its owner — only if PID *and* creation time still match."""
    wpid = run.get("worker_pid")
    if not wpid or run.get("worker_create_time") is None:
        return None
    ok, _ = _proc_matches(wpid, run["worker_create_time"])
    if not ok:
        return False
    from src.workers.process_runner import kill_tree
    kill_tree(int(wpid))
    return True


def _alive(pid) -> bool:  # kept for callers outside this module
    return _proc_matches(pid, None)[0]
