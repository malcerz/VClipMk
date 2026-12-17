"""Video assets store for one song project (P5 §9, §12): files + ``video_assets.json``.

Layout inside ``projects/<song>_<sha8>/assets/``::

    videos/                 active chosen MP4 per CLIP_ID
    videos/alternatives/    previous / non-chosen versions (never deleted)
    videos/thumbnails/      first-frame thumbnail + 0/25/50/75/100% contact strip
    videos/preview/         live ComfyUI latent preview
    videos/procedural/      FFmpeg-rendered procedural clips
    video_assets.json       atomic cross-process state (msvcrt lock)

Strict invariants:
* Earlier versions are always preserved in ``alternatives/``.
* Locked clips cannot be overwritten or switched without unlocking.
* High QC score NEVER automatically approves a clip: ``accepted`` is manual only.
* A clip whose P4 source keyframe is not accepted cannot be marked production-ready.
* Changing a source keyframe or prompt marks ONLY the dependent CLIP_ID ``needs_update``.
"""
import contextlib
import hashlib
import json
import os
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from src import paths
from src.videogen import procedural as PROC

FORMAT = "vclipmk.videos.assets"
STATUSES = [
    "pending", "generating", "generated", "qc_warning",
    "rejected", "approved", "locked", "failed", "needs_update",
]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class VideoAssetStore:
    def __init__(self, project_dir, project_id=None):
        self.pdir = Path(project_dir)
        self.assets_root = paths.ensure_inside(self.pdir / "assets", "zasoby wideo projektu")
        self.root = paths.ensure_inside(self.assets_root / "videos", "katalog wideo projektu")
        for sub in ("", "alternatives", "thumbnails", "preview", "procedural"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.file = self.assets_root / "video_assets.json"
        self.lock = threading.RLock()
        self.data = self._load(project_id or self.pdir.name)

    # ----------------------------------------------------------- persistence
    def _load(self, project_id):
        if self.file.exists():
            d = json.loads(self.file.read_text(encoding="utf-8"))
            d.setdefault("clips", {})
            d.setdefault("videos", {})
            d.setdefault("history", [])
            return d
        return {
            "format": FORMAT, "format_version": 1, "project_id": project_id,
            "created_at": now(), "updated_at": now(), "source": {},
            "clips": {}, "videos": {}, "history": [],
        }

    def save(self):
        with self.lock:
            if getattr(self, "_depth", 0) > 0:
                return
            self.data["updated_at"] = now()
            tmp = self.file.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            for k in range(50):
                try:
                    os.replace(tmp, self.file)
                    break
                except PermissionError:
                    time.sleep(0.05 * (k + 1))
            self._mtime = self.file.stat().st_mtime_ns

    def reload(self):
        with self.lock:
            if self.file.exists() and self.file.stat().st_mtime_ns != getattr(self, "_mtime", None):
                self.data = self._load(self.data.get("project_id"))
                self._mtime = self.file.stat().st_mtime_ns

    @contextlib.contextmanager
    def transaction(self):
        """Cross-process atomic read-modify-write shared by GUI and video runner."""
        import msvcrt
        lockf = self.assets_root / "video_assets.lock"
        with self.lock:
            if getattr(self, "_depth", 0) > 0:
                self._depth += 1
                try:
                    yield self.data
                finally:
                    self._depth -= 1
                return
            fh = open(lockf, "a+b")
            t0 = time.time()
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.time() - t0 > 30:
                        fh.close()
                        raise TimeoutError("video_assets.json jest zablokowany przez inny proces")
                    time.sleep(0.05)
            try:
                self._mtime = None
                self.reload()
                self._depth = 1
                try:
                    yield self.data
                finally:
                    self._depth = 0
                self.save()
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                fh.close()

    def rel(self, p):
        return Path(p).resolve().relative_to(self.pdir.resolve()).as_posix()

    def abs(self, rel):
        return self.pdir / rel

    # ----------------------------------------------------------- clips
    def clip(self, clip_id):
        return self.data["clips"].get(clip_id)

    def ensure_clip(self, clip_id, **meta):
        with self.transaction():
            c = self.data["clips"].get(clip_id)
            if c is None:
                c = {
                    "clip_id": clip_id, "chosen": None, "versions": [],
                    "status": "pending", "accepted": False, "locked": False,
                    "source_keyframe_accepted": False, "production_ready": False,
                    "force_ai": False, "created_at": now(),
                }
                self.data["clips"][clip_id] = c
            for k, v in meta.items():
                if v is not None:
                    c[k] = v
            self._recompute_ready(c)
            return c

    def _recompute_ready(self, c):
        """A clip is production-ready ONLY if chosen video exists, manually accepted,
        not needs_update/rejected/failed, AND its P4 source keyframe is accepted (or procedural/t2v)."""
        v = self.data["videos"].get(c.get("chosen")) if c.get("chosen") else None
        is_proc = bool(v and v.get("procedural"))
        src_ok = True if (is_proc or not c.get("requires_keyframe", True)) else bool(c.get("source_keyframe_accepted"))
        c["production_ready"] = bool(
            v is not None and c.get("accepted") and src_ok
            and c.get("status") in ("approved", "locked")
        )

    def chosen_video(self, clip_id):
        c = self.clip(clip_id)
        return self.data["videos"].get(c["chosen"]) if c and c.get("chosen") else None

    def chosen_path(self, clip_id):
        v = self.chosen_video(clip_id)
        return self.abs(v["path"]) if v else None

    def next_version_id(self, clip_id):
        c = self.clip(clip_id)
        n = len(c["versions"]) + 1 if c else 1
        vid = f"{clip_id}_v{n:03d}"
        while vid in self.data["videos"]:
            n += 1
            vid = f"{clip_id}_v{n:03d}"
        return vid

    # ----------------------------------------------------------- add / versions
    def add_video(self, clip_id, src_path=None, video_bytes=None, ext=".mp4", meta=None,
                  choose=None, procedural=False, probe=None, min_required_duration=None):
        """Atomically store a new video version without recompression, probe via ffprobe,
        preserve previous versions in alternatives/, and never overwrite locked clips."""
        with self.transaction():
            c = self.ensure_clip(clip_id)
            if c.get("locked") and choose is True:
                raise PermissionError(f"{clip_id} jest zablokowany — odblokuj, aby zmienić wersję.")
            vid = self.next_version_id(clip_id)
            folder = (self.root / "procedural") if procedural else self.root
            dest = paths.ensure_inside(folder / f"{vid}{ext}", "plik wideo")
            tmp = dest.with_suffix(f".{os.getpid()}.tmp{ext}")
            if video_bytes is not None:
                tmp.write_bytes(video_bytes)
            elif src_path is not None:
                shutil.copyfile(src_path, tmp)
            else:
                raise ValueError("add_video wymaga src_path lub video_bytes")
            os.replace(tmp, dest)

            # Verify integrity & metadata with ffprobe
            meta_probe = probe or PROC.probe_video(dest)
            if meta_probe["num_frames"] <= 0 or meta_probe["duration_seconds"] <= 0:
                dest.unlink(missing_ok=True)
                raise ValueError(f"{vid}: niepełny lub uszkodzony plik wideo (0 klatek)")

            duration_short = False
            if min_required_duration and meta_probe["duration_seconds"] + 0.05 < float(min_required_duration):
                duration_short = True

            m = dict(meta or {})
            rec = {
                "clip_id": clip_id,
                "version_id": vid,
                "path": self.rel(dest),
                "sha256": sha256(dest),
                "start_frame_sha256": m.get("start_frame_sha256"),
                "end_frame_sha256": m.get("end_frame_sha256"),
                "model": m.get("model"),
                "model_version": m.get("model_version"),
                "precision": m.get("precision"),
                "workflow": m.get("workflow"),
                "workflow_hash": m.get("workflow_hash"),
                "template_hash": m.get("template_hash"),
                "prompt": m.get("prompt"),
                "negative_prompt": m.get("negative_prompt"),
                "prompt_sha256": m.get("prompt_sha256"),
                "seed": m.get("seed"),
                "requested": m.get("requested"),
                "width": meta_probe["width"],
                "height": meta_probe["height"],
                "num_frames": meta_probe["num_frames"],
                "fps_rational": meta_probe["fps_rational"],
                "fps": meta_probe["fps"],
                "timebase": meta_probe["timebase"],
                "duration_seconds": meta_probe["duration_seconds"],
                "codec": meta_probe["codec"],
                "pix_fmt": meta_probe["pix_fmt"],
                "has_audio": meta_probe["has_audio"],
                "size_bytes": meta_probe["size_bytes"],
                "ffprobe": meta_probe,
                "duration_short_for_editing_plan": duration_short,
                "min_required_duration": min_required_duration,
                "procedural": bool(procedural),
                "procedural_spec": m.get("procedural_spec"),
                "qc": m.get("qc"),
                "benchmark": m.get("benchmark"),
                "thumbnail": m.get("thumbnail"),
                "contact_strip": m.get("contact_strip"),
                "status": m.get("status") or ("qc_warning" if duration_short else "generated"),
                "accepted": False,  # ALWAYS manual
                "locked": False,
                "created_at": now(),
            }
            self.data["videos"][vid] = rec
            c["versions"].append(vid)

            if choose is True or (choose is None and not c.get("locked") and not c.get("accepted")):
                self._choose(clip_id, vid, reason="nowa wersja" if choose is None else "wybór")
                c["status"] = rec["status"]
                if m.get("start_frame_sha256") or procedural:  # 1.0.20: made from the current sources
                    c.pop("stale_reason_pl", None)
                    c.pop("source_changed", None)
            else:
                self._to_alternatives(vid)
            self._recompute_ready(c)
            self.data["history"].append({"at": now(), "event": "add", "clip_id": clip_id, "version_id": vid})
            self.save()
            return rec

    def choose(self, clip_id, vid, reason="użytkownik"):
        with self.transaction():
            c = self.clip(clip_id)
            if not c:
                raise KeyError(clip_id)
            if c.get("locked"):
                raise PermissionError(f"{clip_id} jest zablokowany — odblokuj, aby zmienić wersję.")
            if vid not in c["versions"]:
                raise ValueError(f"{vid} nie należy do {clip_id}")
            self._choose(clip_id, vid, reason)
            v = self.data["videos"][vid]
            if c.get("lipsync_review_pending") == vid:
                # 1.0.14: the user looked at the MuseTalk take that QC could not verify and chose it deliberately
                c.pop("lipsync_review_pending", None)
                (v.setdefault("lipsync", {}))["manual_review"] = {"decision": "chosen", "reason": reason,
                                                                  "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            c["accepted"] = bool(v.get("accepted"))
            c["status"] = "approved" if c["accepted"] else v.get("status", "generated")
            self._recompute_ready(c)
            self.save()

    def _choose(self, clip_id, vid, reason):
        c = self.data["clips"][clip_id]
        old = c.get("chosen")
        if old == vid:
            return
        c["chosen"] = vid
        c["chosen_at"] = now()
        c["chosen_reason"] = reason
        for v in c["versions"]:
            if v != vid:
                self._to_alternatives(v)
        self._from_alternatives(vid)
        self.data["history"].append({"at": now(), "event": "choose", "clip_id": clip_id, "version_id": vid, "previous": old, "reason": reason})

    def _to_alternatives(self, vid):
        rec = self.data["videos"][vid]
        p = self.abs(rec["path"])
        if "/alternatives/" in "/" + rec["path"] or not p.exists():
            return
        d = self.root / "alternatives" / rec["clip_id"]
        d.mkdir(parents=True, exist_ok=True)
        dest = d / p.name
        os.replace(p, dest)
        rec["path"] = self.rel(dest)

    def _from_alternatives(self, vid):
        rec = self.data["videos"][vid]
        if "/alternatives/" not in "/" + rec["path"]:
            return
        p = self.abs(rec["path"])
        folder = (self.root / "procedural") if rec.get("procedural") else self.root
        dest = folder / p.name
        if p.exists():
            os.replace(p, dest)
        rec["path"] = self.rel(dest)

    # ----------------------------------------------------------- status / acceptance / locks
    def set_status(self, clip_id, status, **extra):
        if status not in STATUSES:
            raise ValueError(f"Nieznany status wideo: {status}")
        with self.transaction():
            c = self.ensure_clip(clip_id)
            if c.get("locked") and status in ("pending", "generating"):
                return
            c["status"] = status
            c.update(extra)
            if status == "rejected":
                c["accepted"] = False
                if c.get("chosen"):
                    self.data["videos"][c["chosen"]]["accepted"] = False
                    self.data["videos"][c["chosen"]]["status"] = "rejected"
            self._recompute_ready(c)
            self.save()

    def set_accepted(self, clip_id, value=True):
        """Manual user acceptance (separate from QC!). Refuses approval if no chosen video."""
        with self.transaction():
            c = self.clip(clip_id)
            if not c or not c.get("chosen"):
                raise ValueError(f"{clip_id}: brak wygenerowanego wideo do akceptacji")
            if c.get("locked") and not value:
                raise PermissionError(f"{clip_id} jest zablokowany — najpierw odblokuj")
            v = self.data["videos"][c["chosen"]]
            c["accepted"] = bool(value)
            v["accepted"] = bool(value)
            if value:
                c["status"] = "locked" if c.get("locked") else "approved"
                v["status"] = c["status"]
            else:
                qc_warn = bool((v.get("qc") or {}).get("warnings_pl"))
                c["status"] = "qc_warning" if qc_warn else "generated"
                v["status"] = c["status"]
            self._recompute_ready(c)
            self.data["history"].append({"at": now(), "event": "accept" if value else "unaccept", "clip_id": clip_id, "version_id": c["chosen"]})
            self.save()

    def set_rejected(self, clip_id, reason_pl=""):
        with self.transaction():
            c = self.clip(clip_id)
            if not c:
                raise KeyError(clip_id)
            if c.get("locked"):
                raise PermissionError(f"{clip_id} jest zablokowany — najpierw odblokuj")
            c["accepted"] = False
            c["status"] = "rejected"
            if reason_pl:
                c["rejected_reason_pl"] = reason_pl
            if c.get("chosen"):
                self.data["videos"][c["chosen"]]["accepted"] = False
                self.data["videos"][c["chosen"]]["status"] = "rejected"
            self._recompute_ready(c)
            self.data["history"].append({"at": now(), "event": "reject", "clip_id": clip_id, "reason": reason_pl})
            self.save()

    def set_locked(self, clip_id, value=True):
        with self.transaction():
            c = self.clip(clip_id)
            if not c:
                raise KeyError(clip_id)
            if value and not c.get("chosen"):
                raise ValueError(f"{clip_id}: nie można zablokować klipu bez wygenerowanego wideo")
            c["locked"] = bool(value)
            v = self.data["videos"].get(c.get("chosen")) if c.get("chosen") else None
            if value:
                c["accepted"] = True
                c["status"] = "locked"
                if v:
                    v["locked"] = True
                    v["accepted"] = True
                    v["status"] = "locked"
            else:
                c["status"] = "approved" if c.get("accepted") else (v.get("status", "generated") if v else "pending")
                if v:
                    v["locked"] = False
                    v["status"] = c["status"]
            self._recompute_ready(c)
            self.data["history"].append({"at": now(), "event": "lock" if value else "unlock", "clip_id": clip_id})
            self.save()

    def set_force_ai(self, clip_id, value=True):
        with self.transaction():
            c = self.ensure_clip(clip_id)
            c["force_ai"] = bool(value)
            self.save()

    def register_lipsync_version(
        self,
        clip_id: str,
        lipsync_mp4: str | Path,
        base_version_id: str | None = None,
        ls_meta: dict | None = None,
        *,
        choose: bool = True,
        accept: bool = False,
    ) -> dict:
        """1.0.13: Register a MuseTalk Lip-Sync MP4 into ``video_assets.json`` as a first-class version
        so P6/P7 editing renders ``lipsync.mp4`` while preserving the base LTX / ClipBank version."""
        import shutil
        from src.videogen import procedural as PROC
        ls_meta = dict(ls_meta or {})

        src_mp4 = Path(lipsync_mp4)
        if not src_mp4.is_file():
            raise FileNotFoundError(f"Brak wynikowego pliku Lip-Sync: {src_mp4}")
        with self.transaction():
            c = self.ensure_clip(clip_id)
            base_rec = self.data["videos"].get(base_version_id) if base_version_id else (self.chosen_video(clip_id) or {})
            vid = self.next_version_id(clip_id)
            dest = self.root / f"{vid}.mp4"
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest.unlink()
            try:
                os.link(src_mp4, dest)
            except OSError:
                shutil.copy2(src_mp4, dest)
            meta_probe = PROC.probe_video(dest)
            qc = ls_meta.get("qc") or {}
            # 1.0.14: a Lip-Sync take never inherits the base take's acceptance unless its QC verified visible mouth
            # animation (``auto_accept``); legacy metadata without the verdict is treated as unverified.
            was_accepted = bool(accept) or (bool(c.get("accepted")) and bool(qc.get("auto_accept")))
            ls_status = qc.get("lipsync_status") or "inference_done"
            rec = {
                "clip_id": clip_id,
                "version_id": vid,
                "path": self.rel(dest),
                "sha256": sha256(dest),
                "start_frame_sha256": base_rec.get("start_frame_sha256"),
                "end_frame_sha256": base_rec.get("end_frame_sha256"),
                "model": ls_meta.get("engine", "musetalk_1.5"),
                "model_version": "1.5",
                "precision": ls_meta.get("precision", "fp16"),
                "workflow": "musetalk_1.5_lipsync",
                "prompt": base_rec.get("prompt"),
                "negative_prompt": base_rec.get("negative_prompt"),
                "prompt_sha256": base_rec.get("prompt_sha256"),
                "seed": base_rec.get("seed"),
                "width": meta_probe["width"],
                "height": meta_probe["height"],
                "num_frames": meta_probe["num_frames"],
                "fps_rational": meta_probe["fps_rational"],
                "fps": meta_probe["fps"],
                "timebase": meta_probe["timebase"],
                "duration_seconds": meta_probe["duration_seconds"],
                "codec": meta_probe["codec"],
                "pix_fmt": meta_probe["pix_fmt"],
                "has_audio": meta_probe["has_audio"],
                "size_bytes": meta_probe["size_bytes"],
                "ffprobe": meta_probe,
                "procedural": False,
                "qc": qc,
                "thumbnail": base_rec.get("thumbnail"),
                "base_version_id": base_rec.get("version_id") or base_version_id,
                "base_bank_clip_id": base_rec.get("bank_clip_id"),
                "lipsync": {
                    "active": True,
                    "engine": ls_meta.get("engine", "musetalk_1.5"),
                    "base_version_id": base_rec.get("version_id") or base_version_id,
                    "original_mp4": ls_meta.get("original_mp4"),
                    "lipsync_mp4": str(src_mp4),
                    "vocal_fragment_wav": ls_meta.get("vocal_fragment_wav"),
                    "song_sha256": ls_meta.get("song_sha256"),
                    "audio_start_s": ls_meta.get("audio_start_s"),
                    "audio_end_s": ls_meta.get("audio_end_s"),
                    "offset_ms": float(ls_meta.get("offset_ms") or 0.0),
                    "source_frame_range": ls_meta.get("source_frame_range"),
                    "use_isolated_vocals": bool(ls_meta.get("use_isolated_vocals", True)),
                    "inference_seconds": ls_meta.get("inference_seconds"),
                    "inference_fps": ls_meta.get("inference_fps"),
                    "qc": qc,
                },
                "status": "approved" if was_accepted else (
                    "lipsync_sync_error" if ls_status == "sync_error" else
                    "qc_warning" if (qc.get("warnings_pl") or ls_status != "mouth_animation_detected") else "generated"),
                "lipsync_status": ls_status,
                "accepted": was_accepted,
                "locked": False,
                "created_at": now(),
            }
            self.data["videos"][vid] = rec
            c.setdefault("versions", []).append(vid)
            c.pop("lipsync_error", None)
            c.pop("lipsync_waived", None)
            if choose:
                was_locked = c.pop("locked", False)
                self._choose(clip_id, vid, reason="lipsync_musetalk")
                if was_locked:
                    c["locked"] = True
                c["accepted"] = was_accepted
                c["status"] = "approved" if was_accepted else rec["status"]
                c.pop("lipsync_review_pending", None)
            else:
                self._to_alternatives(vid)
                c["lipsync_review_pending"] = vid
            self._recompute_ready(c)
            self.data["history"].append({
                "at": now(), "event": "lipsync", "lipsync_status": ls_status, "clip_id": clip_id,
                "version_id": vid, "base_version_id": rec["base_version_id"],
                "offset_ms": rec["lipsync"]["offset_ms"],
            })
            self.save()
            return rec

    def mark_a2v(self, vid: str, meta: dict) -> dict:
        """1.0.15: bind a generated LTX A2V take to its song range. It is the clip's Lip-Sync version (no base
        take is needed), waits for the user's acceptance and never inherits the acceptance of an older version."""
        with self.transaction():
            v = self.data["videos"][vid]
            cid = v["clip_id"]
            c = self.clip(cid)
            base = next((u for u in reversed(c.get("versions") or [])
                         if u != vid and not ((self.data["videos"].get(u) or {}).get("lipsync") or {}).get("active")), None)
            v["lipsync"] = {"active": True, "engine": "ltx_a2v", "base_version_id": base, "lipsync_mp4": str(self.abs(v["path"])),
                            **meta}
            v["base_version_id"] = base
            v["lipsync_status"] = "done"
            if c.get("chosen") == vid:
                for key in ("lipsync_error", "lipsync_waived", "lipsync_review_pending", "stale_reason_pl",
                            "source_changed"):
                    c.pop(key, None)
                c["accepted"] = False
                c["status"] = v.get("status") or "generated"
            self._recompute_ready(c)
            self.data["history"].append({"at": now(), "event": "a2v", "clip_id": cid, "version_id": vid,
                                         "audio_start_s": meta.get("audio_start_s")})
            self.save()
            return v

    def set_a2v_offset(self, clip_id: str, offset_ms: float) -> None:
        with self.transaction():
            self.ensure_clip(clip_id)["a2v_offset_ms"] = float(offset_ms)
            self.save()

    def revert_lipsync(self, clip_id: str, waive_requirement: bool = False) -> str | None:
        """Revert from a Lip-Sync version back to its base LTX / ClipBank version without regenerating LTX."""
        with self.transaction():
            c = self.clip(clip_id)
            if not c or not c.get("chosen"):
                return None
            cur = self.data["videos"].get(c["chosen"]) or {}
            ls = cur.get("lipsync") or {}
            base_vid = ls.get("base_version_id") or cur.get("base_version_id")
            if not base_vid or base_vid not in (c.get("versions") or []):
                base_vid = next(
                    (uid for uid in reversed(c.get("versions") or [])
                     if not ((self.data["videos"].get(uid) or {}).get("lipsync") or {}).get("active")),
                    None,
                )
            if not base_vid:
                return None
            was_locked = c.pop("locked", False)
            self._choose(clip_id, base_vid, reason="revert_lipsync")
            if was_locked:
                c["locked"] = True
            bv = self.data["videos"][base_vid]
            c["accepted"] = bool(bv.get("accepted"))
            c["status"] = "approved" if c["accepted"] else bv.get("status", "generated")
            if waive_requirement:
                c["lipsync_waived"] = True
            self._recompute_ready(c)
            self.save()
            return base_vid

    def set_lipsync_error(self, clip_id: str, message: str | None) -> None:
        with self.transaction():
            c = self.ensure_clip(clip_id)
            if message:
                c["lipsync_error"] = str(message)
            else:
                c.pop("lipsync_error", None)
            self.save()

    def waive_lipsync(self, clip_id: str, value: bool = True) -> None:
        with self.transaction():
            c = self.ensure_clip(clip_id)
            if value:
                c["lipsync_waived"] = True
                c.pop("lipsync_error", None)
            else:
                c.pop("lipsync_waived", None)
            self.save()

    def update_video(self, vid, **fields):
        with self.transaction():
            v = self.data["videos"][vid]
            v.update(fields)
            c = self.clip(v["clip_id"])
            if c and c.get("chosen") == vid:
                if "status" in fields and not c.get("locked") and not c.get("accepted"):
                    c["status"] = fields["status"]
                self._recompute_ready(c)
            self.save()

    def mark_start_image_changed(self, clip_id, image_shas, image_id=None, reason_pl=None):
        """1.0.20: called the moment the chosen start image of ``clip_id`` changes (P4 choose / import / new version).
        The chosen film is compared by SHA-256 with the new image (``image_shas``: file + ``*_video.png``); a film
        made from another picture becomes ``needs_update`` at once (not only when P5 runs) and loses its acceptance.
        A locked clip keeps its lock but is flagged; the export refuses it until it is regenerated or the image
        restored. Restoring the original image makes the film current again. Returns True when it is stale."""
        shas = {s for s in (image_shas or ()) if s}
        with self.transaction():
            c = self.clip(clip_id)
            v = self.chosen_video(clip_id) if c else None
            src = (v or {}).get("start_frame_sha256")
            if not c or not v or not src or not shas or "clip_bank" in (v.get("generator"), v.get("mode")):
                return False
            if src in shas:
                if (c.get("source_changed") or {}).get("kind") == "start_image":  # image restored
                    for k in ("source_changed", "stale_reason_pl"):
                        c.pop(k, None)
                    v.pop("stale", None)
                    if c.get("status") == "needs_update":
                        c["accepted"] = bool(v.get("accepted"))  # the same film is valid again
                        c["status"] = "approved" if c["accepted"] else (v.get("status") or "generated")
                    self._recompute_ready(c)
                    self.save()
                return False
            reason = reason_pl or f"zmieniono obraz startowy ({image_id or 'nowa wersja'}) — film wymaga regeneracji"
            c["source_changed"] = {"at": now(), "reason_pl": reason, "version_id": v["version_id"], "kind": "start_image",
                                   "image_id": image_id, "image_sha256": sorted(shas), "video_source_sha256": src}
            if not c.get("locked"):
                c["status"] = "needs_update"
                c["accepted"] = False
                c["stale_reason_pl"] = reason
                v["stale"] = True
            self.data["history"].append({"at": now(), "event": "start_image_changed", "clip_id": clip_id,
                                         "version_id": v["version_id"], "image_id": image_id})
            self._recompute_ready(c)
            self.save()
            return True

    def mark_if_source_changed(self, clip_id, start_frame_sha=None, end_frame_sha=None,
                               prompt_sha=None, source_keyframe_accepted=None, aspect=None):
        """Mark ONLY ``clip_id`` as ``needs_update`` if its start/end frame or prompt changed.
        Locked/accepted clips get flagged without losing their lock."""
        with self.transaction():
            c = self.clip(clip_id)
            if not c:
                return False
            if source_keyframe_accepted is not None:
                c["source_keyframe_accepted"] = bool(source_keyframe_accepted)
            v = self.chosen_video(clip_id)
            if not v:
                self._recompute_ready(c)
                self.save()
                return False
            reasons = []
            if start_frame_sha and v.get("start_frame_sha256") and v["start_frame_sha256"] != start_frame_sha:
                reasons.append("zmieniona klatka początkowa")
            if end_frame_sha and v.get("end_frame_sha256") and v["end_frame_sha256"] != end_frame_sha:
                reasons.append("zmieniona klatka końcowa")
            if prompt_sha and v.get("prompt_sha256") and v["prompt_sha256"] != prompt_sha:
                reasons.append("zmieniony prompt wideo")
            wrong_fmt = bool(aspect and v.get("width") and v.get("height")
                             and ("9:16" if int(v["height"]) > int(v["width"]) else "16:9") != aspect)
            if wrong_fmt:  # 1.0.1 project format change: an accepted clip in the other orientation is unusable
                reasons.append(f"zmieniony format obrazu ({aspect})")
            if reasons:
                reason = ", ".join(reasons)
                c["source_changed"] = {"at": now(), "reason_pl": reason, "version_id": v["version_id"]}
                if not c.get("locked"):
                    c["status"] = "needs_update"
                    c["accepted"] = False
                    c["stale_reason_pl"] = reason
                    v["stale"] = True
                self._recompute_ready(c)
                self.save()
                return True
            self._recompute_ready(c)
            self.save()
            return False

    # ----------------------------------------------------------- reporting & verification
    def summary(self):
        st = {}
        ready = 0
        for c in self.data["clips"].values():
            st[c["status"]] = st.get(c["status"], 0) + 1
            if c.get("production_ready"):
                ready += 1
        return {
            "clips": len(self.data["clips"]), "videos": len(self.data["videos"]),
            "production_ready": ready, "by_status": st,
        }

    def verify(self):
        bad = []
        for rec in self.data["videos"].values():
            p = self.abs(rec["path"])
            if not p.exists():
                bad.append((rec["version_id"], "brak pliku"))
            elif sha256(p) != rec["sha256"]:
                bad.append((rec["version_id"], "SHA-256 niezgodny"))
        return bad
