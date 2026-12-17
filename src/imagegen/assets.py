"""Image assets of one song project (P4): files + ``image_assets.json``.

Layout (inside ``projects/<song>_<sha8>/assets/``)::

    characters/<CHAR_ID>/   locations/<LOC_ID>/   props/<PROP_ID>/
    keyframes/<CLIP_ID>/    (start / end frames + ``*_video.png`` versions)
    alternatives/<slot>/    (variants not chosen; never deleted)
    thumbnails/             (JPEG previews of every image)
    image_assets.json

A *slot* is one required image (e.g. ``char:CHAR_01:three_quarter`` or
``clip:CLIP_004:start``); it may have several generated / imported versions,
one of them ``chosen``. Accepted or locked slots are never overwritten
automatically. When the chosen image of a slot changes, only images that used
the previous one as a reference are marked ``stale`` (nothing is deleted).
"""
import contextlib
import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from src import paths
from src.imagegen import imgutil

FORMAT = "vclipmk.images.assets"
KIND_DIR = {"char": "characters", "loc": "locations", "prop": "props", "clip": "keyframes"}
STATUSES = ["missing", "queued", "generating", "generated", "failed", "stale", "accepted"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def slot_key(kind, target, view):
    return f"{kind}:{target}:{view}"


def split_slot(key):
    kind, target, view = key.split(":", 2)
    return kind, target, view


class AssetStore:
    def __init__(self, project_dir, project_id=None):
        self.pdir = Path(project_dir)
        self.root = paths.ensure_inside(self.pdir / "assets", "obrazy projektu")
        for d in ("characters", "locations", "props", "keyframes", "alternatives", "thumbnails"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        self.file = self.root / "image_assets.json"
        self.lock = threading.RLock()
        self.data = self._load(project_id or self.pdir.name)

    # ----------------------------------------------------------- persistence
    def _load(self, project_id):
        if self.file.exists():
            d = json.loads(self.file.read_text(encoding="utf-8"))
            d.setdefault("slots", {})
            d.setdefault("images", {})
            d.setdefault("history", [])
            return d
        return {"format": FORMAT, "format_version": 1, "project_id": project_id, "created_at": now(), "updated_at": now(),
                "source": {}, "mode": "manual", "slots": {}, "images": {}, "history": []}

    def save(self):
        with self.lock:
            if getattr(self, "_depth", 0) > 0:
                return  # inside a transaction: the outermost one writes the file
            self.data["updated_at"] = now()
            tmp = self.file.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            for k in range(50):
                try:
                    os.replace(tmp, self.file)
                    break
                except PermissionError:  # reader holds the file for a moment (Windows)
                    time.sleep(0.05 * (k + 1))
            self._mtime = self.file.stat().st_mtime_ns

    def reload(self):
        with self.lock:
            if self.file.exists() and self.file.stat().st_mtime_ns != getattr(self, "_mtime", None):
                self.data = self._load(self.data.get("project_id"))
                self._mtime = self.file.stat().st_mtime_ns

    @contextlib.contextmanager
    def transaction(self):
        """Cross-process read-modify-write (GUI and image worker share the file)."""
        import msvcrt
        lockf = self.root / "image_assets.lock"
        with self.lock:
            if getattr(self, "_depth", 0) > 0:  # re-entrant in the same thread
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
                        raise TimeoutError("image_assets.json jest zablokowany przez inny proces")
                    time.sleep(0.05)
            self._film_marks = []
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
            self._flush_film_marks()  # 1.0.20: outside the image lock (the video index has its own lock)

    def rel(self, p):
        return Path(p).resolve().relative_to(self.pdir.resolve()).as_posix()

    def abs(self, rel):
        return self.pdir / rel

    # ----------------------------------------------------------- slots
    def slot(self, key):
        return self.data["slots"].get(key)

    def ensure_slot(self, key, **meta):
        with self.transaction():
            s = self.data["slots"].get(key)
            if s is None:
                kind, target, view = split_slot(key)
                s = {"key": key, "kind": kind, "target": target, "view": view, "chosen": None, "versions": [],
                     "accepted": False, "locked": False, "status": "missing", "created_at": now()}
                self.data["slots"][key] = s
            for k, v in meta.items():
                if v is not None:
                    s[k] = v
            return s

    def chosen_image(self, key):
        s = self.slot(key)
        return self.data["images"].get(s["chosen"]) if s and s.get("chosen") else None

    def chosen_path(self, key):
        im = self.chosen_image(key)
        return self.abs(im["path"]) if im else None

    def can_overwrite(self, key):
        s = self.slot(key)
        return not (s and (s.get("locked") or s.get("accepted")))

    # ----------------------------------------------------------- images
    def next_image_id(self, key):
        kind, target, view = split_slot(key)
        n = len(self.slot(key)["versions"]) + 1 if self.slot(key) else 1
        base = f"{target}_{view}_v{n:03d}"
        while base in self.data["images"]:
            n += 1
            base = f"{target}_{view}_v{n:03d}"
        return base

    def target_dir(self, key):
        kind, target, _ = split_slot(key)
        d = self.root / KIND_DIR[kind] / target
        d.mkdir(parents=True, exist_ok=True)
        return d

    def add_image(self, key, png_bytes=None, src_path=None, meta=None, choose=None, video_size=None):
        """Store a new version of ``key``. ``choose``: None = choose when the slot has
        no chosen image yet (and is not locked). Returns the image record."""
        with self.transaction():
            self.ensure_slot(key)
            iid = self.next_image_id(key)
            dest = paths.ensure_inside(self.target_dir(key) / f"{iid}.png", "obraz")
            if (meta or {}).get("a2v_bank") and src_path:
                import shutil
                dest = dest.with_suffix(Path(src_path).suffix.lower())
                shutil.copyfile(src_path, dest)
            elif png_bytes is not None:
                tmp = dest.with_suffix(".tmp")
                tmp.write_bytes(png_bytes)
                os.replace(tmp, dest)
            else:
                _import_as_png(src_path, dest)
            w, h = imgutil.size(dest)
            rec = {"id": iid, "slot": key, "path": self.rel(dest), "sha256": sha256(dest), "width": w, "height": h,
                   "created_at": now(), "status": "generated", "qc": None, "accepted": False, "locked": False,
                   **(meta or {})}
            kind, target, view = split_slot(key)
            rec.setdefault("clip_ids", [target] if kind == "clip" else [])
            rec.setdefault("char_ids", [target] if kind == "char" else [])
            rec.setdefault("loc_ids", [target] if kind == "loc" else [])
            rec.setdefault("prop_ids", [target] if kind == "prop" else [])
            rec["thumbnail"] = self._thumbnail(dest, iid)
            if video_size and kind == "clip":
                rec["video_ready"] = self._video_version(dest, iid, video_size)
            self.data["images"][iid] = rec
            s = self.data["slots"][key]
            s["versions"].append(iid)
            if choose or (choose is None and not s.get("chosen") and not s.get("locked")):
                self._choose(key, iid, reason="pierwsza wersja" if choose is None else "wybór")
            elif s.get("chosen"):
                self._to_alternatives(iid)  # a new variant waits in alternatives/ until chosen
            s["status"] = "generated" if not s.get("accepted") else "accepted"
            self.data["history"].append({"at": now(), "event": "add", "slot": key, "image": iid})
            self.save()
            return rec

    def _thumbnail(self, src, iid, size=320):
        out = self.root / "thumbnails" / f"{iid}.jpg"
        imgutil.thumbnail(src, out, size)
        return self.rel(out)

    def _video_version(self, src, iid, size):
        """Copy for the future video generator at the project resolution:
        scale + centre crop (cover), never stretched."""
        W, H = size
        out = Path(src).with_name(f"{iid}_video.png")
        imgutil.cover_crop(src, out, W, H)
        return {"path": self.rel(out), "sha256": sha256(out), "width": W, "height": H,
                "method": "skalowanie + kadrowanie centralne (bez rozciągania)"}

    def choose(self, key, iid, reason="użytkownik"):
        with self.transaction():
            s = self.slot(key)
            if s.get("locked"):
                raise PermissionError(f"{key} jest zablokowany — odblokuj, aby zmienić wybór.")
            self._choose(key, iid, reason)
            self.save()

    def _choose(self, key, iid, reason):
        s = self.data["slots"][key]
        old = s.get("chosen")
        if old == iid:
            return []
        s["chosen"] = iid
        s["chosen_at"] = now()
        s["chosen_reason"] = reason
        for v in s["versions"]:
            if v != iid:
                self._to_alternatives(v)
        self._from_alternatives(iid)
        self.data["history"].append({"at": now(), "event": "choose", "slot": key, "image": iid, "previous": old, "reason": reason})
        self._mark_dependent_film(key, iid)
        return self.mark_dependents_stale(old, key) if old else []

    def _mark_dependent_film(self, key, iid):
        """1.0.20: the film of a clip depends on its start image. The moment another image is chosen (choose,
        import, new version), the clip's chosen film is compared by SHA-256 with it and marked ``needs_update``
        when it was made from a different picture — P5 regenerates it and the export refuses the old one."""
        kind, target, view = split_slot(key)
        if kind != "clip" or view != "start" or not (self.root / "video_assets.json").exists():
            return
        rec = self.data["images"].get(iid) or {}
        shas = {rec.get("sha256"), (rec.get("video_ready") or {}).get("sha256")} - {None}
        marks = getattr(self, "_film_marks", None)
        if marks is None or getattr(self, "_depth", 0) == 0:
            self._film_marks = [(target, shas, iid)]
            self._flush_film_marks()
        else:
            marks.append((target, shas, iid))

    def _flush_film_marks(self):
        marks, self._film_marks = list(getattr(self, "_film_marks", None) or []), []
        if not marks:
            return
        try:
            from src.videogen.assets import VideoAssetStore
            vs = VideoAssetStore(self.pdir)
            for target, shas, iid in marks:
                if vs.mark_start_image_changed(target, shas, image_id=iid):
                    from src import logging_hub as LH
                    LH.log("imagegen.assets", "INFO", f"{target}: zmieniono obraz startowy ({iid}) — film oznaczony "
                                                      "do regeneracji, eksport nie użyje poprzedniej wersji.")
        except Exception as e:  # noqa: BLE001 — never lose the user's image choice because of the film index
            from src import logging_hub as LH
            LH.log("imagegen.assets", "WARNING", f"Nie oznaczono filmów po zmianie obrazu startowego: {e}")

    def _to_alternatives(self, iid):
        """Variants not chosen move to alternatives/ (kept, never deleted)."""
        rec = self.data["images"][iid]
        p = self.abs(rec["path"])
        if "/alternatives/" in "/" + rec["path"] or not p.exists():
            return
        d = self.root / "alternatives" / rec["slot"].replace(":", "_")
        d.mkdir(parents=True, exist_ok=True)
        dest = d / p.name
        os.replace(p, dest)
        rec["path"] = self.rel(dest)

    def _from_alternatives(self, iid):
        rec = self.data["images"][iid]
        if "/alternatives/" not in "/" + rec["path"]:
            return
        p = self.abs(rec["path"])
        dest = self.target_dir(rec["slot"]) / p.name
        if p.exists():
            os.replace(p, dest)
        rec["path"] = self.rel(dest)

    def mark_dependents_stale(self, old_iid, key):
        """Images that used ``old_iid`` as a reference: their slots become stale
        (unless accepted/locked — then only flagged)."""
        hit = []
        for rec in self.data["images"].values():
            if old_iid in [r.get("image") for r in rec.get("references") or []]:
                s = self.data["slots"].get(rec["slot"])
                if s and s.get("chosen") == rec["id"]:
                    hit.append(rec["slot"])
                    if s.get("locked") or s.get("accepted"):
                        s["reference_changed"] = {"at": now(), "reference_slot": key, "old": old_iid}
                    else:
                        s["status"] = "stale"
                        s["stale_reason_pl"] = f"zmieniono referencję {key}"
                    rec["stale"] = True
        return hit

    def set_accepted(self, key, value=True):
        with self.transaction():
            s = self.slot(key)
            s["accepted"] = bool(value)
            s["status"] = "accepted" if value else ("generated" if s.get("chosen") else "missing")
            if s.get("chosen"):
                self.data["images"][s["chosen"]]["accepted"] = bool(value)
            self.save()

    def set_locked(self, key, value=True):
        with self.transaction():
            s = self.slot(key)
            s["locked"] = bool(value)
            if value and s.get("chosen"):
                s["accepted"] = True
                s["status"] = "accepted"
                self.data["images"][s["chosen"]]["accepted"] = True
            if s.get("chosen"):
                self.data["images"][s["chosen"]]["locked"] = bool(value)
            self.save()

    def set_status(self, key, status, **extra):
        with self.transaction():
            s = self.ensure_slot(key)
            if s.get("accepted") and status in ("queued", "generating"):
                return
            s["status"] = status
            s.update(extra)
            self.save()

    def update_image(self, iid, **fields):
        with self.transaction():
            self.data["images"][iid].update(fields)
            self.save()

    def import_image(self, key, src_path, choose=True, video_size=None, note=None):
        meta = {"model": "import", "model_version": None, "workflow": "import", "workflow_hash": None, "prompt": note,
                "seed": None, "precision": None, "references": [], "generation_seconds": 0.0,
                "source_file_name": Path(src_path).name}
        return self.add_image(key, src_path=src_path, meta=meta, choose=choose, video_size=video_size)

    # ----------------------------------------------------------- reporting
    def summary(self):
        st = {}
        for s in self.data["slots"].values():
            st[s["status"]] = st.get(s["status"], 0) + 1
        return {"slots": len(self.data["slots"]), "images": len(self.data["images"]), "by_status": st}

    def verify(self):
        """Every record's file exists and matches its SHA-256."""
        bad = []
        for rec in self.data["images"].values():
            p = self.abs(rec["path"])
            if not p.exists():
                bad.append((rec["id"], "brak pliku"))
            elif sha256(p) != rec["sha256"]:
                bad.append((rec["id"], "SHA-256 niezgodny"))
        return bad


def _import_as_png(src, dest):
    imgutil.save_png(src, dest)
