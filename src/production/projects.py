"""P7 §10 project management + P7.1 §5 resume state.

* new / open / recent projects (a project = one audio file + its folder ``projects/<stem>_<sha8>[_suffix]``)
* duplicate without copying media: JSON/text files are copied, media (images, videos, audio, caches) are
  NTFS hard links (the engines always write new files atomically, so the original is never modified)
* disk usage per category, stage status of every project, export (JSON only or with materials)
* ``cache/ui_state.json``: last project, interface mode (simple/advanced), current simple-mode stage
"""
from __future__ import annotations

import json
import os
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

from src import paths
from src.production.state import ProductionState, atomic_write, _read

UI_STATE = paths.CACHE / "ui_state.json"
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mkv", ".mov", ".wav", ".flac", ".mp3", ".m4a", ".npy", ".npz", ".pt"}
CATEGORIES = {"analysis": ("analysis.json", "lyrics"), "director": ("director",), "images": ("assets/characters", "assets/locations",
              "assets/props", "assets/keyframes", "assets/alternatives", "assets/thumbnails"),
              "videos": ("assets/videos",), "editing": ("editing",), "postprocess_cache": ("postprocess",),
              "exports": ("exports",), "production": ("production",)}


# ---------------------------------------------------------------- UI state (resume after restart)
def ui_state() -> dict:
    return _read(UI_STATE) or {"mode": "simple", "last_project": None, "last_audio": None, "stage": "scenario", "recent": []}


def save_ui_state(**fields):
    s = ui_state()
    s.update(fields)
    atomic_write(UI_STATE, s)
    return s


def remember(project_dir, audio):
    s = ui_state()
    rec = [r for r in s.get("recent", []) if r.get("project") != str(project_dir)]
    rec.insert(0, {"project": str(project_dir), "audio": str(audio), "opened_at": datetime.now().isoformat(timespec="seconds")})
    save_ui_state(recent=rec[:20], last_project=str(project_dir), last_audio=str(audio))


def recent():
    return [r for r in ui_state().get("recent", []) if Path(r["project"]).exists()]


# ---------------------------------------------------------------- open / new
def audio_of(project_dir) -> Path | None:
    pdir = Path(project_dir)
    st = _read(pdir / "production" / "production.json") or {}
    if st.get("audio") and Path(st["audio"]).exists():
        return Path(st["audio"])
    an = _read(pdir / "analysis.json") or {}
    a = (an.get("audio") or {}).get("path")
    if a:
        p = Path(a) if Path(a).is_absolute() else paths.ROOT / a
        if p.exists():
            return p
    return None


def open_project(project_dir, audio=None):
    """Activate a project for every engine of this process; returns (project_dir, audio_path)."""
    pdir = paths.ensure_inside(Path(project_dir), "projekt")
    audio = Path(audio) if audio else audio_of(pdir)
    if audio is None:
        raise FileNotFoundError(f"Nie znaleziono pliku audio projektu {pdir.name}.")
    paths.set_active_project(audio, pdir)
    st = ProductionState(pdir)
    if not st.data.get("audio"):
        st.update(lambda d: d.update(audio=str(audio)) if not d.get("audio") else None)
    st.recover_after_crash()
    remember(pdir, audio)
    return pdir, audio


def recover_all() -> dict:
    """P7.1: run at application start. Every project whose production.json still says a task is running is
    checked (PID + process creation time + worker process); dead tasks become 'interrupted' (resumable).
    The result is also appended to logs/task_recovery.log."""
    out = {}
    for f in sorted(paths.PROJECTS.glob("*/production/production.json")):
        try:
            found = ProductionState(f.parent.parent).recover_after_crash()
        except Exception as e:  # noqa: BLE001 — one unreadable project must not block the start
            found = [{"what": "error", "reason": repr(e)}]
        if found:
            out[f.parent.parent.name] = found
    if out:
        log = paths.ensure_inside(paths.ROOT / "logs" / "task_recovery.log", "log odzyskiwania zadań")
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "pid": os.getpid(), "recovered": out},
                                ensure_ascii=False) + "\n")
    return out


def new_project(audio_path, name_suffix: str | None = None):
    audio = Path(audio_path)
    pdir = paths.project_dir(audio) if not name_suffix else Path(str(paths.project_dir(audio, active=False)) + "_" + _safe(name_suffix))
    pdir.mkdir(parents=True, exist_ok=True)
    st = ProductionState(pdir)
    st.update(lambda d: d.update(audio=str(audio),
                                 created_at=d.get("created_at") or datetime.now().isoformat(timespec="seconds")))
    return open_project(pdir, audio)


def _safe(s):
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in s)[:40]


# ---------------------------------------------------------------- duplicate (hard links for media)
def duplicate(project_dir, suffix: str, include_cache=False) -> dict:
    src = Path(project_dir)
    dst = paths.ensure_inside(src.parent / f"{src.name}_{_safe(suffix)}", "duplikat projektu")
    if dst.exists():
        raise FileExistsError(f"Projekt {dst.name} już istnieje.")
    linked = copied = skipped = 0
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        if not include_cache and rel.parts[:1] in (("postprocess",), ) or "preview_cache" in rel.parts:
            skipped += len(files)
            continue
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for f in files:
            s, d = Path(root) / f, dst / rel / f
            if s.suffix.lower() in MEDIA_EXT:
                try:
                    os.link(s, d)
                    linked += 1
                    continue
                except OSError:
                    pass
            shutil.copy2(s, d)
            copied += 1
    st = ProductionState(dst)
    st.update(lambda d: d.update(duplicated_from=src.name, running=None))
    return {"project": str(dst), "hardlinked_files": linked, "copied_files": copied, "skipped_cache_files": skipped}


# ---------------------------------------------------------------- disk usage / status
def disk_usage(project_dir) -> dict:
    pdir = Path(project_dir)
    out, seen = {}, set()
    total = 0
    for cat, rels in CATEGORIES.items():
        n = 0
        for r in rels:
            p = pdir / r
            files = [p] if p.is_file() else (p.rglob("*") if p.exists() else [])
            for f in files:
                if f.is_file():
                    st = f.stat()
                    key = (st.st_dev, st.st_ino)
                    if key in seen:
                        continue
                    seen.add(key)
                    n += st.st_size
        out[cat] = n
        total += n
    rest = 0
    for f in pdir.rglob("*"):
        if f.is_file():
            st = f.stat()
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                rest += st.st_size
    out["other"] = rest
    out["total"] = total + rest
    return out


def list_projects() -> list[dict]:
    out = []
    for d in sorted(paths.PROJECTS.iterdir()) if paths.PROJECTS.exists() else []:
        if not d.is_dir():
            continue
        st = ProductionState(d)
        audio = audio_of(d)
        try:
            status = st.summary()
        except Exception:
            status = {}
        out.append({"project": str(d), "name": d.name, "audio": str(audio) if audio else None, "status": status,
                    "modified": datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec="seconds")})
    return out


def export_project(project_dir, dest_zip, with_materials=False) -> dict:
    """Export a project archive (JSON + text always; images / videos / exports only on request; caches never)."""
    pdir = Path(project_dir)
    dest = paths.ensure_inside(Path(dest_zip), "eksport projektu")
    dest.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in pdir.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(pdir)
            if rel.parts[:1] == ("postprocess",) or "preview_cache" in rel.parts or "llm_cache" in rel.parts:
                continue
            if f.suffix.lower() in MEDIA_EXT and not with_materials:
                continue
            z.write(f, rel.as_posix())
            n += 1
    return {"zip": str(dest), "files": n, "bytes": dest.stat().st_size, "with_materials": with_materials}
