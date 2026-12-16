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
DETAILS = {"instrument_closeup", "hands", "drums", "single_musician", "gear_detail"}
VALID_STATUSES = ("pending", "accepted", "rejected")
ORIGINS = ("Veo", "Omni", "LTX", "Wan", "import")

# 1.0.11: Optional base vocalist clip categories intended as reusable input for Lip-Sync (MuseTalk).
# Originals in ClipBank are NEVER modified; lip-synced outputs are bound strictly to one song/fragment.
VOCALIST_BASE_CATEGORIES = {
    "vocalist_male_mic": "Wokalista przy mikrofonie (baza Lip-Sync)",
    "vocalist_female_mic": "Wokalistka przy mikrofonie (baza Lip-Sync)",
    "vocalist_male_studio": "Wokalista w studiu (baza Lip-Sync)",
    "vocalist_female_concert": "Wokalistka na koncercie (baza Lip-Sync)",
}
VALID_VOCAL_MODES = ("no_vocals", "lipsync_base")


def detect_origin(model: str = "", source_hint: str = "") -> str:
    """Classify clip origin: Veo / Omni / LTX / Wan / import (import własny)."""
    s = f"{model or ''} {source_hint or ''}".lower()
    if "veo" in s or "google flow" in s or "flow" in s:
        return "Veo"
    if "omni" in s:
        return "Omni"
    if "ltx" in s:
        return "LTX"
    if "wan" in s:
        return "Wan"
    return "import"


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
        from src.process_utils import silent_run
        silent_run(
            ["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", str(video_path),
             "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(thumb_path)],
            env=paths.child_env(), check=True, capture_output=True, log_module="clipbank",
        )
        return thumb_path.exists()
    except Exception:
        return False


def _strip_audio_stream_copy(src: Path, dst: Path) -> bool:
    """Create a working video-only copy with FFmpeg stream copy (zero video recompression)."""
    dst = paths.ensure_inside(dst, "kopia robocza bez audio ClipBank")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp" + dst.suffix)
    try:
        from src.process_utils import silent_run
        silent_run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:v:0",
             "-c:v", "copy", "-an", "-movflags", "+faststart", str(tmp)],
            env=paths.child_env(), check=True, capture_output=True, log_module="clipbank",
        )
        os.replace(tmp, dst)
        return dst.exists()
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return False


