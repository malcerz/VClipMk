"""P7 postprocessing driver: retime + AI upscale / interpolation (cached per shot) + final P6 render.

Pipeline (default order): accepted source fragments -> interpolation inside each shot -> upscaling ->
transitions -> colour -> subtitles/text_overlay at output resolution -> NVENC -> mux original audio -> verify.
Steps 1-3 run in the GPU worker (``src.postprocess.worker``) and are cached per shot under
``projects/<p>/postprocess/cache/<key>.mkv`` (lossless HEVC yuv444p). Steps 4-9 are the unchanged P6 renderer.
Changing subtitles, colour or transitions never re-runs the worker; changing the edit only re-processes the
shots whose source range changed. Cancel = a cancel file the worker checks between frames; finished
segments stay cached, so a resumed run never repeats completed work.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import threading
import time
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

from src import logging_hub as LH
from src import paths
from src.editing import renderer as RND
from src.editing import timeline as TL
from src.editing.validation import load_project_bundle
from src.postprocess import geometry as GEO
from src.postprocess import retime as RT
from src.process_utils import silent_popen, stream_pipe
from src.production import formats as FMT

COMFY_PY = paths.ENVIRONMENTS / "comfyui" / "Scripts" / "python.exe"
WORKER_FORMAT = 3


def ai_available() -> dict:
    """What the postprocess environment can run (checked without importing torch in the GUI process)."""
    models = paths.MODELS / "comfyui"
    site = paths.ENVIRONMENTS / "comfyui" / "Lib" / "site-packages"
    return {
        "worker_env": COMFY_PY.exists(),
        "nvidia_vfx": (site / "nvvfx").exists(),
        "esrgan_x4": (models / "upscale_models" / "RealESRGAN_x4plus.pth").exists(),
        "esrgan_x2": (models / "upscale_models" / "RealESRGAN_x2plus.pth").exists(),
        "esrgan_anime": (models / "upscale_models" / "realesr-animevideov3.pth").exists(),
        "rife": (models / "frame_interpolation" / "rife_v4.26.safetensors").exists(),
        "film": (models / "frame_interpolation" / "film_net_fp16.safetensors").exists(),
    }


def _src_sha(bundle, clip_id: str, path: Path) -> str:
    va = bundle.video_assets or {}
    c = (va.get("clips") or {}).get(clip_id) or {}
    v = (va.get("videos") or {}).get(c.get("chosen")) or {}
    if v.get("sha256"):
        return v["sha256"]
    st = path.stat()
    return f"size{st.st_size}_mtime{int(st.st_mtime)}"


def _versions(settings: dict) -> dict:
    up, it = settings.get("upscaler") or {}, settings.get("interpolator") or {}
    v = {"worker": WORKER_FORMAT}
    if up.get("kind") == "vsr" or it.get("kind") == "vfg":
        v["nvidia_vfx"] = "0.2.0.0"
    if up.get("kind") == "esrgan":
        v["esrgan"] = up.get("model", "RealESRGAN_x4plus.pth")
    if it.get("kind") in ("rife", "film"):
        v["interp_model"] = it.get("model") or it["kind"]
    return v


def needs_worker(settings: dict, plan: dict) -> bool:
    up = (settings.get("upscaler") or {}).get("kind", "lanczos")
    it = (settings.get("interpolator") or {}).get("kind", "none")
    p_fps = TL.parse_rational((plan.get("video") or {}).get("fps_rational") or 24)
    return up not in ("lanczos", "none") or it != "none" or TL.parse_rational(settings.get("fps") or p_fps) != p_fps


class PostprocessCancelled(Exception):
    pass


def _find_image_by_sha(pdir: Path, sha: str | None) -> Path | None:
    if not sha:
        return None
    try:
        ia = json.loads((pdir / "assets" / "image_assets.json").read_text(encoding="utf-8"))
    except Exception:
        return None

    def walk(o):
        if isinstance(o, dict):
            if o.get("sha256") == sha and o.get("path"):
                yield o["path"]
            for v in o.values():
                yield from walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from walk(v)
    for rel in walk(ia):
        f = pdir / rel
        if f.exists():
            return f
    return None


def native_procedural(pdir: Path, bundle, seg: dict, t_fps, cache_dir: Path) -> bool:
    """Re-render a P5 procedural clip directly at the target FPS (original resolution, so the same AI
    upscaler path applies). Updates ``seg`` in place; returns False when the spec / keyframe is unavailable."""
    from src.videogen import procedural as PROC
    va = bundle.video_assets or {}
    c = (va.get("clips") or {}).get(seg["clip_id"]) or {}
    v = (va.get("videos") or {}).get(c.get("chosen")) or {}
    spec = v.get("procedural_spec")
    if not v.get("procedural") or not spec or t_fps.denominator != 1:
        return False
    img = None
    if spec.get("kind") not in ("black", "black_screen", "solid_color", "color", "card", "title"):
        img = _find_image_by_sha(pdir, v.get("start_frame_sha256"))
        if img is None:
            return False
    src_fps = TL.parse_rational(seg["src_fps"])
    dur = Fraction(int(seg["src_frames"])) / src_fps
    key = hashlib.sha256(json.dumps([spec, v.get("start_frame_sha256"), seg["src_w"], seg["src_h"], str(t_fps), str(dur)],
                                    sort_keys=True).encode()).hexdigest()[:20]
    out = cache_dir / f"procedural_{key}.mp4"
    if not out.exists():
        PROC.render_procedural(out, spec, width=seg["src_w"], height=seg["src_h"], fps=int(t_fps),
                               duration_seconds=float(dur), source_image=str(img) if img else None, crf=12)
    pr = TL.probe_media(out, count="packets")["video"]
    k = t_fps / src_fps
    seg.update(src_path=str(out), src_fps=TL.fps_to_str(t_fps), src_frames=int(pr["num_frames"]), static=True,
               needs_interpolation=False, native_procedural=True,
               positions=[min(float(pr["num_frames"] - 1), round(x * float(k), 4)) for x in seg["positions"]])
    return True


def process_segments(project_dir, plan, settings, on_progress=None, cancel_check=None, bundle=None,
                     range_seconds=None) -> dict:
    """Run (or reuse from cache) the per-shot GPU jobs. Returns derived plan + derived bundle + stats."""
    pdir = Path(project_dir)
    bundle = bundle or load_project_bundle(pdir)
    W, H = FMT.orient_to_project(settings["width"], settings["height"], pdir)  # 1.0.1: project format
    fps = settings.get("fps") or (plan.get("video") or {}).get("fps_rational") or "24/1"
    d = RT.derive(plan, bundle, W, H, fps, settings.get("fit_mode"))
    up_kind = (settings.get("upscaler") or {}).get("kind", "lanczos")
    native_scale = up_kind in ("lanczos", "none")
    cache_dir = paths.ensure_inside(pdir / "postprocess" / "cache", "cache postprocessingu")
    cache_dir.mkdir(parents=True, exist_ok=True)
    for stale in cache_dir.glob("*.part.mkv"):  # left by a crash / forced stop: never reused
        try:
            stale.unlink()
        except OSError:
            pass
    key_settings = {k: settings.get(k) for k in ("upscaler", "interpolator", "order")}
    key_settings["fps"] = TL.fps_to_str(TL.parse_rational(fps))
    versions = _versions(settings)
    jobs, seg_files, hits = [], {}, 0
    t_fps = TL.parse_rational(fps)
    shot_by_id = {s["id"]: s for s in d["plan"]["shots"]}
    if range_seconds is not None:  # excerpt: only the shots that intersect the range
        rs, re_ = float(range_seconds[0]), float(range_seconds[1])
        d["segments"] = [g for g in d["segments"]
                         if float(TL.frame_to_time(shot_by_id[g["shot_id"]]["end_frame"], t_fps)) > rs
                         and float(TL.frame_to_time(shot_by_id[g["shot_id"]]["start_frame"], t_fps)) < re_]
    native_proc = 0
    scaling_counts = {}
    for seg in d["segments"]:
        if seg["static"] and settings.get("procedural_native", True) and native_procedural(pdir, bundle, seg, t_fps, cache_dir):
            native_proc += 1
        geo = dict(seg["geometry"])
        scaling = GEO.decide_clip_scaling(geo["crop_w"], geo["crop_h"], geo["scaled_w"], geo["scaled_h"], up_kind)
        seg["scaling"] = scaling
        scaling_counts[scaling["mode"]] = scaling_counts.get(scaling["mode"], 0) + 1
        if native_scale:  # FFmpeg Lanczos baseline: worker only retimes + crops; P6 renderer scales with lanczos
            geo.update(dst_w=geo["crop_w"], dst_h=geo["crop_h"], scaled_w=geo["crop_w"], scaled_h=geo["crop_h"],
                       ai_w=geo["crop_w"], ai_h=geo["crop_h"], pad_x=0, pad_y=0)
            seg["geometry"] = geo
    p_fps = TL.parse_rational((plan.get("video") or {}).get("fps_rational") or 24)
    interp_kind = (settings.get("interpolator") or {}).get("kind", "none")
    any_ai_upscale = any(s["scaling"]["use_ai"] for s in d["segments"])
    any_interp = interp_kind != "none" or t_fps != p_fps
    LH.log(
        "postprocess",
        "INFO",
        f"Plan skalowania ({len(d['segments'])} ujęć → {W}×{H}@{TL.fps_to_str(t_fps)}, upscaler={up_kind}, interp={interp_kind}): "
        + ", ".join(f"{k}={v}" for k, v in sorted(scaling_counts.items())),
    )
    if not any_ai_upscale and not any_interp:
        LH.log(
            "postprocess",
            "INFO",
            "Żaden klip nie wymaga upscalingu AI ani zmiany FPS — pomijam worker GPU, używam bezpośrednio FFmpeg Lanczos.",
        )
        return {
            "plan": plan,
            "bundle": bundle,
            "stats": {
                "segments": len(d["segments"]),
                "cache_hits": 0,
                "processed": 0,
                "issues": d["issues"],
                "worker": None,
                "worker_skipped": True,
                "scaling_counts": scaling_counts,
                "skipped_reason": "żaden klip nie wymaga upscalingu AI (downscaling / zgodna rozdzielczość)",
            },
            "segments": d["segments"],
        }
    for seg in d["segments"]:
        geo = dict(seg["geometry"])
        src = Path(seg["src_path"])
        key = RT.segment_cache_key(seg, _src_sha(bundle, seg["clip_id"], src), key_settings, versions)
        out = cache_dir / f"{key}.mkv"
        meta = cache_dir / f"{key}.json"
        seg_files[seg["seg_id"]] = out
        if out.exists() and meta.exists():
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                if m.get("frames") == len(seg["positions"]):
                    hits += 1
                    continue
            except Exception:
                pass
        jobs.append({**seg, "out_path": str(out), "meta_path": str(meta), "fps": key_settings["fps"],
                     "geometry": geo})
    stats = {"segments": len(d["segments"]), "cache_hits": hits, "processed": len(jobs), "issues": d["issues"],
             "worker": None, "frames_out": sum(len(s["positions"]) for s in d["segments"]),
             "interpolated_segments": sum(1 for s in d["segments"] if s["needs_interpolation"]),
             "static_segments": sum(1 for s in d["segments"] if s["static"]), "native_procedural": native_proc,
             "scaling_counts": scaling_counts}
    if jobs:
        interp = settings.get("interpolator") or {"kind": "none"}
        stats["worker"] = _run_worker(jobs, settings.get("upscaler") or {"kind": "lanczos"},
                                      interp, settings.get("order", "interp_first"), on_progress, cancel_check)
    # derived bundle: processed segments become the "clips" of the derived plan
    probes, cpaths, overlays, neutral = {}, {}, {}, {}
    for seg in d["segments"]:
        f = seg_files[seg["seg_id"]]
        cpaths[seg["seg_id"]] = f
        probes[seg["seg_id"]] = TL.probe_media(f, count="packets")
        overlays[seg["seg_id"]] = bundle.text_overlays_by_clip.get(seg["clip_id"], [])
        if seg["clip_id"] in bundle.clip_neutral_by_id:
            neutral[seg["seg_id"]] = bundle.clip_neutral_by_id[seg["clip_id"]]
    dbundle = replace(bundle, clip_paths=cpaths, clip_probes=probes,
                      text_overlays_by_clip={**bundle.text_overlays_by_clip, **overlays},
                      clip_neutral_by_id={**bundle.clip_neutral_by_id, **neutral})
    stats["cache_bytes"] = sum(f.stat().st_size for f in set(seg_files.values()) if f.exists())
    return {"plan": d["plan"], "bundle": dbundle, "stats": stats, "segments": d["segments"]}


def _run_worker(jobs, upscaler, interpolator, order, on_progress, cancel_check) -> dict:
    stamp = f"{os.getpid()}_{int(time.time() * 1000)}"
    spec_path = paths.ensure_inside(paths.TEMP / f"vclipmk_pp_{stamp}.json", "zadania postprocessingu")
    cancel_file = paths.TEMP / f"vclipmk_pp_{stamp}.cancel"
    spec_path.write_text(json.dumps({"jobs": jobs, "upscaler": upscaler, "interpolator": interpolator, "order": order,
                                     "cancel_file": str(cancel_file)}), encoding="utf-8")
    env = paths.child_env({"PYTHONPATH": str(paths.ROOT)})
    t0 = time.perf_counter()
    LH.log("postprocess", "INFO", f"Start workera GPU postprocessingu ({len(jobs)} segmentów, upscaler={upscaler}, interp={interpolator})")
    proc = silent_popen([str(COMFY_PY), "-m", "src.postprocess.worker", str(spec_path)], cwd=str(paths.ROOT),
                        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                        encoding="utf-8", errors="replace", log_module="postprocess", log_cmd=True, log_level="DEBUG")
    tel = RND._RenderTelemetry(proc.pid).start()
    err_lines = []
    err_t = stream_pipe(proc.stderr, log_module="postprocess", level="WARNING", collect=err_lines, max_collect=400)
    total = sum(len(j["positions"]) for j in jobs)
    done_before, events, loaded, cancelled, seg_times = 0, [], None, False, {}
    per_seg = {j["seg_id"]: len(j["positions"]) for j in jobs}

    def _watch_cancel():
        while proc.poll() is None:
            if cancel_check and cancel_check():
                cancel_file.write_text("cancel", encoding="utf-8")
                return
            time.sleep(0.2)
    threading.Thread(target=_watch_cancel, daemon=True).start()
    try:
        for line in proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind = ev.get("event")
            if kind == "loaded":
                loaded = ev
                LH.log("postprocess", "INFO",
                       f"Załadowano modele workera w {ev.get('load_seconds')}s: "
                       f"upscaler={ev.get('upscaler')}, interpolator={ev.get('interpolator')}")
            elif kind == "progress" and on_progress:
                cur = done_before + int(ev["frame"])
                el = time.perf_counter() - t0
                rate = cur / max(el, 1e-3)
                on_progress({"stage": "postprocess", "seg_id": ev["seg_id"], "frame": cur, "total_frames": total,
                             "percent": round(100.0 * cur / max(1, total), 1), "fps": ev.get("fps"),
                             "eta_s": round((total - cur) / rate, 1) if rate > 0 else None, "elapsed_s": round(el, 1)})
            elif kind == "segment_done":
                done_before += per_seg.get(ev["seg_id"], 0)
                seg_times[ev["seg_id"]] = ev
                st_seg = ev.get("stats") or {}
                LH.log("postprocess", "DEBUG",
                       f"Segment {ev['seg_id']} gotowy ({ev.get('frames')} kl., {ev.get('seconds')}s, "
                       f"tryb={st_seg.get('scaling_mode')}, ai_up={st_seg.get('upscaled', 0)}, non_ai={st_seg.get('non_ai_scaled', 0)})")
                Path(next(j["meta_path"] for j in jobs if j["seg_id"] == ev["seg_id"])).write_text(
                    json.dumps({"frames": ev["frames"], "stats": ev["stats"], "seconds": ev["seconds"],
                                "upscaler": upscaler, "interpolator": interpolator, "order": order}), encoding="utf-8")
            elif kind == "cancelled":
                cancelled = True
            events.append(ev)
        rc = proc.wait()
        err_t.join(timeout=3)
    finally:
        tel_summary = tel.stop()
        spec_path.unlink(missing_ok=True)
        cancel_file.unlink(missing_ok=True)
        if proc.poll() is None:
            proc.kill()
    wall = time.perf_counter() - t0
    if cancelled or (cancel_check and cancel_check()):
        raise PostprocessCancelled("Postprocessing anulowany — gotowe ujęcia zostały zachowane w cache.")
    if rc != 0:
        tail = "\n".join(err_lines[-20:])
        LH.log("postprocess", "ERROR", f"Worker postprocessingu zakończył się błędem (rc={rc}):\n{tail}")
        raise RuntimeError("Worker postprocessingu zakończył się błędem: " + tail)
    released = next((e for e in events if e.get("event") == "released"), {})
    LH.log("postprocess", "INFO",
           f"Worker postprocessingu zakończony OK ({total} kl., {wall:.2f}s, {total / max(wall, 1e-3):.1f} kl./s, "
           f"VRAM szczyt={released.get('torch_peak_vram_gib')} GiB)")
    return {"wall_seconds": round(wall, 3), "load_seconds": (loaded or {}).get("load_seconds"),
            "frames": total, "fps": round(total / max(wall, 1e-3), 2), "telemetry": tel_summary,
            "torch_peak_vram_gib": released.get("torch_peak_vram_gib"), "versions": (loaded or {}).get("versions")}


def verify_render_inputs(bundle, plan: dict, segments: list[dict] | None, range_seconds=None) -> dict:
    """1.0.14: compare the files ACTUALLY fed to the renderer with the approved (chosen) clip versions.

    Logging ``chosen_version`` before the export proved nothing — a stale P6 cache or a re-cut timeline could still
    route the base take. Here every rendered shot's input path is resolved (postprocess segment source or the
    bundle path) and matched against ``video_assets.json``; singing / Lip-Sync seconds are summed per clip."""
    fps = TL.parse_rational((plan.get("video") or {}).get("fps_rational") or 24)
    va = bundle.video_assets or {}
    vids, clips = va.get("videos") or {}, va.get("clips") or {}
    planned_vocal = {c["id"]: c for c in bundle.editing_plan.get("clips") or []
                     if c.get("id") and (c.get("lipsync_required") or c.get("vocal_mode") in ("singing", "spoken", "whispered"))}
    seg_src = {g["shot_id"]: Path(g["src_path"]) for g in (segments or []) if g.get("src_path")}
    rs, re_ = (float(range_seconds[0]), float(range_seconds[1])) if range_seconds else (None, None)
    per_clip: dict[str, dict] = {}
    mismatches: list[str] = []
    for sh in plan.get("shots") or []:
        cid = sh.get("clip_id")
        if cid not in planned_vocal:
            continue
        t0, t1 = float(TL.frame_to_time(int(sh["start_frame"]), fps)), float(TL.frame_to_time(int(sh["end_frame"]), fps))
        if rs is not None:
            t0, t1 = max(t0, rs), min(t1, re_)
            if t1 <= t0:
                continue
        chosen = (clips.get(cid) or {}).get("chosen")
        vrec = vids.get(chosen) or {}
        expected = (bundle.project_dir / vrec["path"]).resolve() if vrec.get("path") else None
        actual = seg_src.get(sh["id"]) or bundle.clip_paths.get(cid)
        actual = actual.resolve() if actual else None
        ls = vrec.get("lipsync") or {}
        e = per_clip.setdefault(cid, {"chosen_version": chosen, "lipsync_active": bool(ls.get("active")),
                                      "lipsync_status": (vrec.get("qc") or {}).get("lipsync_status"),
                                      "review_pending": (clips.get(cid) or {}).get("lipsync_review_pending"),
                                      "renderer_inputs": set(), "seconds": 0.0, "match": True})
        e["renderer_inputs"].add(str(actual) if actual else None)
        e["seconds"] += t1 - t0
        if expected is None or actual is None or actual != expected:
            e["match"] = False
            mismatches.append(f"{sh['id']}:{cid}")
    for e in per_clip.values():
        e["renderer_inputs"] = sorted(x for x in e["renderer_inputs"] if x)
        e["seconds"] = round(e["seconds"], 3)
    out = {
        "vocal_clips_rendered": len(per_clip),
        "vocal_clips_planned": len(planned_vocal),
        "vocal_seconds_rendered": round(sum(e["seconds"] for e in per_clip.values()), 3),
        "lipsync_seconds_rendered": round(sum(e["seconds"] for e in per_clip.values() if e["lipsync_active"]), 3),
        "lipsync_clips_rendered": sorted(c for c, e in per_clip.items() if e["lipsync_active"]),
        "base_takes_rendered": sorted(c for c, e in per_clip.items() if not e["lipsync_active"]),
        "mismatches": mismatches,
        "per_clip": per_clip,
    }
    for cid, e in sorted(per_clip.items()):
        LH.log("export.lipsync", "INFO" if e["match"] else "ERROR",
               f"Wejście renderera [{cid}]: wersja={e['chosen_version']} "
               f"({'Lip-Sync' if e['lipsync_active'] else 'bazowa — Lip-Sync ' + ('do oceny: ' + e['review_pending'] if e['review_pending'] else 'nieaktywny')}), "
               f"{e['seconds']:.2f}s, plik={'; '.join(Path(x).name for x in e['renderer_inputs'])}, zgodność={'TAK' if e['match'] else 'NIE'}")
    LH.log("export.lipsync", "WARNING" if mismatches else "INFO",
           f"Ujęcia śpiewające w eksporcie: {out['vocal_clips_rendered']} klipów, {out['vocal_seconds_rendered']:.2f}s "
           f"(w tym Lip-Sync {out['lipsync_seconds_rendered']:.2f}s: {', '.join(out['lipsync_clips_rendered']) or '—'}; "
           f"wersje bazowe: {', '.join(out['base_takes_rendered']) or '—'})"
           + (f"; NIEZGODNE wejścia: {', '.join(mismatches)}" if mismatches else ""))
    return out


def produce(project_dir, plan, settings, output_path, on_progress=None, cancel_check=None, range_seconds=None,
            allow_missing_placeholder=False, allow_stale_sources=False) -> dict:
    """Full P7 export: (cached) AI postprocessing then the P6 renderer at the target geometry / FPS.
    1.0.20: the P6 plan is checked (current sources, A2V anchors) before any GPU work; the derived render graph is
    checked again by the renderer with the real segment positions."""
    t0 = time.perf_counter()
    pdir = Path(project_dir)
    bundle = load_project_bundle(pdir)
    W, H = FMT.orient_to_project(settings["width"], settings["height"], pdir)  # 1.0.1: project format (16:9 / 9:16)
    settings = {**settings, "width": W, "height": H}
    p6_guard = RND.export_guard(plan, bundle, W, H, "crop", allow_stale_sources=allow_stale_sources)
    LH.log("export", "INFO",
           f"Start eksportu {Path(output_path).name}: {W}×{H}@{settings.get('fps')}, "
           f"kodek={settings.get('codec')}, upscaler={settings.get('upscaler')}, interp={settings.get('interpolator')}"
           + (f", fragment={range_seconds}" if range_seconds else ""))
    res = {"settings": copy.deepcopy(settings)}
    if needs_worker(settings, plan):
        def _pp(ev):
            if on_progress:
                on_progress({**ev, "percent_stage": ev.get("percent"),
                             "percent": round(0.7 * ev["percent"], 1) if ev.get("percent") is not None else None})
        pp = process_segments(pdir, plan, settings, _pp, cancel_check, bundle=bundle, range_seconds=range_seconds)
        rplan, rbundle, res["postprocess"] = pp["plan"], pp["bundle"], pp["stats"]
    else:
        rplan, rbundle = plan, bundle
        res["postprocess"] = {"skipped": "bez AI i bez zmiany FPS — bezpośrednio renderer P6 (FFmpeg Lanczos)"}
    t1 = time.perf_counter()

    base = 70.0 if needs_worker(settings, plan) else 0.0

    def _rp(ev):
        if on_progress:
            pct = ev.get("percent")
            on_progress({"stage": "render", **ev, "percent_stage": pct,
                         "percent": round(base + (100 - base) * pct / 100, 1) if pct is not None else None})
    r = RND.render_video(rplan, rbundle, output_path, codec=settings.get("codec", "h265"),
                         prefer_hw=settings.get("prefer_hw", True), quality=settings.get("quality", "standard"),
                         crf_override=settings.get("cq"), width=W, height=H,
                         fps=(rplan.get("video") or {}).get("fps_rational"), fit_mode="crop",
                         range_seconds=range_seconds, allow_missing_placeholder=allow_missing_placeholder,
                         on_progress=_rp, cancel_check=cancel_check, bitrate_kbps=settings.get("bitrate_kbps"),
                         allow_stale_sources=allow_stale_sources,
                         a2v_segments=pp["segments"] if needs_worker(settings, plan) else None)
    if p6_guard.get("plan") and isinstance(r.get("a2v_sync"), dict) and not r["a2v_sync"].get("plan"):
        r["a2v_sync"]["plan"] = p6_guard["plan"]  # P7 renders a derived plan: the P6 anchor check is recorded here
    res["render"] = r
    res["lipsync_render_check"] = verify_render_inputs(bundle, plan, (pp.get("segments") if needs_worker(settings, plan) else None),
                                                       range_seconds=range_seconds)
    res["postprocess_seconds"] = round(t1 - t0, 3)
    res["total_seconds"] = round(time.perf_counter() - t0, 3)
    LH.log("export", "INFO",
           f"Eksport zakończony: {Path(output_path).name} ({W}×{H}, postprocess={res['postprocess_seconds']}s, "
           f"łącznie={res['total_seconds']}s)")
    return res
