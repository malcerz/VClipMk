"""Real-time preview helper & selective proxy cache on J: (P6 §11).

Design (§11):
  * Original audio is ALWAYS the master clock.
  * Simple cuts, subtitle overlays, and basic clip scrubbing work immediately
    without waiting for a full render.
  * When a shot has a complex transition (``xfade``) or playback speed != 1.0
    or color grading, generates a lightweight proxy clip ONLY for that changed
    segment inside ``J:\\VClipMk\\projects\\<proj>\\editing\\preview_cache\\``,
    keyed by SHA-256 of its exact parameters so untouched segments reuse cache!
"""
import hashlib
import json
import os
import subprocess
from pathlib import Path

from src import paths
from src.editing import color as COL
from src.editing import normalize as NORM
from src.editing import timeline as TL
from src.editing import transitions as TR


class PreviewCache:
    """Per-project preview proxy cache stored strictly inside J:\\VClipMk."""

    def __init__(self, project_dir: str | Path):
        self.pdir = Path(project_dir)
        self.cache_dir = paths.ensure_inside(self.pdir / "editing" / "preview_cache", "cache podglądu")
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _hash_key(payload: dict) -> str:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def shot_needs_proxy(self, shot: dict, color_enabled: bool = False) -> bool:
        """Simple direct cuts at 1.0x speed play directly from source clip without proxy!"""
        tin = shot.get("transition_in") or {}
        tout = shot.get("transition_out") or {}
        if TR.is_xfade(tin.get("type")) and int(tin.get("duration_frames") or 0) > 0:
            return True
        if tin.get("type") == "fade_in" and int(tin.get("duration_frames") or 0) > 0:
            return True
        if tout.get("type") == "fade_out" and int(tout.get("duration_frames") or 0) > 0:
            return True
        if abs(float(shot.get("speed") or 1.0) - 1.0) > 1e-3:
            return True
        if color_enabled:
            c = shot.get("color") or {}
            if (
                abs(float(c.get("brightness", 0.0))) > 1e-3
                or abs(float(c.get("contrast", 1.0)) - 1.0) > 1e-3
                or abs(float(c.get("saturation", 1.0)) - 1.0) > 1e-3
            ):
                return True
        return False

    def render_shot_proxy(
        self,
        shot: dict,
        prev_shot: dict | None,
        bundle,
        plan: dict,
        preview_w: int = 640,
        preview_h: int = 360,
    ) -> Path | None:
        """Render or reuse a fast proxy MP4 for ONE changed shot (including its incoming transition)."""
        cid = shot.get("clip_id")
        vp = bundle.clip_paths.get(cid) if cid else None
        probe = bundle.clip_probes.get(cid) if cid else None
        if not vp or not vp.exists() or not probe or not probe.get("video"):
            return None

        t_fps = TL.parse_rational((plan.get("video") or {}).get("fps_rational") or 24)
        fit_mode = (plan.get("video") or {}).get("fit_mode") or "crop"
        color_cfg = plan.get("color_grading") or {}
        color_enabled = bool(color_cfg.get("enabled"))
        global_color = color_cfg.get("global") or {}

        tin = shot.get("transition_in") or {}
        has_xf = bool(prev_shot and TR.is_xfade(tin.get("type")) and int(tin.get("duration_frames") or 0) > 0)

        key_data = {
            "clip_id": cid, "clip_mtime": vp.stat().st_mtime_ns,
            "sin": shot.get("source_in_frame"), "sout": shot.get("source_out_frame"),
            "dur_f": int(shot["end_frame"]) - int(shot["start_frame"]),
            "speed": shot.get("speed", 1.0), "tin": tin, "tout": shot.get("transition_out"),
            "color": shot.get("color") if color_enabled else None,
            "gcolor": global_color if color_enabled else None,
            "fit": fit_mode, "fps": TL.fps_to_str(t_fps), "sz": [preview_w, preview_h],
            "prev_cid": prev_shot.get("clip_id") if has_xf and prev_shot else None,
            "prev_sout": prev_shot.get("source_out_frame") if has_xf and prev_shot else None,
        }
        h = self._hash_key(key_data)
        dest = self.cache_dir / f"proxy_{shot['id']}_{h}.mp4"
        if dest.exists() and dest.stat().st_size > 0:
            return dest

        tmp = self.cache_dir / f".proxy_{shot['id']}_{h}_{os.getpid()}.tmp.mp4"
        c_filters = COL.build_color_filters(shot.get("color"), global_color, enabled=color_enabled)

        # Standalone single-shot proxy (or xfade overlap preview)
        sh_copy = dict(shot)
        sh_copy["render_handle_before"] = 0
        sh_copy["render_handle_after"] = 0
        chain, _ = NORM.build_shot_normalize_chain(
            sh_copy, probe, dst_w=preview_w, dst_h=preview_h,
            target_fps=t_fps, fit_mode=fit_mode, color_filters=c_filters,
        )
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(vp),
            "-vf", chain,
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp),
        ]
        from src.process_utils import silent_run
        silent_run(cmd, env=TL.ffmpeg_env(), check=True, timeout=60, capture_output=True, log_module="preview", log_cmd=True)
        os.replace(tmp, dest)
        return dest


def shot_at_time(plan: dict, seconds: float) -> tuple[int, dict | None]:
    """Return ``(index, shot)`` active at ``seconds`` on the master audio timeline."""
    shots = plan.get("shots") or []
    t = max(0.0, float(seconds))
    for idx, s in enumerate(shots):
        if float(s["start"]) <= t < float(s["end"]):
            return idx, s
    if shots and t >= float(shots[-1]["start"]):
        return len(shots) - 1, shots[-1]
    return -1, None


def active_subtitles_at_time(events: list[dict], seconds: float) -> list[dict]:
    """Return subtitle events active at ``seconds`` (exact match with ASS export timing)."""
    t = float(seconds)
    return [ev for ev in events if float(ev["abs_start"]) <= t <= float(ev["abs_end"])]


def source_time_for_timeline_time(shot: dict, timeline_s: float) -> float:
    """Map master audio timeline position to source clip timestamp (respecting playback speed)."""
    offset = max(0.0, float(timeline_s) - float(shot["start"]))
    speed = max(0.1, float(shot.get("speed") or 1.0))
    return float(shot.get("source_in") or 0.0) + offset * speed