def _probe_video(video_path: Path) -> dict:
    try:
        from src.editing import timeline as TL
        pr = TL.probe_media(video_path)
        v = pr.get("video") or {}
        a = pr.get("audio") or {}
        dur_s = (
            v.get("stream_duration")
            or v.get("nominal_duration")
            or pr.get("format_duration")
            or v.get("duration")
            or 0.0
        )
        return {
            "width": int(v.get("width") or 0),
            "height": int(v.get("height") or 0),
            "fps": round(float(TL.parse_rational(v.get("fps_rational") or 24)), 3),
            "duration_seconds": round(float(dur_s), 3),
            "codec": str(v.get("codec") or ""),
            "has_audio": bool(pr.get("has_audio")),
            "audio_codec": str(a.get("codec") or ""),
            "format": video_path.suffix.lstrip(".").lower() or "mp4",
        }
    except Exception:
        return {
            "width": 0, "height": 0, "fps": 24.0, "duration_seconds": 0.0,
            "codec": "", "has_audio": False, "audio_codec": "",
            "format": video_path.suffix.lstrip(".").lower() or "mp4",
        }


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
        for sub in ("bands", "clips/16x9", "clips/9x16", "originals/16x9", "originals/9x16",
                    "thumbnails", "metadata", "Incoming"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.incoming_dir = self.root / "Incoming"

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path))
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self):
        with self._conn() as con:
            con.executescript(SCHEMA_SQL)
            # 1.0.7 non-destructive schema migration for existing SQLite databases
            cols = {r["name"] for r in con.execute("PRAGMA table_info(clips)").fetchall()}
            migrations = [
                ("codec", "TEXT DEFAULT ''"),
                ("origin", "TEXT DEFAULT 'import'"),
                ("status", "TEXT DEFAULT 'accepted'"),
                ("has_original_audio", "INTEGER DEFAULT 0"),
                ("original_relpath", "TEXT DEFAULT ''"),
                ("silent_relpath", "TEXT DEFAULT ''"),
                ("external_id", "TEXT DEFAULT ''"),
                ("musician_refs_json", "TEXT DEFAULT '[]'"),
            ]
            for col, ddl in migrations:
                if col not in cols:
                    con.execute(f"ALTER TABLE clips ADD COLUMN {col} {ddl}")
            bcols = {r["name"] for r in con.execute("PRAGMA table_info(bands)").fetchall()}
            if "references_json" not in bcols:  # 1.0.9 band reference images
                con.execute("ALTER TABLE bands ADD COLUMN references_json TEXT DEFAULT '{}'")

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
            from src.imagegen.assets import AssetStore
            pdir = Path(project_dir)
            store = AssetStore(pdir)
            items = [("char", "characters", m) for m in s["musicians"]]
            items += [("loc", "locations", s[k]) for k in ("concert_stage", "studio") if s.get(k)]
            for kind, folder, item in items:
                target = item["id"]
                for slot in store.data["slots"].values():
                    if slot.get("kind") == kind and slot.get("target") == target and slot.get("accepted"):
                        candidate = store.chosen_path(slot["key"])
                        if candidate and candidate.is_file():
                            refs[target if slot["view"] == "master" else f"{target}_{slot['view']}"] = candidate
                legacy = pdir / "assets" / folder / f"ref_{target}.png"
                if legacy.is_file():
                    refs.setdefault(target, legacy)
        return self.create_band(
            name=name,
            genre=genre or str(prof.get("genre_text") or ""),
            style=style or str(meta.get("performance_style_en") or (bible_data or {}).get("lens_and_texture_en") or ""),
            lineup=s["musicians"],
            instruments=s["instruments"],
            venues={"concert_stage": s.get("concert_stage"), "studio": s.get("studio")},
            refs=refs,
        )

    # ------------------------------------------------------------------ 1.0.9 band references
    def update_band(self, band_id: str, **fields) -> dict:
        """Change a band definition (name, genre, style, lineup, instruments, venues, refs, references)."""
        band = self.get_band(band_id)
        if not band:
            raise KeyError(f"Nie ma zespołu {band_id} w Banku klipów.")
        allowed = ("name", "genre", "style", "lineup", "instruments", "venues", "refs", "references")
        band.update({k: v for k, v in fields.items() if k in allowed and v is not None})
        band["updated_at"] = _now()
        bdir = paths.ensure_inside(self.root / "bands" / band_id, "definicja zespołu")
        bdir.mkdir(parents=True, exist_ok=True)
        rec = {k: band[k] for k in ("band_id", "name", "genre", "style", "lineup", "instruments", "venues", "refs",
                                    "references", "created_at", "updated_at")}
        (bdir / "band.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        with self._conn() as con:
            con.execute(
                """UPDATE bands SET name=?, genre=?, style=?, lineup_json=?, instruments_json=?, venues_json=?,
                   refs_json=?, references_json=?, updated_at=? WHERE band_id=?""",
                (rec["name"], rec["genre"], rec["style"], json.dumps(rec["lineup"], ensure_ascii=False),
                 json.dumps(rec["instruments"], ensure_ascii=False), json.dumps(rec["venues"], ensure_ascii=False),
                 json.dumps(rec["refs"], ensure_ascii=False), json.dumps(rec["references"], ensure_ascii=False),
                 rec["updated_at"], band_id))
        return self.get_band(band_id)

    def set_band_references(self, band_id: str, assignments: dict, replace_slots: bool = True) -> dict:
        """Copy reference pictures into ``bands/<id>/refs`` and rebuild the performers they define.

        ``assignments``: {slot: path | [paths] | None}. A slot given with None / [] is cleared; slots not given are
        kept. One set of references serves 16:9 and 9:16 (the bank stores them per band, never per project)."""
        from src.clipbank import references as R
        band = self.get_band(band_id)
        if not band:
            raise KeyError(f"Nie ma zespołu {band_id} w Banku klipów.")
        rdir = paths.ensure_inside(self.root / "bands" / band_id / "refs", "referencje zespołu")
        rdir.mkdir(parents=True, exist_ok=True)
        refs_now = {k: list(v) for k, v in (band.get("references") or {}).items()}
        for slot, files in (assignments or {}).items():
            if slot not in R.SLOTS:
                raise ValueError(f"Nieznany rodzaj referencji: {slot}")
            files = [files] if isinstance(files, (str, Path)) else list(files or [])
            if slot not in R.MULTI_SLOTS:
                files = files[:1]
            keep = [] if replace_slots else list(refs_now.get(slot) or [])
            for i, f in enumerate(files):
                sp = Path(f)
                try:
                    rel_existing = sp.resolve().relative_to(self.root.resolve()).as_posix()
                except ValueError:
                    rel_existing = None
                if rel_existing and rel_existing.startswith(f"bands/{band_id}/refs/"):
                    keep.append(rel_existing)
                    continue
                if not sp.is_file() or sp.suffix.lower() not in R.IMAGE_EXT:
                    raise ValueError(f"To nie jest plik obrazu: {sp.name}")
                try:  # a broken picture is refused here, not later in the storyboard queue
                    from src.imagegen import imgutil
                    imgutil.size(sp)
                except Exception as e:  # noqa: BLE001
                    raise ValueError(f"Nie można odczytać obrazu referencji {sp.name}: {e}") from e
                n = len(keep)
                dst = rdir / f"ref_{slot}{'' if n == 0 else f'_{n + 1}'}{sp.suffix.lower()}"
                k = 1
                while dst.exists() and dst.read_bytes() != sp.read_bytes():
                    k += 1
                    dst = rdir / f"ref_{slot}_{n + k}{sp.suffix.lower()}"
                if not dst.exists():
                    shutil.copy2(sp, dst)
                keep.append(dst.relative_to(self.root).as_posix())
            if keep:
                refs_now[slot] = keep
            else:
                refs_now.pop(slot, None)
        derived = R.derive_definition(band, refs_now)
        return self.update_band(band_id, references=refs_now, **derived)

    def import_band_references(self, band_id: str, source: str | Path, replace_slots: bool = True) -> dict:
        """Import a folder or ZIP of references (``01_female_vocalist.png``, ``04_drummer.png``, ...)."""
        from src.clipbank import references as R
        found = R.scan_source(source)
        if found["assignments"]:
            band = self.set_band_references(band_id, found["assignments"], replace_slots=replace_slots)
        else:
            band = self.get_band(band_id)
        return {"band": band, "imported": {k: len(v) for k, v in found["assignments"].items()},
                "unrecognized": found["unrecognized"]}

    def band_reference_status(self, band_id: str) -> dict:
        from src.clipbank import references as R
        return R.status(self.get_band(band_id), root=self.root)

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
            "references": json.loads(r["references_json"] or "{}") if "references_json" in r.keys() else {},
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
        allow_pending: bool = False,
        genre: str = "",
        style: str = "",
        instruments: list[str] | None = None,
        visible_musicians: list[str] | None = None,
        musician_refs: list[str] | None = None,
        bpm: float | None = None,
        tempo_character: str = "",
        motion_intensity: str = "medium",
        framing: str = "full_band",
        model: str = "",
        origin: str | None = None,
        external_id: str = "",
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
        thumbnail: bool = True,
    ) -> dict:
        """Add a non-vocal band clip to the global ClipBank.

        * Rejects vocal-synced clips (unknown vocal mode or ``audio_binding`` set).
        * Requires ``accepted=True`` unless ``allow_pending=True`` (used by external/Flow importer,
          which marks clips ``status="pending", accepted=False`` until explicitly approved by the user).
        * If the source clip has an audio stream (e.g. Veo / Google Flow), keeps the original file
          untouched in ``originals/`` and builds a working video-only copy via FFmpeg stream copy
          (``-c:v copy -an``, zero video recompression).
        """
        if not self.get_band(band_id):
            raise ValueError(f"Nieznany zespół w ClipBank: {band_id}")
        if venue not in VALID_VENUES:
            raise ValueError(f"Nieprawidłowe miejsce występu: {venue!r} (wymagane 'concert' lub 'studio').")
        if vocal_mode not in VALID_VOCAL_MODES or audio_binding:
            raise ValueError(
                f"Klip wokalny / zsynchronizowany (vocal_mode={vocal_mode!r}) nie kwalifikuje się do globalnego banku klipów."
            )
        if not accepted and not allow_pending:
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
        declared = (extra_meta or {}).get("aspect")
        if declared and declared != aspect:
            raise ValueError(f"Manifest {declared} ≠ film {aspect}")
        fps_v = float(fps or probed["fps"] or 24.0)
        dur_v = float(duration_seconds or probed["duration_seconds"] or 0.0)
        codec_v = str(probed.get("codec") or "")
        has_audio = bool(probed.get("has_audio"))
        fmt_v = probed["format"] or src.suffix.lstrip(".").lower() or "mp4"
        sha = paths.sha256_file(src)

        # Deduplicate by SHA-256 (across bank or same aspect)
        with self._conn() as con:
            dup = con.execute(
                "SELECT clip_id FROM clips WHERE sha256 = ? AND aspect = ?",
                (sha, aspect),
            ).fetchone()
            if dup:
                existing = self.get_clip(dup["clip_id"])
                if existing:
                    existing["_duplicate"] = True
                return existing

        cid = clip_id or f"CB_{uuid.uuid4().hex[:10].upper()}"
        dst = self.root / "clips" / ASPECT_DIR[aspect] / band_id / f"{cid}.{fmt_v}"
        orig_rel = ""
        silent_rel = ""
        if has_audio:
            # 1.0.7: preserve original untouched, create working video-only copy via stream copy (-c:v copy -an)
            orig_dst = self.root / "originals" / ASPECT_DIR[aspect] / band_id / f"{cid}_orig.{fmt_v}"
            link_mode = _safe_link_or_copy(src, orig_dst)
            orig_rel = orig_dst.relative_to(self.root).as_posix()
            stripped = _strip_audio_stream_copy(orig_dst, dst)
            if not stripped:
                # Fallback: keep linked file if container cannot be stream-copied, mark in meta
                link_mode = _safe_link_or_copy(orig_dst, dst)
            silent_rel = dst.relative_to(self.root).as_posix()
        else:
            link_mode = _safe_link_or_copy(src, dst)
            orig_rel = dst.relative_to(self.root).as_posix()
            silent_rel = orig_rel

        thumb_rel = ""
        thumb_dst = self.root / "thumbnails" / f"{cid}.jpg"
        if thumbnail and _make_thumbnail(dst, thumb_dst):
            thumb_rel = thumb_dst.relative_to(self.root).as_posix()

        band = self.get_band(band_id)
        ts = _now()
        status_v = "accepted" if accepted else "pending"
        origin_v = origin if origin in ORIGINS else detect_origin(model, (extra_meta or {}).get("source_hint", ""))
        meta = {
            **(extra_meta or {}),
            "link_mode": link_mode,
            "source_project": source_project,
            "audio_stripped_stream_copy": bool(has_audio and orig_rel != silent_rel),
            "original_audio_codec": probed.get("audio_codec") or "",
        }
        rec = {
            "clip_id": cid,
            "band_id": band_id,
            "genre": genre or band["genre"],
            "style": style or band["style"],
            "venue": venue,
            "instruments": list(instruments or []),
            "visible_musicians": list(visible_musicians or []),
            "musician_refs": list(musician_refs or []),
            "vocal_mode": vocal_mode,
            "bpm": float(bpm) if bpm is not None else None,
            "tempo_character": tempo_character or "",
            "motion_intensity": motion_intensity or "medium",
            "framing": framing or "full_band",
            "width": w,
            "height": h,
            "aspect": aspect,
            "format": fmt_v,
            "codec": codec_v,
            "fps": round(fps_v, 3),
            "duration_seconds": round(dur_v, 3),
            "model": model or "",
            "origin": origin_v,
            "external_id": external_id or "",
            "prompt": prompt or "",
            "seed": int(seed) if seed is not None else None,
            "sha256": sha,
            "accepted": bool(accepted),
            "status": status_v,
            "has_original_audio": has_audio,
            "file_relpath": dst.relative_to(self.root).as_posix(),
            "original_relpath": orig_rel,
            "silent_relpath": silent_rel,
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
                    file_relpath, thumb_relpath, created_at, meta_json,
                    codec, origin, status, has_original_audio, original_relpath, silent_relpath,
                    external_id, musician_refs_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                           ?, ?, ?, ?, ?, ?, ?, ?)""",
                (cid, band_id, rec["genre"], rec["style"], venue,
                 json.dumps(rec["instruments"], ensure_ascii=False),
                 json.dumps(rec["visible_musicians"], ensure_ascii=False),
                 rec["vocal_mode"], rec["bpm"], rec["tempo_character"], rec["motion_intensity"],
                 rec["framing"], w, h, aspect, fmt_v, rec["fps"], rec["duration_seconds"],
                 rec["model"], rec["prompt"], rec["seed"], sha, 1 if accepted else 0,
                 rec["file_relpath"], thumb_rel, ts, json.dumps(meta, ensure_ascii=False),
                 codec_v, origin_v, status_v, 1 if has_audio else 0, orig_rel, silent_rel,
                 rec["external_id"], json.dumps(rec["musician_refs"], ensure_ascii=False)),
            )
            if source_project:
                con.execute(
                    "INSERT INTO usage_history (clip_id, project_id, project_clip_id, used_at) VALUES (?, ?, ?, ?)",
                    (cid, source_project, (extra_meta or {}).get("project_clip_id", ""), ts),
                )
        out = self.get_clip(cid)
        if out:
            out["_duplicate"] = False
        return out

    def find_by_sha256(self, sha256: str) -> dict | None:
        with self._conn() as con:
            row = con.execute("SELECT clip_id FROM clips WHERE sha256 = ?", (sha256,)).fetchone()
        return self.get_clip(row["clip_id"]) if row else None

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
        keys = set(r.keys())
        fp = self.root / r["file_relpath"]
        tp = (self.root / r["thumb_relpath"]) if r["thumb_relpath"] else None
        orig_rel = r["original_relpath"] if "original_relpath" in keys and r["original_relpath"] else r["file_relpath"]
        silent_rel = r["silent_relpath"] if "silent_relpath" in keys and r["silent_relpath"] else r["file_relpath"]
        accepted = bool(r["accepted"])
        status = (r["status"] if "status" in keys and r["status"] else ("accepted" if accepted else "pending"))
        return {
            "clip_id": r["clip_id"],
            "band_id": r["band_id"],
            "genre": r["genre"],
            "style": r["style"],
            "venue": r["venue"],
            "instruments": json.loads(r["instruments_json"] or "[]"),
            "visible_musicians": json.loads(r["visible_musicians_json"] or "[]"),
            "musician_refs": json.loads(r["musician_refs_json"] or "[]") if "musician_refs_json" in keys else [],
            "vocal_mode": r["vocal_mode"],
            "bpm": r["bpm"],
            "tempo_character": r["tempo_character"],
            "motion_intensity": r["motion_intensity"],
            "framing": r["framing"],
            "width": r["width"],
            "height": r["height"],
            "aspect": r["aspect"],
            "format": r["format"],
            "codec": r["codec"] if "codec" in keys else "",
            "fps": r["fps"],
            "duration_seconds": r["duration_seconds"],
            "model": r["model"],
            "origin": (r["origin"] if "origin" in keys and r["origin"] else detect_origin(r["model"])),
            "external_id": r["external_id"] if "external_id" in keys else "",
            "prompt": r["prompt"],
            "seed": r["seed"],
            "sha256": r["sha256"],
            "accepted": accepted,
            "status": status,
            "has_original_audio": bool(r["has_original_audio"]) if "has_original_audio" in keys else False,
            "file_relpath": r["file_relpath"],
            "file_path": str(fp),
            "original_relpath": orig_rel,
            "original_path": str(self.root / orig_rel),
            "silent_relpath": silent_rel,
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
        status: str | None = None,
        origin: str | None = None,
        genre: str = "",
        instrument: str = "",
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
            clauses.append("accepted = 1 AND status = 'accepted'")
        elif status:
            clauses.append("status = ?")
            params.append(status)
        if origin:
            clauses.append("origin = ?")
            params.append(origin)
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
        if genre and genre.strip():
            gq = genre.strip().lower()
            out = [c for c in out if gq in (c["genre"] or "").lower()]
        if instrument and instrument.strip():
            iq = instrument.strip().lower()
            out = [c for c in out if any(iq in i.lower() for i in c["instruments"]) or iq in (c["framing"] or "").lower()]
        if search and search.strip():
            q = search.strip().lower()
            out = [
                c for c in out
                if q in c["clip_id"].lower() or q in c["genre"].lower() or q in c["style"].lower()
                or q in c["prompt"].lower() or q in c["framing"].lower() or q in (c["origin"] or "").lower()
                or q in (c["external_id"] or "").lower()
                or any(q in i.lower() for i in c["instruments"])
            ]
        return out

    def set_status(self, clip_id: str, status: str) -> dict | None:
        if status not in VALID_STATUSES:
            raise ValueError(f"Nieznany status klipu: {status!r}")
        acc = 1 if status == "accepted" else 0
        with self._conn() as con:
            con.execute("UPDATE clips SET status = ?, accepted = ? WHERE clip_id = ?", (status, acc, clip_id))
        return self.get_clip(clip_id)

    def bulk_set_status(self, clip_ids: list[str], status: str) -> int:
        if status not in VALID_STATUSES:
            raise ValueError(f"Nieznany status klipu: {status!r}")
        cids = [c for c in clip_ids if c]
        if not cids:
            return 0
        acc = 1 if status == "accepted" else 0
        with self._conn() as con:
            con.executemany("UPDATE clips SET status = ?, accepted = ? WHERE clip_id = ?", [(status, acc, c) for c in cids])
        return len(cids)

    def set_accepted(self, clip_id: str, accepted: bool) -> dict | None:
        return self.set_status(clip_id, "accepted" if accepted else "pending")

    def update_clip_metadata(self, clip_id: str, **fields) -> dict | None:
        """Edit clip metadata fields safely and persist to SQLite + JSON sidecar."""
        c = self.get_clip(clip_id)
        if not c:
            return None
        col_map = {
            "band_id": "band_id", "genre": "genre", "style": "style", "venue": "venue",
            "framing": "framing", "bpm": "bpm", "tempo_character": "tempo_character",
            "motion_intensity": "motion_intensity", "model": "model", "origin": "origin",
            "prompt": "prompt", "external_id": "external_id",
        }
        sets, params = [], []
        for k, col in col_map.items():
            if k in fields and fields[k] is not None:
                v = fields[k]
                if k == "venue" and v not in VALID_VENUES:
                    raise ValueError(f"Nieprawidłowe miejsce: {v!r}")
                if k == "band_id" and not self.get_band(v):
                    raise ValueError(f"Nieznany zespół: {v!r}")
                sets.append(f"{col} = ?")
                params.append(v)
        if "instruments" in fields and fields["instruments"] is not None:
            sets.append("instruments_json = ?")
            params.append(json.dumps(list(fields["instruments"]), ensure_ascii=False))
        if "visible_musicians" in fields and fields["visible_musicians"] is not None:
            sets.append("visible_musicians_json = ?")
            params.append(json.dumps(list(fields["visible_musicians"]), ensure_ascii=False))
        if "musician_refs" in fields and fields["musician_refs"] is not None:
            sets.append("musician_refs_json = ?")
            params.append(json.dumps(list(fields["musician_refs"]), ensure_ascii=False))
        if sets:
            params.append(clip_id)
            with self._conn() as con:
                con.execute(f"UPDATE clips SET {', '.join(sets)} WHERE clip_id = ?", params)
        updated = self.get_clip(clip_id)
        if updated:
            meta_p = self.root / "metadata" / f"{clip_id}.json"
            try:
                meta_p.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
        return updated

    def library_stats(self) -> dict:
        """Return ClipBank counts and actual disk size (deduplicated by inode where possible)."""
        with self._conn() as con:
            row = con.execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN status='accepted' THEN 1 ELSE 0 END) AS accepted,
                          SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending,
                          SUM(CASE WHEN status='rejected' THEN 1 ELSE 0 END) AS rejected,
                          SUM(CASE WHEN aspect='16:9' THEN 1 ELSE 0 END) AS c16,
                          SUM(CASE WHEN aspect='9:16' THEN 1 ELSE 0 END) AS c9
                   FROM clips"""
            ).fetchone()
            nbands = con.execute("SELECT COUNT(*) AS n FROM bands").fetchone()["n"]
        seen_inodes = set()
        total_bytes = 0
        for p in self.root.rglob("*"):
            if p.is_file():
                try:
                    st = p.stat()
                    key = (st.st_dev, st.st_ino) if st.st_ino else (str(p), 0)
                    if key not in seen_inodes:
                        seen_inodes.add(key)
                        total_bytes += st.st_size
                except OSError:
                    pass
        return {
            "bands": int(nbands or 0),
            "total_clips": int(row["total"] or 0),
            "accepted": int(row["accepted"] or 0),
            "pending": int(row["pending"] or 0),
            "rejected": int(row["rejected"] or 0),
            "aspect_16_9": int(row["c16"] or 0),
            "aspect_9_16": int(row["c9"] or 0),
            "size_bytes": total_bytes,
            "size_mb": round(total_bytes / (1024 * 1024), 2),
        }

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
        for p in (Path(c["file_path"]),
                  Path(c["original_path"]) if c.get("original_path") else None,
                  self.root / "metadata" / f"{clip_id}.json",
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
            if c["clip_id"] in excl or c["framing"] in DETAILS:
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
