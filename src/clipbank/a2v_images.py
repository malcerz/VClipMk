"""VClipMk 1.0.15: accepted A2V start images of a bank band (singer close-ups reused by later productions).

Part of the band definition: ``ClipBank/bands/<band_id>/a2v_start/`` + ``a2v_start.json``. Every picture belongs to
exactly one band — images of different bands are never offered together, so identities cannot be mixed. Own
pictures (for example from Google Flow) can be imported; removing one only drops it from the index.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import src  # noqa: F401
from src import paths
from src.clipbank.references import IMAGE_EXT
from src.clipbank.store import _now, aspect_from_dims

VENUES = {"concert": "Koncert", "studio": "Studio"}
FRAMINGS = {"closeup": "Zbliżenie", "medium_closeup": "Półzbliżenie"}
GENDERS = {"female": "Wokalistka", "male": "Wokalista"}
ORIGINS = {"import": "import", "google_flow": "Google Flow", "project": "zaakceptowany w projekcie"}


def _dir(bank, band_id: str) -> Path:
    if not bank.get_band(band_id):
        raise KeyError(f"Nie ma zespołu {band_id} w Banku klipów.")
    return paths.ensure_inside(bank.root / "bands" / band_id / "a2v_start", "obrazy startowe A2V")


def _index(bank, band_id: str) -> Path:
    return bank.root / "bands" / band_id / "a2v_start.json"


def entries(bank, band_id: str) -> list[dict]:
    """All pictures of the band (with absolute ``path``); missing files are skipped."""
    try:
        rows = json.loads(_index(bank, band_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for r in rows:
        p = bank.root / "bands" / band_id / "a2v_start" / r["file"]
        if p.is_file() and p.resolve().parent == (bank.root / "bands" / band_id / "a2v_start").resolve():
            out.append({**r, "band_id": band_id, "path": str(p)})
    return out


def _save(bank, band_id: str, rows: list[dict]) -> None:
    f = _index(bank, band_id)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps([{k: v for k, v in r.items() if k not in ("path", "band_id")} for r in rows],
                              ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)


def add(bank, band_id: str, source, *, venue: str, framing: str, gender: str, origin: str = "import",
        vocalist_id: str | None = None, accepted: bool = True) -> dict:
    """Copy one picture into the band. Orientation (16:9 / 9:16) is read from the picture; the same picture is
    stored once (SHA-256)."""
    from src.imagegen import imgutil
    src_ = Path(source)
    if venue not in VENUES or framing not in FRAMINGS or gender not in GENDERS:
        raise ValueError("Podaj miejsce (koncert / studio), kadr (zbliżenie / półzbliżenie) i wokalistę / wokalistkę.")
    if not src_.is_file() or src_.suffix.lower() not in IMAGE_EXT:
        raise ValueError(f"To nie jest plik obrazu: {src_.name}")
    try:
        w, h = imgutil.size(src_)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Nie można odczytać obrazu {src_.name}: {e}") from e
    folder = _dir(bank, band_id)
    singers = [m["id"] for m in bank.get_band(band_id).get("lineup") or []
               if m.get("band_role") == "vocalist" and m.get("gender") in (None, gender)]
    if not vocalist_id and len(singers) == 1:
        vocalist_id = singers[0]
    if (vocalist_id and vocalist_id not in singers) or (not vocalist_id and len(singers) > 1):
        raise ValueError("Wskaż wokalistę tego zespołu.")
    sha = paths.sha256_file(src_)
    rows = entries(bank, band_id)
    same = next((r for r in rows if r["sha256"] == sha), None)
    if same:
        return same
    folder.mkdir(parents=True, exist_ok=True)
    name = f"a2v_{gender}_{venue}_{framing}_{sha[:10]}{src_.suffix.lower()}"
    shutil.copy2(src_, folder / name)
    rec = {"vocalist_id": vocalist_id, "file": name, "sha256": sha, "venue": venue, "framing": framing, "gender": gender,
           "aspect": aspect_from_dims(w, h), "width": w, "height": h, "origin": origin, "accepted": bool(accepted),
           "added_at": _now()}
    _save(bank, band_id, rows + [rec])
    return {**rec, "band_id": band_id, "path": str(folder / name)}


def set_accepted(bank, band_id: str, sha256: str, value: bool = True) -> None:
    rows = entries(bank, band_id)
    for r in rows:
        if r["sha256"] == sha256:
            r["accepted"] = bool(value)
    _save(bank, band_id, rows)


def remove(bank, band_id: str, sha256: str) -> None:
    """Drop from the index only; the picture file stays in the band folder."""
    _save(bank, band_id, [r for r in entries(bank, band_id) if r["sha256"] != sha256])


def pick(bank, band_id: str, *, venue: str, aspect: str, gender: str | None = None, framing: str | None = None,
         vocalist_id: str | None = None, preferred=None, used: dict | None = None) -> dict | None:
    """Best accepted picture of THIS band for a shot: venue, orientation and gender must match; the requested
    framing and the least used picture are preferred. ``used`` ({sha: count}) spreads pictures over the shots."""
    used = used if used is not None else {}
    candidates = [m["id"] for m in (bank.get_band(band_id) or {}).get("lineup") or []
                  if m.get("band_role") == "vocalist" and (not gender or m.get("gender") in (None, gender))]
    if candidates and vocalist_id and vocalist_id not in candidates:
        return None
    if len(candidates) > 1 and not vocalist_id:
        return None
    if not vocalist_id and candidates:
        vocalist_id = candidates[0]
    rows = [r for r in entries(bank, band_id)
            if r["accepted"]
            and (not vocalist_id or r.get("vocalist_id") == vocalist_id
                 or (not r.get("vocalist_id") and (not candidates or candidates == [vocalist_id])))
            and r["venue"] == venue and r["aspect"] == aspect
            and (gender not in GENDERS or r["gender"] == gender)]
    if not rows:
        return None
    best = min(rows, key=lambda r: (r["path"] != preferred, used.get(r["sha256"], 0), r["framing"] != framing, r["file"]))
    used[best["sha256"]] = used.get(best["sha256"], 0) + 1
    return best
