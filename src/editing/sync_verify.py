"""VClipMk 1.0.20: absolute Lip-Sync (LTX A2V) synchronisation — anchors, plan validation and render measurement.

An A2V take is generated from the vocal fragment that starts at ``lipsync.audio_start_s`` of the ORIGINAL song
(``offset_ms`` only shifts the conditioning audio and is a deliberate correction baked into the take). Frame ``k`` of
the take therefore belongs at song time ``audio_start_s + k / fps_src``. In the montage every shot that shows the
take is a fixed anchor on the song axis:

    shot.start - source_in / fps_src == audio_start_s     (|error| <= 1 output frame)
    speed == 1.0, shot inside [audio_start_s, audio_end_s], no source clamping

Three layers use this module:

* :func:`lock_anchors` — re-derives ``source_in`` / ``speed`` of every anchored shot from its binding (the montage
  between anchors is free; the anchors never move with intensity, cut dragging or manual trims);
* :func:`validate_plan` — final plan check before export (the export is refused on any violation);
* :func:`validate_render_graph` / :func:`measure_render_sync` — the real FFmpeg parameters and the rendered file
  (frame matching of the output against the A2V take, plus audio offset of the output track).
"""
from __future__ import annotations

import math
import subprocess
from fractions import Fraction
from pathlib import Path

from src.editing import timeline as TL

TOL_FRAMES = 1.0


def anchors_from_assets(video_assets: dict | None) -> dict:
    """{clip_id: {"audio_start_s", "audio_end_s", "version_id", "engine", "offset_ms"}} of active Lip-Sync takes."""
    va = video_assets or {}
    out = {}
    for cid, c in (va.get("clips") or {}).items():
        v = (va.get("videos") or {}).get(c.get("chosen")) or {}
        ls = v.get("lipsync") or {}
        if ls.get("active") and ls.get("audio_start_s") is not None:
            out[cid] = {"audio_start_s": float(ls["audio_start_s"]),
                        "audio_end_s": float(ls["audio_end_s"]) if ls.get("audio_end_s") is not None else None,
                        "version_id": v.get("version_id"), "engine": ls.get("engine"),
                        "offset_ms": float(ls.get("offset_ms") or 0.0), "num_frames": v.get("num_frames"),
                        "fps": v.get("fps_rational") or "24/1"}
    return out


def _src_fps(shot, probes, cid, default):
    probe = (probes or {}).get(cid) or {}
    return TL.parse_rational((probe.get("video") or {}).get("fps_rational") or shot.get("source_fps") or default)


def _src_total(probes, cid, anchor):
    probe = (probes or {}).get(cid) or {}
    n = (probe.get("video") or {}).get("num_frames") or (anchor or {}).get("num_frames")
    return int(n) if n else None


def _first_src(frame: int, a: dict, sf: Fraction, t_fps: Fraction) -> int:
    return int(math.floor((Fraction(int(frame)) / t_fps - Fraction(str(a["audio_start_s"]))) * sf + Fraction(1, 2)))


def take_coverage(a: dict, probes: dict | None, cid: str, fps) -> tuple[int, int] | None:
    """[first, last) output frames of the song axis on which the take can be shown without clamping."""
    t_fps = TL.parse_rational(fps)
    total = _src_total(probes, cid, a)
    if not total:
        return None
    sf = _src_fps({}, probes, cid, t_fps)
    f0 = int(math.ceil(Fraction(str(a["audio_start_s"])) * t_fps)) - 2
    while _first_src(f0, a, sf, t_fps) < 0:
        f0 += 1
    f1 = int(math.floor((Fraction(str(a["audio_start_s"])) + Fraction(total) / sf) * t_fps)) + 2
    while f1 > f0 and _first_src(f0, a, sf, t_fps) + TL.map_source_frames_for_output(f1 - f0, t_fps, sf, 1.0) > total:
        f1 -= 1
    return f0, f1


def fit_anchors(shots: list[dict], anchors: dict, probes: dict | None, fps) -> tuple[list[dict], list[str]]:
    """Keep every anchored shot inside the song range its take covers: a head / tail outside the take goes to the
    neighbouring non-anchor shot (the cut moves, the anchor never slides along the song). Works on frame bounds of
    a contiguous shot list; times are recomputed by the caller."""
    notes = []
    out = [dict(s) for s in shots]
    for i, s in enumerate(out):
        cid = s.get("clip_id")
        a = anchors.get(cid)
        cov = take_coverage(a, probes, cid, fps) if a else None
        if not cov:
            continue
        sf0, ef0 = int(s["start_frame"]), int(s["end_frame"])
        if sf0 < cov[0] and i > 0 and not (out[i - 1].get("clip_id") in anchors or out[i - 1].get("locked")) \
                and cov[0] < ef0:
            out[i - 1]["end_frame"] = s["start_frame"] = cov[0]
            notes.append(f"{cid}: początek ujęcia przesunięto na {cov[0]} kl. (początek ujęcia A2V), cięcie zamiast "
                         "przesunięcia obrazu względem wokalu.")
        if ef0 > cov[1] and i + 1 < len(out) and not (out[i + 1].get("clip_id") in anchors or out[i + 1].get("locked")) \
                and cov[1] > int(s["start_frame"]):
            out[i + 1]["start_frame"] = s["end_frame"] = cov[1]
            notes.append(f"{cid}: koniec ujęcia przesunięto na {cov[1]} kl. (koniec ujęcia A2V).")
    return out, notes


