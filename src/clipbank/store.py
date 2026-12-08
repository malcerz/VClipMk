"""1.0.6: Global Band Clip Bank (``J:\\VClipMk\\ClipBank\\``) with SQLite index.

Independent of any single music video project. Stores:
* virtual band definitions (line-up, instruments, concert/studio venue refs);
* musician & stage/studio reference images;
* accepted, non-vocal (``vocal_mode == "no_vocals"``) band clips separated
  strictly by orientation (``clips/16x9/`` vs ``clips/9x16/`` — never auto-cropped);
* thumbnails, per-clip JSON metadata, SHA-256 hashes, and usage history.

Large video files are linked via NTFS hardlinks (``os.link``) on ``J:`` when
possible to avoid duplicate storage. Deleting a clip used by saved projects
requires explicit confirmation (``force=True``).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

from src import paths

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VALID_ASPECTS = ("16:9", "9:16")
ASPECT_DIR = {"16:9": "16x9", "9:16": "9x16"}
VALID_VENUES = ("concert", "studio")


class ClipInUseError(RuntimeError):
    """Raised when attempting to delete a bank clip referenced by saved projects without force=True."""
    def __init__(self, clip_id: str, projects: list[str]):
        self.clip_id = clip_id
        self.projects = list(projects)
        super().__init__(
            f"Klip {clip_id} jest używany przez zapisane projekty: {', '.join(projects)}. "
            "Usuń z potwierdzeniem (force=True), jeśli na pewno chcesz go usunąć."
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def aspect_from_dims(width: int | None, height: int | None) -> str:
    w, h = int(width or 0), int(height or 0)
    if h > w:
        return "9:16"
    return "16:9"


def _slug(text: str, prefix: str = "band") -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:24]
    return f"{s or prefix}_{uuid.uuid4().hex[:6]}"


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower())}


def _safe_link_or_copy(src: Path, dst: Path) -> str:
    """Create a hardlink on J: when possible; fall back to copy if cross-device or unsupported."""
    src = Path(src)
    dst = paths.ensure_inside(dst, "zapis pliku ClipBank")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        if os.path.samefile(src, dst):
            return "samefile"
        dst.unlink()
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


def _make_thumbnail(video_path: Path, thumb_path: Path) -> bool:
    thumb_path = paths.ensure_inside(thumb_path, "miniatura ClipBank")
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", str(video_path),
             "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(thumb_path)],
            env=paths.child_env(), check=True, capture_output=True, creationflags=NO_WINDOW,
        )
        return thumb_path.exists()
    except Exception:
        return False


def _probe_video(video_path: Path) -> dict:
    try:
        from src.editing import timeline as TL
        pr = TL.probe_media(video_path)
        v = pr.get("video") or {}
        return {
            "width": int(v.get("width") or 0),
            "height": int(v.get("height") or 0),
            "fps": round(float(TL.parse_rational(v.get("fps_rational") or 24)), 3),
            "duration_seconds": round(float(v.get("duration") or 0.0), 3),
            "format": video_path.suffix.lstrip(".").lower() or "mp4",
        }
    except Exception:
        return {"width": 0, "height": 0, "fps": 24.0, "duration_seconds": 0.0, "format": video_path.suffix.lstrip(".").lower() or "mp4"}


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bands (
    band_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    genre TEXT DEFAULT '',
    style TEXT DEFAULT '',
    lineup_json TEXT DEFAULT '[]',
    instruments_json TEXT DEFAULT '[]',
    venues_json TEXT DEFAULT '{}',
    refs_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clips (
    clip_id TEXT PRIMARY KEY,
    band_id TEXT NOT NULL,
    genre TEXT DEFAULT '',
    style TEXT DEFAULT '',
    venue TEXT NOT NULL,
    instruments_json TEXT DEFAULT '[]',
    visible_musicians_json TEXT DEFAULT '[]',
    vocal_mode TEXT NOT NULL,
    bpm REAL,
    tempo_character TEXT DEFAULT '',
    motion_intensity TEXT DEFAULT 'medium',
    framing TEXT DEFAULT 'full_band',
    width INTEGER DEFAULT 0,
    height INTEGER DEFAULT 0,
    aspect TEXT NOT NULL,
    format TEXT DEFAULT 'mp4',
    fps REAL DEFAULT 24.0,
    duration_seconds REAL DEFAULT 0.0,
    model TEXT DEFAULT '',
    prompt TEXT DEFAULT '',
    seed INTEGER,
    sha256 TEXT NOT NULL,
    accepted INTEGER DEFAULT 1,
    file_relpath TEXT NOT NULL,
    thumb_relpath TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    meta_json TEXT DEFAULT '{}',
    FOREIGN KEY(band_id) REFERENCES bands(band_id)
);

CREATE TABLE IF NOT EXISTS usage_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clip_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    project_clip_id TEXT DEFAULT '',
    used_at TEXT NOT NULL,
    FOREIGN KEY(clip_id) REFERENCES clips(clip_id)
);

CREATE INDEX IF NOT EXISTS idx_clips_band_aspect ON clips(band_id, aspect, venue, vocal_mode, accepted);
CREATE INDEX IF NOT EXISTS idx_clips_sha ON clips(sha256);
CREATE INDEX IF NOT EXISTS idx_usage_clip ON usage_history(clip_id);
"""


