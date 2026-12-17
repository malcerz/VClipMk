"""VClipMk 1.0.20: is the chosen film of a clip still made from the CURRENT accepted start image?

Pure standard library (GUI env, ComfyUI env, tests). The truth is the SHA-256 of files, never a sticky flag:

* the start image of a clip = the chosen image of ``clip:<CLIP>:start`` in ``image_assets.json`` — its own SHA-256
  and the SHA-256 of its ``*_video.png`` copy (both are legitimate generator inputs);
* the real source of a film = ``start_frame_sha256`` written by the P5 runner when the film was generated (LTX I2V
  and LTX A2V alike; an A2V take is cropped from exactly that file).

A film whose source SHA-256 is not one of the current image's hashes is *stale*: P5 must regenerate it and the export
must not use it. Bank clips (no start image) and films without a recorded source are never judged.
"""
from __future__ import annotations

REASON_PL = "zmieniono obraz startowy — film powstał z innego obrazu"


def image_hashes(ia: dict | None, clip_id: str, view: str = "start") -> tuple[str | None, set]:
    """(chosen image id, {sha256 of the file, sha256 of its *_video.png copy}) of the clip's start slot."""
    ia = ia or {}
    s = (ia.get("slots") or {}).get(f"clip:{clip_id}:{view}") or {}
    im = (ia.get("images") or {}).get(s.get("chosen")) or {}
    return s.get("chosen"), {im.get("sha256"), (im.get("video_ready") or {}).get("sha256")} - {None}


def clip_currency(ia: dict | None, va: dict | None, clip_id: str) -> dict:
    """``{"current": bool|None, ...}`` — None = nothing to compare (bank clip, no film, no start image)."""
    va = va or {}
    c = (va.get("clips") or {}).get(clip_id) or {}
    v = (va.get("videos") or {}).get(c.get("chosen")) or {}
    image_id, shas = image_hashes(ia, clip_id)
    src = v.get("start_frame_sha256")
    out = {"clip_id": clip_id, "version_id": c.get("chosen"), "image_id": image_id,
           "image_sha256": sorted(shas), "video_source_sha256": src, "locked": bool(c.get("locked")),
           "a2v": bool((v.get("lipsync") or {}).get("active"))}
    if not v or not src or not shas or "clip_bank" in (v.get("generator"), v.get("mode")):
        return {**out, "current": None}
    ok = src in shas
    return {**out, "current": ok, "reason_pl": None if ok else REASON_PL}


def stale_clips(ia: dict | None, va: dict | None, clip_ids=None) -> list[dict]:
    """Every clip (or only ``clip_ids``) whose chosen film was made from another start image."""
    ids = clip_ids if clip_ids is not None else list(((va or {}).get("clips") or {}).keys())
    out = []
    for cid in sorted({c for c in ids if c}):
        r = clip_currency(ia, va, cid)
        if r["current"] is False:
            out.append(r)
    return out


def describe(rows: list[dict], limit: int = 6) -> str:
    return "; ".join(f"{r['clip_id']} (film {r['version_id']} ≠ obraz {r['image_id']})" for r in rows[:limit]) + \
        (" …" if len(rows) > limit else "")