def lock_anchors(shots: list[dict], anchors: dict, probes: dict | None, fps) -> list[dict]:
    """Return shots where every shot of an anchored clip has ``source_in`` derived from the song axis and speed 1.0.
    Nothing else changes (the cuts between anchors are free)."""
    t_fps = TL.parse_rational(fps)
    out = []
    for sh in shots:
        s = dict(sh)
        cid = s.get("orig_clip_id") or s.get("clip_id")
        a = anchors.get(cid)
        if a:
            sf = _src_fps(s, probes, cid, t_fps)
            t0 = Fraction(int(s["start_frame"])) / t_fps
            want = (t0 - Fraction(str(a["audio_start_s"]))) * sf
            sin = int(math.floor(want + Fraction(1, 2)))
            dur_f = int(s["end_frame"]) - int(s["start_frame"])
            req = TL.map_source_frames_for_output(dur_f, t_fps, sf, speed=1.0)
            s.update(speed=1.0, audio_locked=True, vocal_anchor=True, source_in_frame=sin, source_out_frame=sin + req,
                     source_fps=TL.fps_to_str(sf), source_in=TL.frame_to_float(max(sin, 0), sf, 4),
                     source_out=TL.frame_to_float(max(sin + req, 0), sf, 4), audio_sync_offset_frames=0,
                     a2v_anchor_s=round(float(a["audio_start_s"]), 4))
            s.pop("manual_trim", None)
        out.append(s)
    return out


def validate_plan(plan: dict, anchors: dict, probes: dict | None = None, song_sha256: str | None = None,
                  tol_frames: float = TOL_FRAMES) -> dict:
    """Final check of the plan the renderer gets. ``issues`` non-empty -> the export must not start."""
    fps = TL.parse_rational((plan.get("video") or {}).get("fps_rational") or 24)
    issues, rows = [], []
    for sh in plan.get("shots") or []:
        cid = sh.get("orig_clip_id") or sh.get("clip_id")
        a = anchors.get(cid)
        if not a:
            continue
        sf = _src_fps(sh, probes, cid, fps)
        start_s = Fraction(int(sh["start_frame"])) / fps
        end_s = Fraction(int(sh["end_frame"])) / fps
        sin = int(sh.get("source_in_frame") or 0)
        song_at_first = Fraction(str(a["audio_start_s"])) + Fraction(sin) / sf
        err_frames = float((start_s - song_at_first) * fps)
        speed = float(sh.get("speed") or 1.0)
        total = _src_total(probes, cid, a)
        req = TL.map_source_frames_for_output(int(sh["end_frame"]) - int(sh["start_frame"]), fps, sf, speed=1.0)
        row = {"shot_id": sh.get("id"), "clip_id": cid, "version_id": a.get("version_id"),
               "timeline_s": [round(float(start_s), 4), round(float(end_s), 4)], "source_in_frame": sin,
               "source_out_frame": sin + req, "speed": speed, "anchor_s": a["audio_start_s"],
               "error_frames": round(err_frames, 3), "transition_in": (sh.get("transition_in") or {}).get("type"),
               "transition_out": (sh.get("transition_out") or {}).get("type")}
        rows.append(row)
        why = []
        if abs(err_frames) > tol_frames + 1e-6:
            why.append(f"przesunięcie {err_frames:+.2f} kl. względem audio")
        if abs(speed - 1.0) > 1e-6:
            why.append(f"prędkość {speed:.3f}×")
        if sin < 0 or (total and sin + req > total):
            why.append(f"zakres źródła {sin}–{sin + req} poza ujęciem A2V (0–{total} kl.)")
        if a.get("audio_end_s") is not None and float(end_s) > a["audio_end_s"] + float(1 / fps) + 1e-6:
            why.append(f"koniec {float(end_s):.3f}s po końcu fragmentu A2V {a['audio_end_s']:.3f}s")
        if why:
            issues.append({**row, "kind": "a2v_anchor_desync",
                           "message_pl": f"{sh.get('id')} ({cid}): " + "; ".join(why)})
    return {"pass": not issues, "checked_shots": len(rows), "anchored_clips": sorted({r["clip_id"] for r in rows}),
            "max_abs_error_frames": round(max((abs(r["error_frames"]) for r in rows), default=0.0), 3),
            "rows": rows, "issues": issues}


