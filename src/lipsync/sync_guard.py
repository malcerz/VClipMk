"""VClipMk 1.0.11: Editing sync guard for Lip-Sync clips (section 9).

Every lip-synced vocal clip is permanently bound to:
- song SHA-256
- audio time range [audio_start_s, audio_end_s]
- source frame range
- model + parameters + approved Lip-Sync version

This guard verifies that montage edits (intensity changes, trims, shifts, speed changes)
never silently break audio-video lip synchronization.
"""
from __future__ import annotations

from typing import Any


def validate_lipsync_bindings(
    plan: dict,
    video_assets: dict | None,
    song_sha256: str | None = None,
    tolerance_s: float = 0.08,
) -> list[dict[str, Any]]:
    """Inspect all shots in ``plan`` and return sync violation records for any lip-synced clip."""
    issues: list[dict[str, Any]] = []
    va = video_assets or {}
    clips = va.get("clips") or {}
    videos = va.get("videos") or {}

    for sh in plan.get("shots") or []:
        cid = sh.get("orig_clip_id") or sh.get("clip_id")
        cslot = clips.get(cid) or {}
        vid = cslot.get("chosen")
        vrec = videos.get(vid) or {}
        ls = vrec.get("lipsync") or cslot.get("lipsync")
        if not ls or not ls.get("active"):
            continue

        shot_id = sh.get("id") or cid
        speed = float(sh.get("speed") or 1.0)
        if abs(speed - 1.0) > 1e-3:
            issues.append({
                "kind": "lipsync_speed_changed",
                "shot_id": shot_id,
                "clip_id": cid,
                "needs_resync": True,
                "message_pl": f"Ujęcie {shot_id} ({cid}) ma zmienioną prędkość ({speed:.2f}×) — narusza synchronizację Lip-Sync.",
            })

        bound_sha = ls.get("song_sha256")
        if song_sha256 and bound_sha and bound_sha != song_sha256:
            issues.append({
                "kind": "lipsync_song_mismatch",
                "shot_id": shot_id,
                "clip_id": cid,
                "needs_resync": True,
                "message_pl": f"Klip Lip-Sync {cid} należy do innego utworu (niezgodny SHA-256) — wymagana ponowna synchronizacja.",
            })

        a0 = ls.get("audio_start_s")
        a1 = ls.get("audio_end_s")
        s0 = float(sh.get("start") or 0.0)
        s1 = float(sh.get("end") or s0)
        src_in = float(sh.get("source_in") or 0.0)
        if a0 is not None and a1 is not None:
            # Effective song timestamp at frame source_in of lipsync.mp4 is (a0 + src_in)
            eff_start = float(a0) + src_in
            if abs(s0 - eff_start) > tolerance_s or s0 < float(a0) - tolerance_s or s1 > float(a1) + tolerance_s:
                issues.append({
                    "kind": "lipsync_time_shifted",
                    "shot_id": shot_id,
                    "clip_id": cid,
                    "needs_resync": True,
                    "bound_range": [float(a0), float(a1)],
                    "shot_range": [round(s0, 3), round(s1, 3)],
                    "message_pl": (
                        f"Ujęcie {shot_id} ({cid}) wykracza poza zsynchronizowany zakres {float(a0):.2f}–{float(a1):.2f}s "
                        f"(oś czasu {s0:.2f}–{s1:.2f}s) — oznaczono do ponownej synchronizacji Lip-Sync "
                        "lub zastąpienia przebitką instrumentalną."
                    ),
                })

    return issues