class ClipBank:
    """SQLite-backed global library of virtual bands and non-vocal band clips."""

    def __init__(self, root: str | Path | None = None):
        self.root = paths.ensure_inside(Path(root) if root else paths.CLIP_BANK, "katalog ClipBank")
        self.db_path = self.root / "clipbank.sqlite"
        self._init_dirs()
        self._init_db()

    def _init_dirs(self):
        for sub in ("bands", "clips/16x9", "clips/9x16", "thumbnails", "metadata"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path))
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self):
        with self._conn() as con:
            con.executescript(SCHEMA_SQL)

    # ------------------------------------------------------------------ bands
    def create_band(
        self,
        name: str,
        genre: str = "",
        style: str = "",
        lineup: list[dict] | None = None,
        instruments: list[dict] | None = None,
        venues: dict | None = None,
        refs: dict[str, str | Path] | None = None,
        band_id: str | None = None,
    ) -> dict:
        bid = band_id or _slug(name, "band")
        bdir = self.root / "bands" / bid
        (bdir / "refs").mkdir(parents=True, exist_ok=True)
        saved_refs = {}
        for ref_key, src in (refs or {}).items():
            sp = Path(src)
            if sp.exists():
                dst = bdir / "refs" / f"{ref_key}{sp.suffix or '.png'}"
                _safe_link_or_copy(sp, dst)
                saved_refs[ref_key] = dst.relative_to(self.root).as_posix()
        ts = _now()
        rec = {
            "band_id": bid,
            "name": name.strip() or bid,
            "genre": genre.strip(),
            "style": style.strip(),
            "lineup": list(lineup or []),
            "instruments": list(instruments or []),
            "venues": dict(venues or {}),
            "refs": saved_refs,
            "created_at": ts,
            "updated_at": ts,
        }
        (bdir / "band.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        with self._conn() as con:
            con.execute(
                """INSERT OR REPLACE INTO bands
                   (band_id, name, genre, style, lineup_json, instruments_json, venues_json, refs_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (bid, rec["name"], rec["genre"], rec["style"],
                 json.dumps(rec["lineup"], ensure_ascii=False),
                 json.dumps(rec["instruments"], ensure_ascii=False),
                 json.dumps(rec["venues"], ensure_ascii=False),
                 json.dumps(rec["refs"], ensure_ascii=False), ts, ts),
            )
        return rec

    def create_band_from_bible(self, name: str, bible_data: dict, project_dir: str | Path | None = None, genre: str = "", style: str = "") -> dict:
        """Create a reusable virtual band in ClipBank from a project's Visual Bible."""
        from src.director import bandcheck as BC
        s = BC.sections(bible_data or {})
        meta = (bible_data or {}).get("band") or {}
        prof = meta.get("music_profile") or {}
        refs = {}
        if project_dir:
            pdir = Path(project_dir)
            for item in s["musicians"]:
                cand = pdir / "assets" / "characters" / f"ref_{item['id']}.png"
                if cand.exists():
                    refs[item["id"]] = cand
            for k in ("concert_stage", "studio"):
                v = s.get(k)
                if v:
                    cand = pdir / "assets" / "locations" / f"ref_{v['id']}.png"
                    if cand.exists():
                        refs[v["id"]] = cand
        return self.create_band(
            name=name,
            genre=genre or str(prof.get("genre_text") or ""),
            style=style or str(meta.get("performance_style_en") or (bible_data or {}).get("lens_and_texture_en") or ""),
            lineup=s["musicians"],
            instruments=s["instruments"],
            venues={"concert_stage": s.get("concert_stage"), "studio": s.get("studio")},
            refs=refs,
        )

    def get_band(self, band_id: str) -> dict | None:
        with self._conn() as con:
            row = con.execute("SELECT * FROM bands WHERE band_id = ?", (band_id,)).fetchone()
        return self._band_row(row) if row else None

    def list_bands(self) -> list[dict]:
        with self._conn() as con:
            rows = con.execute("SELECT * FROM bands ORDER BY updated_at DESC, name ASC").fetchall()
            counts = {
                r["band_id"]: {"16:9": r["c16"], "9:16": r["c9"], "total": r["tot"]}
                for r in con.execute(
                    """SELECT band_id,
                              SUM(CASE WHEN aspect='16:9' THEN 1 ELSE 0 END) AS c16,
                              SUM(CASE WHEN aspect='9:16' THEN 1 ELSE 0 END) AS c9,
                              COUNT(*) AS tot
                       FROM clips GROUP BY band_id"""
                ).fetchall()
            }
        out = []
        for r in rows:
            b = self._band_row(r)
            b["clip_counts"] = counts.get(b["band_id"], {"16:9": 0, "9:16": 0, "total": 0})
            out.append(b)
        return out

    @staticmethod
    def _band_row(r) -> dict:
        return {
            "band_id": r["band_id"],
            "name": r["name"],
            "genre": r["genre"],
            "style": r["style"],
            "lineup": json.loads(r["lineup_json"] or "[]"),
            "instruments": json.loads(r["instruments_json"] or "[]"),
            "venues": json.loads(r["venues_json"] or "{}"),
            "refs": json.loads(r["refs_json"] or "{}"),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    # ------------------------------------------------------------------ clips
    def add_clip(
        self,
        band_id: str,
        video_path: str | Path,
        *,
        venue: str,
        vocal_mode: str = "no_vocals",
        accepted: bool = True,
        genre: str = "",
        style: str = "",
        instruments: list[str] | None = None,
        visible_musicians: list[str] | None = None,
        bpm: float | None = None,
        tempo_character: str = "",
        motion_intensity: str = "medium",
        framing: str = "full_band",
        model: str = "",
        prompt: str = "",
        seed: int | None = None,
        width: int | None = None,
        height: int | None = None,
        fps: float | None = None,
        duration_seconds: float | None = None,
        audio_binding: dict | None = None,
        source_project: str | None = None,
        clip_id: str | None = None,
        extra_meta: dict | None = None,
    ) -> dict:
        """Add an accepted, non-vocal band clip to the global ClipBank.

        Raises ValueError if ``vocal_mode != "no_vocals"`` or ``audio_binding`` is set
        (vocal-synced clips cannot be stored as universal reusable material) or if not accepted.
        """
        if not self.get_band(band_id):
            raise ValueError(f"Nieznany zespół w ClipBank: {band_id}")
        if venue not in VALID_VENUES:
            raise ValueError(f"Nieprawidłowe miejsce występu: {venue!r} (wymagane 'concert' lub 'studio').")
        if vocal_mode != "no_vocals" or audio_binding:
            raise ValueError(
                f"Klip wokalny / zsynchronizowany (vocal_mode={vocal_mode!r}) nie kwalifikuje się do globalnego banku klipów."
            )
        if not accepted:
            raise ValueError("Do globalnego banku klipów kwalifikują się wyłącznie klipy zaakceptowane przez użytkownika.")

        src = Path(video_path)
        if not src.exists():
            raise FileNotFoundError(f"Brak pliku wideo klipu: {src}")

        probed = _probe_video(src)
        w = int(width or probed["width"] or 0)
        h = int(height or probed["height"] or 0)
        if w <= 0 or h <= 0:
            raise ValueError("Nie można określić rozdzielczości klipu (width/height) do rozdzielenia 16:9 i 9:16.")
        aspect = aspect_from_dims(w, h)
        fps_v = float(fps or probed["fps"] or 24.0)
        dur_v = float(duration_seconds or probed["duration_seconds"] or 0.0)
        fmt_v = probed["format"] or src.suffix.lstrip(".").lower() or "mp4"
        sha = paths.sha256_file(src)

        # Deduplicate by (band_id, sha256, aspect)
        with self._conn() as con:
            dup = con.execute(
                "SELECT clip_id FROM clips WHERE band_id = ? AND sha256 = ? AND aspect = ?",
                (band_id, sha, aspect),
            ).fetchone()
            if dup:
                return self.get_clip(dup["clip_id"])

        cid = clip_id or f"CB_{uuid.uuid4().hex[:10].upper()}"
        dst = self.root / "clips" / ASPECT_DIR[aspect] / band_id / f"{cid}.{fmt_v}"
        link_mode = _safe_link_or_copy(src, dst)

        thumb_rel = ""
        thumb_dst = self.root / "thumbnails" / f"{cid}.jpg"
        if _make_thumbnail(dst, thumb_dst):
            thumb_rel = thumb_dst.relative_to(self.root).as_posix()

        band = self.get_band(band_id)
        ts = _now()
        meta = {
            **(extra_meta or {}),
            "link_mode": link_mode,
            "source_project": source_project,
        }
        rec = {
            "clip_id": cid,
            "band_id": band_id,
            "genre": genre or band["genre"],
            "style": style or band["style"],
            "venue": venue,
            "instruments": list(instruments or []),
            "visible_musicians": list(visible_musicians or []),
            "vocal_mode": "no_vocals",
            "bpm": float(bpm) if bpm is not None else None,
            "tempo_character": tempo_character or "",
            "motion_intensity": motion_intensity or "medium",
            "framing": framing or "full_band",
            "width": w,
            "height": h,
            "aspect": aspect,
            "format": fmt_v,
            "fps": round(fps_v, 3),
            "duration_seconds": round(dur_v, 3),
            "model": model or "",
            "prompt": prompt or "",
            "seed": int(seed) if seed is not None else None,
            "sha256": sha,
            "accepted": True,
            "file_relpath": dst.relative_to(self.root).as_posix(),
            "thumb_relpath": thumb_rel,
            "created_at": ts,
            "meta": meta,
            "usage_history": [],
        }
        (self.root / "metadata" / f"{cid}.json").write_text(
            json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with self._conn() as con:
            con.execute(
                """INSERT INTO clips
                   (clip_id, band_id, genre, style, venue, instruments_json, visible_musicians_json,
                    vocal_mode, bpm, tempo_character, motion_intensity, framing, width, height, aspect,
                    format, fps, duration_seconds, model, prompt, seed, sha256, accepted,
                    file_relpath, thumb_relpath, created_at, meta_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (cid, band_id, rec["genre"], rec["style"], venue,
                 json.dumps(rec["instruments"], ensure_ascii=False),
                 json.dumps(rec["visible_musicians"], ensure_ascii=False),
                 rec["vocal_mode"], rec["bpm"], rec["tempo_character"], rec["motion_intensity"],
                 rec["framing"], w, h, aspect, fmt_v, rec["fps"], rec["duration_seconds"],
                 rec["model"], rec["prompt"], rec["seed"], sha, 1,
                 rec["file_relpath"], thumb_rel, ts, json.dumps(meta, ensure_ascii=False)),
            )
            if source_project:
                con.execute(
                    "INSERT INTO usage_history (clip_id, project_id, project_clip_id, used_at) VALUES (?, ?, ?, ?)",
                    (cid, source_project, (extra_meta or {}).get("project_clip_id", ""), ts),
                )
        return self.get_clip(cid)

    def get_clip(self, clip_id: str) -> dict | None:
        with self._conn() as con:
            row = con.execute("SELECT * FROM clips WHERE clip_id = ?", (clip_id,)).fetchone()
            if not row:
                return None
            usages = [
                dict(u) for u in con.execute(
                    "SELECT project_id, project_clip_id, used_at FROM usage_history WHERE clip_id = ? ORDER BY used_at DESC",
                    (clip_id,),
                ).fetchall()
            ]
        return self._clip_row(row, usages)

    def _clip_row(self, r, usages=None) -> dict:
        fp = self.root / r["file_relpath"]
        tp = (self.root / r["thumb_relpath"]) if r["thumb_relpath"] else None
        return {
            "clip_id": r["clip_id"],
            "band_id": r["band_id"],
            "genre": r["genre"],
            "style": r["style"],
            "venue": r["venue"],
            "instruments": json.loads(r["instruments_json"] or "[]"),
            "visible_musicians": json.loads(r["visible_musicians_json"] or "[]"),
            "vocal_mode": r["vocal_mode"],
            "bpm": r["bpm"],
            "tempo_character": r["tempo_character"],
            "motion_intensity": r["motion_intensity"],
            "framing": r["framing"],
            "width": r["width"],
            "height": r["height"],
            "aspect": r["aspect"],
            "format": r["format"],
            "fps": r["fps"],
            "duration_seconds": r["duration_seconds"],
            "model": r["model"],
            "prompt": r["prompt"],
            "seed": r["seed"],
            "sha256": r["sha256"],
            "accepted": bool(r["accepted"]),
            "file_relpath": r["file_relpath"],
            "file_path": str(fp),
            "thumb_path": str(tp) if (tp and tp.exists()) else None,
            "created_at": r["created_at"],
            "meta": json.loads(r["meta_json"] or "{}"),
            "usage_history": usages if usages is not None else [],
        }

    def list_clips(
        self,
        *,
        band_id: str | None = None,
        aspect: str | None = None,
        venue: str | None = None,
        vocal_mode: str | None = None,
        accepted_only: bool = False,
        search: str = "",
    ) -> list[dict]:
        clauses, params = [], []
        if band_id:
            clauses.append("band_id = ?")
            params.append(band_id)
        if aspect:
            clauses.append("aspect = ?")
            params.append(aspect)
        if venue:
            clauses.append("venue = ?")
            params.append(venue)
        if vocal_mode:
            clauses.append("vocal_mode = ?")
            params.append(vocal_mode)
        if accepted_only:
            clauses.append("accepted = 1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._conn() as con:
            rows = con.execute(f"SELECT * FROM clips {where} ORDER BY created_at DESC", params).fetchall()
            urows = con.execute("SELECT clip_id, project_id, project_clip_id, used_at FROM usage_history").fetchall()
        by_cid: dict[str, list[dict]] = {}
        for u in urows:
            by_cid.setdefault(u["clip_id"], []).append({
                "project_id": u["project_id"], "project_clip_id": u["project_clip_id"], "used_at": u["used_at"]
            })
        out = [self._clip_row(r, by_cid.get(r["clip_id"], [])) for r in rows]
        if search and search.strip():
            q = search.strip().lower()
            out = [
                c for c in out
                if q in c["clip_id"].lower() or q in c["genre"].lower() or q in c["style"].lower()
                or q in c["prompt"].lower() or q in c["framing"].lower()
                or any(q in i.lower() for i in c["instruments"])
            ]
        return out

    def set_accepted(self, clip_id: str, accepted: bool) -> dict | None:
        with self._conn() as con:
            con.execute("UPDATE clips SET accepted = ? WHERE clip_id = ?", (1 if accepted else 0, clip_id))
        return self.get_clip(clip_id)

    def usages_of(self, clip_id: str) -> list[str]:
        with self._conn() as con:
            rows = con.execute("SELECT DISTINCT project_id FROM usage_history WHERE clip_id = ?", (clip_id,)).fetchall()
        return [r["project_id"] for r in rows]

    def record_usage(self, clip_id: str, project_id: str, project_clip_id: str = ""):
        with self._conn() as con:
            con.execute(
                "INSERT INTO usage_history (clip_id, project_id, project_clip_id, used_at) VALUES (?, ?, ?, ?)",
                (clip_id, str(project_id), str(project_clip_id or ""), _now()),
            )

    def link_to_project(self, clip_id: str, dest_path: str | Path, project_id: str, project_clip_id: str = "") -> dict:
        """Link a bank clip into a project using a hardlink (no duplicate storage) and record usage."""
        c = self.get_clip(clip_id)
        if not c:
            raise FileNotFoundError(f"Brak klipu w ClipBank: {clip_id}")
        src = Path(c["file_path"])
        if not src.exists():
            raise FileNotFoundError(f"Brak pliku źródłowego w ClipBank: {src}")
        mode = _safe_link_or_copy(src, Path(dest_path))
        self.record_usage(clip_id, project_id, project_clip_id)
        return {"clip_id": clip_id, "dest_path": str(dest_path), "link_mode": mode, "sha256": c["sha256"]}

    def delete_clip(self, clip_id: str, force: bool = False) -> bool:
        c = self.get_clip(clip_id)
        if not c:
            return False
        used_by = self.usages_of(clip_id)
        if used_by and not force:
            raise ClipInUseError(clip_id, used_by)
        with self._conn() as con:
            con.execute("DELETE FROM usage_history WHERE clip_id = ?", (clip_id,))
            con.execute("DELETE FROM clips WHERE clip_id = ?", (clip_id,))
        for p in (Path(c["file_path"]), self.root / "metadata" / f"{clip_id}.json",
                  Path(c["thumb_path"]) if c.get("thumb_path") else None):
            if p and p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
        return True

    # ------------------------------------------------------------------ matching
    def select_band(
        self,
        *,
        aspect: str,
        genre: str = "",
        style: str = "",
        instruments: list[str] | None = None,
        venues: list[str] | None = None,
    ) -> dict | None:
        """Auto-select the single best matching band in ClipBank (never mixes musicians across bands)."""
        if aspect not in VALID_ASPECTS:
            return None
        bands = self.list_bands()
        if not bands:
            return None
        g_toks = _tokens(genre)
        s_toks = _tokens(style)
        i_set = {x.lower() for x in (instruments or [])}
        best, best_score = None, -1.0
        for b in bands:
            avail = self.list_clips(band_id=b["band_id"], aspect=aspect, vocal_mode="no_vocals", accepted_only=True)
            if not avail:
                continue
            if venues:
                avail_v = [c for c in avail if c["venue"] in venues]
                if not avail_v:
                    continue
            score = 0.0
            bg = _tokens(b["genre"])
            bs = _tokens(b["style"])
            if g_toks and bg:
                score += 3.0 * len(g_toks & bg) / max(1, len(g_toks | bg))
            if s_toks and bs:
                score += 2.0 * len(s_toks & bs) / max(1, len(s_toks | bs))
            bi = {str(x.get("role") or x.get("description_en") or "").lower() for x in b.get("instruments") or []}
            if i_set and bi:
                score += 2.0 * sum(1 for x in i_set if any(x in y or y in x for y in bi)) / max(1, len(i_set))
            score += min(2.0, 0.25 * len(avail))
            if score > best_score:
                best_score = score
                best = b
        return best

    def match_clips(
        self,
        *,
        aspect: str,
        band_id: str | None = None,
        venue: str | None = None,
        genre: str = "",
        style: str = "",
        instruments: list[str] | None = None,
        framing: str | None = None,
        bpm: float | None = None,
        motion_intensity: str | None = None,
        min_duration: float = 0.0,
        exclude_clip_ids: set[str] | None = None,
        project_id: str | None = None,
        limit: int = 10,
    ) -> list[dict]:
        """Find best matching universal (``no_vocals``, accepted) clips for a single band and exact orientation.

        NEVER crosses 16:9 / 9:16 boundaries and NEVER mixes musicians from different bands.
        """
        if aspect not in VALID_ASPECTS:
            return []
        if not band_id or band_id == "auto":
            b = self.select_band(aspect=aspect, genre=genre, style=style, instruments=instruments,
                                 venues=[venue] if venue else None)
            if not b:
                return []
            band_id = b["band_id"]

        cands = self.list_clips(
            band_id=band_id,
            aspect=aspect,
            venue=venue,
            vocal_mode="no_vocals",
            accepted_only=True,
        )
        excl = set(exclude_clip_ids or ())
        g_toks = _tokens(genre)
        s_toks = _tokens(style)
        i_set = {x.lower() for x in (instruments or [])}

        scored = []
        for c in cands:
            if c["clip_id"] in excl:
                continue
            if min_duration and c["duration_seconds"] > 0 and c["duration_seconds"] + 0.1 < min_duration:
                continue
            if not Path(c["file_path"]).exists():
                continue
            sc = 10.0  # base score for exact band + aspect + venue + no_vocals + accepted
            if framing and c["framing"] == framing:
                sc += 3.0
            cg = _tokens(c["genre"])
            if g_toks and cg:
                sc += 2.5 * len(g_toks & cg) / max(1, len(g_toks | cg))
            cs = _tokens(c["style"])
            if s_toks and cs:
                sc += 1.5 * len(s_toks & cs) / max(1, len(s_toks | cs))
            ci = {x.lower() for x in c["instruments"]}
            if i_set and ci:
                sc += 2.0 * len(i_set & ci) / max(1, len(i_set | ci))
            if bpm and c["bpm"]:
                diffs = [abs(c["bpm"] * k - bpm) / max(1.0, bpm) for k in (0.5, 1.0, 2.0)]
                best_d = min(diffs)
                sc += max(-1.5, 2.0 * (1.0 - min(1.0, best_d / 0.20)))
            if motion_intensity and c["motion_intensity"] == motion_intensity:
                sc += 1.0
            # Avoid unnecessary repetition in the same project
            if project_id:
                proj_uses = sum(1 for u in c["usage_history"] if u["project_id"] == project_id)
                sc -= 2.0 * proj_uses
            scored.append((sc, c))

        scored.sort(key=lambda x: (-x[0], x[1]["clip_id"]))
        return [{**c, "match_score": round(sc, 3)} for sc, c in scored[:limit]]

    def propose_from_project(self, project_dir: str | Path) -> list[dict]:
        """Return accepted non-vocal band clips in a project that are not yet in the global bank."""
        pdir = Path(project_dir)
        va_p = pdir / "assets" / "video_assets.json"
        if not va_p.exists():
            return []
        try:
            va = json.loads(va_p.read_text(encoding="utf-8"))
        except Exception:
            return []
        with self._conn() as con:
            existing_shas = {r["sha256"] for r in con.execute("SELECT sha256 FROM clips").fetchall()}
        videos = va.get("videos") or {}
        out = []
        for cid, cmeta in (va.get("clips") or {}).items():
            if not cmeta.get("accepted"):
                continue
            vid = cmeta.get("chosen")
            vrec = videos.get(vid) if vid else None
            if not vrec or not vrec.get("path"):
                continue
            kind = vrec.get("shot_kind") or "narrative"
            if kind == "narrative":
                continue
            vmode = vrec.get("vocal_mode") or "no_vocals"
            if vmode != "no_vocals" or vrec.get("audio_binding"):
                continue
            vp = pdir / vrec["path"]
            if not vp.exists():
                continue
            sha = vrec.get("sha256") or paths.sha256_file(vp)
            if sha in existing_shas:
                continue
            out.append({
                "project_clip_id": cid,
                "video_path": str(vp),
                "venue": "concert" if kind == "performance_concert" else "studio",
                "vocal_mode": "no_vocals",
                "model": vrec.get("generator") or "",
                "prompt": vrec.get("prompt") or "",
                "seed": vrec.get("seed"),
                "sha256": sha,
            })
        return out


def default_bank() -> ClipBank:
    return ClipBank(paths.CLIP_BANK)