def validate_render_graph(plan: dict, bundle, anchors: dict, width: int, height: int, fit_mode: str = "crop",
                          segments: list[dict] | None = None) -> dict:
    """Real FFmpeg parameters: build the very filter graph the renderer uses and read back, for every anchored shot,
    the input file, its ``trim=start_frame`` and the source frame that lands on the shot's first output frame.

    ``plan`` is the plan handed to the renderer: either the P6 plan (inputs = the A2V takes) or the P7 derived plan
    (inputs = postprocessed segments; ``segments`` maps each segment frame back to the take's source position)."""
    from src.editing import renderer as REND
    from src.editing import transitions as TR
    fps = TL.parse_rational((plan.get("video") or {}).get("fps_rational") or 24)
    inputs, script, total, _ = REND.build_render_graph(plan["shots"], bundle, plan, width, height, fps, fit_mode)
    lines = script.split(";\n")
    resolved, _ = TR.validate_and_resolve_transitions(plan["shots"], bundle.clip_probes, fps, auto_clamp=True)
    pos_by_seg = {g["seg_id"]: g["positions"] for g in (segments or [])}
    in_files = [inputs[i + 1] for i in range(0, len(inputs) - 1, 2) if inputs[i] == "-i"]
    rows, issues = [], []
    for idx, sh in enumerate(resolved):
        cid = sh.get("orig_clip_id") or sh.get("clip_id")
        a = anchors.get(cid)
        if not a:
            continue
        chain = lines[idx]
        trim0 = int(chain.split("trim=start_frame=")[1].split(":")[0])
        probe = bundle.clip_probes.get(sh.get("clip_id")) or {}
        sf = TL.parse_rational((probe.get("video") or {}).get("fps_rational") or fps)
        h_b = int(sh.get("render_handle_before") or 0)
        h_b_src = TL.map_source_frames_for_output(h_b, fps, sf, speed=float(sh.get("speed") or 1.0)) if h_b else 0
        first_in_input = trim0 + h_b_src
        positions = pos_by_seg.get(sh.get("clip_id"))
        take_frame = positions[first_in_input] if positions is not None and first_in_input < len(positions) else \
            float(first_in_input)
        take_fps = float(TL.parse_rational(a.get("fps") or "24/1"))
        song = a["audio_start_s"] + take_frame / take_fps
        err = (float(sh["start_frame"]) / float(fps) - song) * float(fps)
        speed_f = [x for x in chain.split(",") if x.startswith("setpts=PTS/")]
        row = {"shot_id": sh.get("id"), "clip_id": cid, "input_index": idx,
               "ffmpeg_input": Path(in_files[idx]).name if idx < len(in_files) else None,
               "ffmpeg_trim": chain.split(",setpts=")[0], "ffmpeg_speed_filter": speed_f[0] if speed_f else None,
               "head_handle_frames": h_b, "take_source_frame_at_shot_start": round(take_frame, 3),
               "timeline_frame": int(sh["start_frame"]), "song_time_of_take_frame": round(song, 4),
               "error_frames": round(err, 3)}
        rows.append(row)
        if abs(err) > TOL_FRAMES + 1e-6 or speed_f:
            issues.append({**row, "message_pl": f"FFmpeg: {sh.get('id')} ({cid}) przesunięty o {err:+.2f} kl."
                                                 + (" i ma zmienioną prędkość" if speed_f else "")})
    return {"pass": not issues, "rows": rows, "issues": issues, "total_frames": total, "filter_lines": len(lines)}


# ---------------------------------------------------------------- measurement on the rendered file
def _decode_gray(path, w, h, start_s=None, frames=None, vf_pre=None):
    import numpy as np
    cmd = ["ffmpeg", "-v", "error"]
    if start_s is not None:
        cmd += ["-ss", f"{max(0.0, start_s):.6f}"]
    cmd += ["-i", str(path)]
    vf = (vf_pre + "," if vf_pre else "") + f"scale={w}:{h}:flags=area,format=gray"
    cmd += ["-vf", vf]
    if frames:
        cmd += ["-frames:v", str(int(frames))]
    cmd += ["-f", "rawvideo", "-pix_fmt", "gray", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = len(raw) // (w * h)
    return np.frombuffer(raw[: n * w * h], dtype=np.uint8).reshape(n, h, w).astype("float32")


def measure_render_sync(output_path, plan: dict, clip_paths: dict, anchors: dict, out_w: int, out_h: int,
                        search: int = 6, small_w: int = 90) -> dict:
    """Match the rendered frames of every anchored shot against the frames of its A2V take: the offset with the
    lowest error is the real drift (frames). Transition frames are skipped (blended pictures)."""
    import numpy as np
    fps = TL.parse_rational((plan.get("video") or {}).get("fps_rational") or 24)
    small_h = int(round(small_w * out_h / out_w / 2) * 2)
    geo = f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={out_w}:{out_h}"
    cache, rows = {}, []
    for sh in plan.get("shots") or []:
        cid = sh.get("orig_clip_id") or sh.get("clip_id")
        a = anchors.get(cid)
        if not a or not clip_paths.get(cid):
            continue
        if cid not in cache:
            cache[cid] = _decode_gray(clip_paths[cid], small_w, small_h, vf_pre=geo)
        src = cache[cid]
        sf0, ef0 = int(sh["start_frame"]), int(sh["end_frame"])
        skip_a = int((sh.get("transition_in") or {}).get("duration_frames") or 0)
        skip_b = int((sh.get("transition_out") or {}).get("duration_frames") or 0)
        a0, b0 = sf0 + skip_a + 1, ef0 - skip_b - 1
        if b0 - a0 < 6:
            rows.append({"shot_id": sh.get("id"), "clip_id": cid, "status": "too_short"})
            continue
        out = _decode_gray(output_path, small_w, small_h, start_s=float(a0 / fps), frames=b0 - a0)
        take_fps = TL.parse_rational(a.get("fps") or "24/1")
        exp_src = (Fraction(a0) / fps - Fraction(str(a["audio_start_s"]))) * take_fps
        exp_src0 = int(math.floor(exp_src + Fraction(1, 2)))
        # output frame i shows song time (a0 + i) / fps -> take frame exp_src + i * take_fps / fps (an interpolated
        # export, e.g. 48 fps, steps through the 24 fps take every second frame)
        # (a frame stays on screen until the next one: floor; +0.01 absorbs the 4-decimal rounding of the anchor)
        base = np.floor(float(exp_src) + np.arange(len(out)) * float(take_fps / fps) + 0.01).astype(int)
        errs = {}
        for d in range(-search, search + 1):
            idx = base + d
            ok = (idx >= 0) & (idx < len(src))
            if ok.sum() < max(6, len(out) // 2):
                continue
            errs[d] = float(np.mean((out[ok] - src[idx[ok]]) ** 2))
        if not errs:
            rows.append({"shot_id": sh.get("id"), "clip_id": cid, "status": "no_overlap"})
            continue
        best = min(errs, key=errs.get)
        others = [v for k, v in errs.items() if abs(k - best) >= 2]
        conf = (min(others) / max(errs[best], 1e-6)) if others else 1.0
        rows.append({"shot_id": sh.get("id"), "clip_id": cid, "frames_compared": int(len(out)),
                     "expected_source_frame": exp_src0, "measured_drift_frames": best,
                     "mse_best": round(errs[best], 2), "mse_at_zero": round(errs.get(0, float("nan")), 2),
                     "confidence": round(conf, 2), "status": "ok" if abs(best) <= TOL_FRAMES else
                     ("desync" if conf >= 1.3 else "ambiguous")})
    measured = [r for r in rows if "measured_drift_frames" in r]
    bad = [r for r in measured if r["status"] == "desync"]
    return {"pass": not bad, "shots": rows, "max_abs_drift_frames": max((abs(r["measured_drift_frames"]) for r in measured
                                                                          if r["status"] != "ambiguous"), default=0),
            "desync": bad}


def measure_audio_offset(output_path, song_path, at_s: float = 30.0, dur_s: float = 8.0, sr: int = 8000,
                         max_lag_ms: float = 250.0) -> dict:
    """Cross-correlate the exported audio with the original song (same window): lag in ms (0 = in place)."""
    import numpy as np

    def pcm(p):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at_s:.3f}", "-t", f"{dur_s:.3f}", "-i", str(p), "-ac", "1",
                              "-ar", str(sr), "-f", "f32le", "-"], capture_output=True, check=True).stdout
        return np.frombuffer(raw, dtype=np.float32)
    x, y = pcm(output_path), pcm(song_path)
    n = min(len(x), len(y))
    x, y = x[:n] - x[:n].mean(), y[:n] - y[:n].mean()
    m = int(sr * max_lag_ms / 1000)
    best, best_v = 0, -1e30
    for lag in range(-m, m + 1):
        v = float(np.dot(x[max(0, lag): n + min(0, lag)], y[max(0, -lag): n - max(0, lag)]))
        if v > best_v:
            best, best_v = lag, v
    return {"lag_ms": round(1000.0 * best / sr, 3), "window_s": [at_s, at_s + dur_s]}
