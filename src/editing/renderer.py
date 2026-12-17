"""Final FFmpeg video renderer with NVENC (RTX 5070 Ti) + CPU fallback, live telemetry,
sleep prevention, and safe cancellation (P6 §12, §15).

Architecture guarantees:
  * Single-pass encoding (no unnecessary multiple lossy recompressions).
  * Per-shot sequential inputs into grouped xfade + concat filter graph written via
    ``-filter_complex_script`` on ``J:\\VClipMk\\temp\\`` (keeps RAM low — does NOT load
    all clips into RAM — and avoids Windows command-line length limits).
  * Atomic finalization: renders to ``.<stem>.tmp.<ext>`` and moves via ``os.replace``
    ONLY after exit code 0 and ffprobe verification. On cancel or error, kills FFmpeg
    and deletes the incomplete temp file (never marks partial output as ready).
  * Original audio track muxed cleanly (video-model audio completely discarded).
  * Windows sleep prevention via ``src.power.keep_awake()``.
  * All temp files, filter scripts, ASS subtitles, and fontconfig cache strictly on J:.
"""
import copy
import json
import os
import subprocess
import threading
import time
from fractions import Fraction
from pathlib import Path

from src import paths, power
from src.editing import audio as AUD
from src.editing import color as COL
from src.editing import normalize as NORM
from src.editing import subtitles as SUB
from src.editing import timeline as TL
from src.editing import transitions as TR

VIDEO_CODECS = {
    "h264": {"nvenc": "h264_nvenc", "cpu": "libx264", "label_pl": "H.264 (AVC)"},
    "h265": {"nvenc": "hevc_nvenc", "cpu": "libx265", "label_pl": "H.265 (HEVC)"},
    "av1": {"nvenc": "av1_nvenc", "cpu": "libaom-av1", "label_pl": "AV1"},
}

QUALITY_PRESETS = {
    "draft": {"label_pl": "Robocza (szybka)", "cq": 26, "crf": 24, "nvenc_preset": "p3", "cpu_preset": "veryfast"},
    "standard": {"label_pl": "Standardowa (wysoka)", "cq": 20, "crf": 19, "nvenc_preset": "p5", "cpu_preset": "medium"},
    "high": {"label_pl": "Wysoka (archiwalna)", "cq": 16, "crf": 15, "nvenc_preset": "p6", "cpu_preset": "slow"},
}

_ENC_CACHE: dict[str, bool] | None = None


def detect_encoders(force_refresh: bool = False) -> dict[str, bool]:
    """Probe actual FFmpeg encoder availability (including real NVENC hardware init)."""
    global _ENC_CACHE
    if _ENC_CACHE is not None and not force_refresh:
        return dict(_ENC_CACHE)

    from src.process_utils import silent_check_output, silent_run
    env = TL.ffmpeg_env()
    out = silent_check_output(["ffmpeg", "-hide_banner", "-encoders"], env=env, text=True, stderr=subprocess.DEVNULL, log_module="ffmpeg")
    listed = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("V"):
            listed.add(parts[1])

    avail: dict[str, bool] = {}
    for codec_info in VIDEO_CODECS.values():
        for name in (codec_info["nvenc"], codec_info["cpu"]):
            if name not in listed:
                avail[name] = False
                continue
            if "nvenc" in name:
                # Verify NVENC actually initializes on this GPU driver
                cmd = [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=256x144:r=24:d=0.1",
                    "-frames:v", "2", "-c:v", name, "-pix_fmt", "yuv420p",
                    "-f", "null", "NUL" if os.name == "nt" else "/dev/null",
                ]
                r = silent_run(cmd, env=env, capture_output=True, timeout=20, log_module="ffmpeg")
                avail[name] = (r.returncode == 0)
            else:
                avail[name] = True

    _ENC_CACHE = dict(avail)
    return avail


def select_encoder(codec: str = "h264", prefer_hw: bool = True) -> dict:
    """Resolve requested codec + hardware preference into actual FFmpeg encoder + fallback info."""
    if codec not in VIDEO_CODECS:
        raise ValueError(f"Nieobsługiwany kodek wideo: {codec}")
    avail = detect_encoders()
    info = VIDEO_CODECS[codec]
    nv = info["nvenc"]
    cpu = info["cpu"]

    if prefer_hw and avail.get(nv):
        return {"requested_codec": codec, "requested_hw": True, "actual_encoder": nv,
                "backend": "nvenc", "fallback_reason": None}
    if prefer_hw and not avail.get(nv):
        if avail.get(cpu):
            return {"requested_codec": codec, "requested_hw": True, "actual_encoder": cpu,
                    "backend": "cpu", "fallback_reason": f"Enkoder sprzętowy {nv} niedostępny — użyto CPU ({cpu})."}
        raise RuntimeError(f"Brak dostępnego enkodera dla {codec} (ani {nv}, ani {cpu}).")
    if avail.get(cpu):
        return {"requested_codec": codec, "requested_hw": False, "actual_encoder": cpu,
                "backend": "cpu", "fallback_reason": "Jawny wybór kodowania CPU."}
    raise RuntimeError(f"Enkoder CPU {cpu} niedostępny w FFmpeg.")


# P7: with "-b:v 0" (unconstrained VBR/CQ) av1_nvenc "-level auto" signals seq_level_idx 23 (undefined in the AV1
# spec) at high quality; libaom and other strict decoders then refuse the whole file. Level 5.1 covers up to 2160p60.
AV1_NVENC_LEVEL = ["-level", "5.1"]


def _encoder_args(encoder: str, quality: str = "standard", crf_override: int | None = None,
                  bitrate_kbps: int | None = None) -> list[str]:
    q = QUALITY_PRESETS.get(quality, QUALITY_PRESETS["standard"])
    if bitrate_kbps:  # P7: fixed average bitrate (codec comparisons at identical bitrate)
        b = int(bitrate_kbps)
        rate = ["-b:v", f"{b}k", "-maxrate", f"{int(b * 1.5)}k", "-bufsize", f"{b * 2}k"]
        common = ["-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                  "-color_range", "tv"]
        if encoder in ("h264_nvenc", "hevc_nvenc", "av1_nvenc"):
            extra = ["-tag:v", "hvc1"] if encoder == "hevc_nvenc" else (AV1_NVENC_LEVEL if encoder == "av1_nvenc" else [])
            return ["-c:v", encoder, "-preset", q["nvenc_preset"], "-rc", "vbr", *rate, *common, *extra]
        if encoder == "libaom-av1":
            return ["-c:v", encoder, "-cpu-used", "6", "-row-mt", "1", *rate, *common]
        return ["-c:v", encoder, "-preset", q["cpu_preset"], *rate, *common] + (["-tag:v", "hvc1"] if encoder == "libx265" else [])
    if encoder in ("h264_nvenc", "hevc_nvenc", "av1_nvenc"):
        cq = int(crf_override if crf_override is not None else q["cq"])
        args = [
            "-c:v", encoder,
            "-preset", q["nvenc_preset"],
            "-rc", "vbr",
            "-cq", str(cq),
            "-b:v", "0",
            "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        ]
        if encoder == "hevc_nvenc":
            args += ["-tag:v", "hvc1"]
        if encoder == "av1_nvenc":
            args += AV1_NVENC_LEVEL
        return args
    if encoder == "libx264":
        crf = int(crf_override if crf_override is not None else q["crf"])
        return [
            "-c:v", "libx264", "-preset", q["cpu_preset"], "-crf", str(crf),
            "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        ]
    if encoder == "libx265":
        crf = int(crf_override if crf_override is not None else q["crf"] + 2)
        return [
            "-c:v", "libx265", "-preset", q["cpu_preset"], "-crf", str(crf),
            "-tag:v", "hvc1", "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        ]
    if encoder == "libaom-av1":
        crf = int(crf_override if crf_override is not None else q["crf"] + 6)
        return [
            "-c:v", "libaom-av1", "-cpu-used", "6", "-crf", str(crf), "-b:v", "0",
            "-row-mt", "1", "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        ]
    raise ValueError(f"Nieznany enkoder: {encoder}")


class _RenderTelemetry:
    """Lightweight CPU, RAM, GPU util, VRAM, power, and energy monitor during FFmpeg export."""

    def __init__(self, proc_pid: int | None = None):
        self.pid = proc_pid
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._t = None
        self.nv = None
        self.h = None
        self._e0_mj = None
        try:
            import pynvml
            pynvml.nvmlInit()
            self.nv = pynvml
            self.h = pynvml.nvmlDeviceGetHandleByIndex(0)
            self._e0_mj = int(pynvml.nvmlDeviceGetTotalEnergyConsumption(self.h))
        except Exception:
            self.nv = None

    def sample(self) -> dict:
        s: dict = {"t": time.time()}
        if self.nv:
            try:
                mi = self.nv.nvmlDeviceGetMemoryInfo(self.h)
                s["vram_used"] = int(mi.used)
                s["vram_total"] = int(mi.total)
                s["power_w"] = round(self.nv.nvmlDeviceGetPowerUsage(self.h) / 1000.0, 1)
                util = self.nv.nvmlDeviceGetUtilizationRates(self.h)
                s["gpu_util"] = int(util.gpu)
            except Exception:
                pass
        try:
            import psutil
            vm = psutil.virtual_memory()
            s["ram_used"] = int(vm.total - vm.available)
            s["cpu_pct"] = round(float(psutil.cpu_percent(interval=None)), 1)
            if self.pid:
                p = psutil.Process(self.pid)
                s["ffmpeg_rss"] = int(p.memory_info().rss) + sum(
                    int(c.memory_info().rss) for c in p.children(recursive=True)
                )
        except Exception:
            pass
        return s

    def start(self, period: float = 0.25):
        def _loop():
            while not self._stop.is_set():
                self.samples.append(self.sample())
                self._stop.wait(period)
        self._t = threading.Thread(target=_loop, daemon=True)
        self._t.start()
        return self

    def stop(self) -> dict:
        self._stop.set()
        if self._t:
            self._t.join(2.0)
        e1 = None
        if self.nv:
            try:
                e1 = int(self.nv.nvmlDeviceGetTotalEnergyConsumption(self.h))
            except Exception:
                pass
        pk = lambda k: max((s[k] for s in self.samples if k in s), default=None)
        avg = lambda k: round(sum(s[k] for s in self.samples if k in s) / max(1, sum(1 for s in self.samples if k in s)), 2) if any(k in s for s in self.samples) else None
        energy_j = round((e1 - self._e0_mj) / 1000.0, 1) if (e1 is not None and self._e0_mj is not None and e1 >= self._e0_mj) else None
        return {
            "vram_peak_bytes": pk("vram_used"),
            "ram_peak_bytes": pk("ram_used"),
            "ffmpeg_rss_peak_bytes": pk("ffmpeg_rss"),
            "cpu_mean_pct": avg("cpu_pct"),
            "cpu_peak_pct": pk("cpu_pct"),
            "gpu_util_mean_pct": avg("gpu_util"),
            "gpu_util_peak_pct": pk("gpu_util"),
            "power_mean_w": avg("power_w"),
            "power_peak_w": pk("power_w"),
            "energy_joules": energy_j,
            "energy_wh": round(energy_j / 3600.0, 5) if energy_j is not None else None,
            "samples": len(self.samples),
        }


def slice_shots_for_range(
    shots: list[dict],
    range_start_frame: int,
    range_end_frame: int,
    target_fps: Fraction,
    clip_probes: dict[str, dict],
) -> list[dict]:
    """Slice shot list cleanly to ``[range_start_frame, range_end_frame)`` with 0-based output frames."""
    sliced = []
    for sh in shots:
        a = max(int(sh["start_frame"]), range_start_frame)
        b = min(int(sh["end_frame"]), range_end_frame)
        if b <= a:
            continue
        s = copy.deepcopy(sh)
        trim_head = a - int(sh["start_frame"])
        if trim_head > 0:
            cid = s.get("clip_id")
            src_fps = TL.parse_rational(((clip_probes.get(cid) or {}).get("video") or {}).get("fps_rational") or target_fps)
            shift_src = TL.map_source_frames_for_output(trim_head, target_fps, src_fps, speed=float(s.get("speed") or 1.0))
            s["source_in_frame"] = int(s.get("source_in_frame", 0)) + shift_src
            s["transition_in"] = {"type": "cut", "duration_frames": 0}
        if b < int(sh["end_frame"]):
            s["transition_out"] = {"type": "cut", "duration_frames": 0}
        s["start_frame"] = a - range_start_frame
        s["end_frame"] = b - range_start_frame
        s["duration_frames"] = b - a
        s["start"] = TL.frame_to_float(s["start_frame"], target_fps, 4)
        s["end"] = TL.frame_to_float(s["end_frame"], target_fps, 4)
        s["duration"] = TL.frame_to_float(b - a, target_fps, 4)
        sliced.append(s)
    if sliced:
        sliced[0]["transition_in"] = {"type": "cut", "duration_frames": 0}
    return sliced


def build_render_graph(
    shots: list[dict],
    bundle,
    plan: dict,
    width: int,
    height: int,
    target_fps: Fraction,
    fit_mode: str,
    ass_path: Path | None = None,
    allow_missing_placeholder: bool = False,
) -> tuple[list[str], str, int, list[dict]]:
    """Build FFmpeg input args and filter_complex script for single-pass rendering.

    Groups consecutive xfade-linked shots so RAM remains bounded while avoiding
    any intermediate lossy recompression. Returns ``(input_args, filter_script, total_frames, tr_issues)``.
    """
    resolved_shots, tr_issues = TR.validate_and_resolve_transitions(
        shots, bundle.clip_probes, target_fps, auto_clamp=True
    )

    color_cfg = plan.get("color_grading") or {}
    color_enabled = bool(color_cfg.get("enabled"))
    global_color = color_cfg.get("global") or {}

    input_args: list[str] = []
    filter_lines: list[str] = []
    seg_meta: list[dict] = []

    for idx, sh in enumerate(resolved_shots):
        cid = sh.get("clip_id")
        vp = bundle.clip_paths.get(cid) if cid else None
        probe = bundle.clip_probes.get(cid) if cid else None
        has_valid = bool(vp and vp.exists() and probe and probe.get("has_video"))

        dur_f = int(sh["end_frame"]) - int(sh["start_frame"])
        h_b = int(sh.get("render_handle_before") or 0)
        h_a = int(sh.get("render_handle_after") or 0)
        out_f = dur_f + h_b + h_a

        if has_valid:
            input_args += ["-i", str(vp)]
            c_filters = COL.build_color_filters(sh.get("color"), global_color, enabled=color_enabled)
            chain, expected_f = NORM.build_shot_normalize_chain(
                sh, probe, dst_w=width, dst_h=height, target_fps=target_fps,
                fit_mode=fit_mode, pix_fmt="yuv420p", color_filters=c_filters,
            )
        else:
            if not allow_missing_placeholder:
                raise FileNotFoundError(f"Brak lub uszkodzony klip {cid} dla ujęcia {sh['id']}")
            dur_s = float(TL.frame_to_time(out_f + 2, target_fps))
            input_args += ["-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r={TL.fps_to_str(target_fps)}:d={dur_s:.4f}"]
            tb = f"{target_fps.denominator}/{target_fps.numerator}" if target_fps.denominator != 1 else f"1/{target_fps.numerator}"
            chain = f"trim=start_frame=0:end_frame={out_f},setpts=PTS-STARTPTS,format=yuv420p,settb={tb}"
            expected_f = out_f

        lbl = f"s{idx}"
        filter_lines.append(f"[{idx}:v]{chain}[{lbl}]")
        seg_meta.append({
            "idx": idx, "label": lbl, "shot": sh,
            "dur_f": dur_f, "h_before": h_b, "h_after": h_a, "out_f": expected_f,
        })

    # Partition into xfade-connected groups so each group resolves transitions algebraically
    # with ZERO timeline shortening, and then concat groups seamlessly!
    groups: list[list[dict]] = []
    for item in seg_meta:
        tin = item["shot"].get("transition_in") or {}
        if groups and TR.is_xfade(tin.get("type")) and int(tin.get("duration_frames") or 0) > 0:
            groups[-1].append(item)
        else:
            groups.append([item])

    group_labels: list[str] = []
    total_expected_frames = 0

    for g_idx, grp in enumerate(groups):
        grp_expected = sum(x["dur_f"] for x in grp)
        total_expected_frames += grp_expected
        if len(grp) == 1:
            group_labels.append(grp[0]["label"])
            continue

        cur_lbl = grp[0]["label"]
        acc_dur_f = grp[0]["dur_f"]
        for k in range(1, len(grp)):
            nxt = grp[k]
            tin = nxt["shot"]["transition_in"]
            T = int(tin["duration_frames"])
            h_b = int(tin.get("handle_b_frames", nxt["h_before"]))
            xf_name = tin.get("xfade_name") or TR.xfade_name(tin["type"])
            off_f = acc_dur_f - h_b
            off_s = float(TL.frame_to_time(off_f, target_fps))
            dur_s = float(TL.frame_to_time(T, target_fps))
            out_lbl = f"g{g_idx}_x{k}"
            filter_lines.append(
                f"[{cur_lbl}][{nxt['label']}]xfade=transition={xf_name}:duration={dur_s:.6f}:offset={off_s:.6f}[{out_lbl}]"
            )
            cur_lbl = out_lbl
            acc_dur_f += nxt["dur_f"]

        # Exact integer-frame guard on group output so xfade rounding can never drift even by 1 frame
        final_g_lbl = f"g{g_idx}_out"
        tb = f"{target_fps.denominator}/{target_fps.numerator}" if target_fps.denominator != 1 else f"1/{target_fps.numerator}"
        filter_lines.append(
            f"[{cur_lbl}]trim=start_frame=0:end_frame={grp_expected},setpts=PTS-STARTPTS,settb={tb}[{final_g_lbl}]"
        )
        group_labels.append(final_g_lbl)

    if len(group_labels) == 1:
        v_chain_out = group_labels[0]
    else:
        concat_in = "".join(f"[{l}]" for l in group_labels)
        filter_lines.append(f"{concat_in}concat=n={len(group_labels)}:v=1:a=0[vconcat]")
        v_chain_out = "vconcat"

    # Subtitles & text_overlay (ASS via libass)
    if ass_path is not None:
        ass_f = SUB.ffmpeg_ass_filter(ass_path)
        filter_lines.append(f"[{v_chain_out}]{ass_f},format=yuv420p[vout]")
        v_chain_out = "vout"
    else:
        filter_lines.append(f"[{v_chain_out}]format=yuv420p[vout]")
        v_chain_out = "vout"

    return input_args, ";\n".join(filter_lines), total_expected_frames, tr_issues


def render_video(
    plan: dict,
    bundle,
    output_path: str | Path,
    codec: str = "h264",
    prefer_hw: bool = True,
    quality: str = "standard",
    crf_override: int | None = None,
    width: int | None = None,
    height: int | None = None,
    fps=None,
    fit_mode: str | None = None,
    audio_mode: str = "auto",
    normalize_audio: bool | None = None,
    range_seconds: tuple[float, float] | None = None,
    allow_missing_placeholder: bool = False,
    on_progress=None,
    cancel_check=None,
    bitrate_kbps: int | None = None,
    allow_stale_sources: bool = False,
    a2v_segments: list | None = None,
) -> dict:
    """Render the final MP4/MKV music video with live progress, telemetry, and verification.

    1.0.20: before FFmpeg starts, every used film must come from the current start image (``allow_stale_sources``
    only for a preview) and every LTX A2V anchor must sit on its song position in the plan AND in the real filter
    graph (``a2v_segments``: P7 postprocessed segments of a derived plan). After the render the A2V shots of the
    output file are frame-matched against their takes; a measured drift > 1 frame fails the export."""
    out_p = paths.ensure_inside(Path(output_path), "eksport finalnego wideo")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    container = out_p.suffix.lower().lstrip(".")
    if container not in ("mp4", "mkv"):
        raise ValueError(f"Obsługiwane kontenery to MP4 i MKV (podano: {out_p.suffix})")

    t_prep0 = time.perf_counter()
    vcfg = plan.get("video") or {}
    dst_w = int(width or vcfg.get("width") or 1280)
    dst_h = int(height or vcfg.get("height") or 720)
    if getattr(bundle, "project_dir", None) is not None:  # 1.0.1: always the project's format (16:9 / 9:16)
        from src.production import formats as FMT
        dst_w, dst_h = FMT.orient_to_project(dst_w, dst_h, bundle.project_dir)
    dst_w -= dst_w % 2
    dst_h -= dst_h % 2
    t_fps = TL.parse_rational(fps or vcfg.get("fps_rational") or 24)
    eff_fit = fit_mode or vcfg.get("fit_mode") or "crop"

    enc_info = select_encoder(codec=codec, prefer_hw=prefer_hw)

    # Determine frame range (full vs excerpt)
    plan_range = (plan.get("editing") or {}).get("range_frames") or [0, int(plan["shots"][-1]["end_frame"])]
    is_excerpt = bool((plan.get("editing") or {}).get("is_excerpt"))
    if range_seconds is not None:
        rs, re = float(range_seconds[0]), float(range_seconds[1])
        rf0 = max(int(plan_range[0]), TL.time_to_frame(rs, t_fps))
        rf1 = min(int(plan_range[1]), TL.time_to_frame(re, t_fps))
        if rf1 <= rf0:
            raise ValueError(f"Nieprawidłowy zakres eksportu: {rs}..{re} s")
        shots = slice_shots_for_range(plan["shots"], rf0, rf1, t_fps, bundle.clip_probes)
        clip_start_s = float(TL.frame_to_time(rf0, t_fps))
        clip_end_s = float(TL.frame_to_time(rf1, t_fps))
        is_excerpt = True
    else:
        shots = copy.deepcopy(plan["shots"])
        rf0, rf1 = int(plan_range[0]), int(plan_range[1])
        clip_start_s = float(TL.frame_to_time(rf0, t_fps))
        clip_end_s = float(TL.frame_to_time(rf1, t_fps))

    guard = export_guard(plan, bundle, dst_w, dst_h, eff_fit, allow_stale_sources=allow_stale_sources,
                         segments=a2v_segments)

    # Build subtitles ASS file on J:\VClipMk\temp\
    stamp = f"{os.getpid()}_{int(time.time() * 1000)}"
    sub_events = SUB.build_subtitle_events(
        plan, lyrics_alignment=bundle.lyrics_alignment,
        clip_start_s=clip_start_s, clip_end_s=clip_end_s,
    )
    ass_path = None
    if sub_events:
        ass_path = SUB.write_ass_file(
            sub_events,
            paths.TEMP / f"vclipmk_sub_{stamp}.ass",
            width=dst_w, height=dst_h,
            style=(plan.get("subtitles") or {}).get("style"),
        )

    # Build filter graph script on J:\VClipMk\temp\
    v_inputs, filter_script, expected_frames, tr_issues = build_render_graph(
        shots, bundle, plan, width=dst_w, height=dst_h, target_fps=t_fps,
        fit_mode=eff_fit, ass_path=ass_path,
        allow_missing_placeholder=allow_missing_placeholder,
    )
    expected_dur_s = float(TL.frame_to_time(expected_frames, t_fps))

    fc_script_path = paths.ensure_inside(paths.TEMP / f"vclipmk_fc_{stamp}.txt", "skrypt filter_complex")
    fc_script_path.write_text(filter_script, encoding="utf-8")

    # Audio input (ALWAYS original music track, stripped from video clips)
    if not bundle.audio_path or not bundle.audio_path.exists():
        raise FileNotFoundError(f"Brak oryginalnego pliku audio: {bundle.audio_path}")
    audio_idx = len(shots)
    acfg = plan.get("audio") or {}
    norm_flag = bool(acfg.get("normalize")) if normalize_audio is None else bool(normalize_audio)
    audio_plan = AUD.plan_audio_mux(
        bundle.audio_probe, container=container, audio_mode=audio_mode, normalize=norm_flag
    )

    audio_in_args: list[str] = []
    if is_excerpt:
        # Frame-accurate trim on original audio for excerpt export; for stream copy on FLAC/MP3,
        # re-encoding to AAC on excerpts ensures sample-accurate start/end, while full song uses exact audio_plan
        audio_in_args += ["-ss", f"{clip_start_s:.6f}", "-t", f"{expected_dur_s:.6f}"]
    audio_in_args += ["-i", str(bundle.audio_path)]

    tmp_out = paths.ensure_inside(out_p.with_name(f".{out_p.stem}.{stamp}.tmp{out_p.suffix}"), "plik tymczasowy eksportu")

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
        *v_inputs,
        *audio_in_args,
        "-filter_complex_script", str(fc_script_path),
        "-map", "[vout]",
        "-map", f"{audio_idx}:a:0",
        *_encoder_args(enc_info["actual_encoder"], quality=quality, crf_override=crf_override, bitrate_kbps=bitrate_kbps),
        "-r", TL.fps_to_str(t_fps),
        *audio_plan["ffmpeg_args"],
    ]
    if container == "mp4" and "-movflags" not in cmd:
        cmd += ["-movflags", "+faststart"]
    cmd.append(str(tmp_out))

    prep_seconds = round(time.perf_counter() - t_prep0, 3)

    cancelled = False
    stderr_lines: list[str] = []
    t_enc0 = time.perf_counter()

    from src.process_utils import silent_popen, stream_pipe
    with power.keep_awake() as awake_ok:
        proc = silent_popen(
            cmd, env=TL.ffmpeg_env(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            log_module="ffmpeg", log_cmd=True, log_level="INFO",
        )
        tel = _RenderTelemetry(proc.pid).start()

        err_t = stream_pipe(proc.stderr, log_module="ffmpeg", level="WARNING", collect=stderr_lines)

        cur_frame = 0
        cur_fps = 0.0
        cur_size = 0
        last_emit = 0.0

        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if cancel_check and cancel_check():
                    cancelled = True
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
                    break

                line = raw_line.strip()
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k == "frame" and v.isdigit():
                    cur_frame = int(v)
                elif k == "fps":
                    try:
                        cur_fps = float(v)
                    except ValueError:
                        pass
                elif k == "total_size" and v.isdigit():
                    cur_size = int(v)
                elif k == "progress":
                    now_t = time.perf_counter()
                    if on_progress and (v == "end" or now_t - last_emit >= 0.2):
                        last_emit = now_t
                        elapsed = now_t - t_enc0
                        pct = min(100.0, 100.0 * cur_frame / max(1, expected_frames))
                        avg_fps = cur_frame / max(0.05, elapsed)
                        rem_f = max(0, expected_frames - cur_frame)
                        eta_s = (rem_f / avg_fps) if avg_fps > 0.1 else None
                        snap = tel.sample()
                        on_progress({
                            "frame": cur_frame,
                            "total_frames": expected_frames,
                            "percent": round(pct, 1),
                            "fps": round(cur_fps or avg_fps, 2),
                            "avg_fps": round(avg_fps, 2),
                            "elapsed_s": round(elapsed, 2),
                            "eta_s": round(eta_s, 1) if eta_s is not None else None,
                            "size_bytes": cur_size,
                            "cpu_pct": snap.get("cpu_pct"),
                            "gpu_util": snap.get("gpu_util"),
                            "vram_used": snap.get("vram_used"),
                            "ram_used": snap.get("ram_used"),
                            "power_w": snap.get("power_w"),
                        })
            rc = proc.wait(timeout=60)
        finally:
            err_t.join(timeout=5)
            tel_summary = tel.stop()
            fc_script_path.unlink(missing_ok=True)
            if ass_path is not None:
                ass_path.unlink(missing_ok=True)

    render_seconds = round(time.perf_counter() - t_enc0, 3)

    if cancelled:
        tmp_out.unlink(missing_ok=True)
        return {
            "status": "cancelled",
            "cancelled": True,
            "output_path": None,
            "prep_seconds": prep_seconds,
            "render_seconds": render_seconds,
            "keep_awake": awake_ok,
        }

    if rc != 0 or not tmp_out.exists() or tmp_out.stat().st_size == 0:
        tmp_out.unlink(missing_ok=True)
        err_msg = "\n".join(stderr_lines[-15:]) or f"FFmpeg zwrócił kod {rc}"
        raise RuntimeError(f"Błąd renderowania FFmpeg ({enc_info['actual_encoder']}, rc={rc}): {err_msg}")

    # 1.0.13 §8B: Atomic promote to final destination with Windows file-lock resilience.
    # Never delete an existing locked export and never lose a validly rendered tmp_out.
    orig_out_p = out_p
    saved_as_new_file = False
    locked_original_path = None
    replaced = False
    for attempt in range(6):
        try:
            os.replace(tmp_out, out_p)
            replaced = True
            break
        except PermissionError:
            import gc
            gc.collect()
            time.sleep(0.25 * (attempt + 1))
    if not replaced:
        from src import logging_hub as LH
        stamp = time.strftime("%Y%m%d_%H%M%S")
        alt_p = out_p.with_name(f"{out_p.stem}_{stamp}{out_p.suffix}")
        suffix_idx = 1
        while alt_p.exists():
            alt_p = out_p.with_name(f"{out_p.stem}_{stamp}_{suffix_idx}{out_p.suffix}")
            suffix_idx += 1
        os.replace(tmp_out, alt_p)
        locked_original_path = str(orig_out_p)
        saved_as_new_file = True
        out_p = alt_p
        LH.log(
            "editing.renderer",
            "WARNING",
            f"Docelowy plik eksportu był zablokowany przez inny proces ({locked_original_path}); "
            f"poprzedni eksport został zachowany, a nowy render zapisano jako: {out_p}",
        )

    # Post-export verification with ffprobe (§9, §12, §13)
    sync_check = AUD.verify_audio_video_sync(
        out_p, bundle.audio_probe, expected_duration_s=expected_dur_s,
        target_fps=t_fps, is_excerpt=is_excerpt,
    )
    out_bytes = out_p.stat().st_size
    avg_fps_final = round(expected_frames / max(0.01, render_seconds), 2)
    a2v_measured = measure_after_render(out_p, plan, bundle, guard, dst_w, dst_h, range_seconds)

    return {
        "status": "completed",
        "cancelled": False,
        "output_path": str(out_p),
        "saved_as_new_file": saved_as_new_file,
        "locked_original_path": locked_original_path,
        "container": container,
        "encoder": enc_info,
        "quality": quality,
        "bitrate_kbps": bitrate_kbps,
        "width": dst_w,
        "height": dst_h,
        "fps_rational": TL.fps_to_str(t_fps),
        "fit_mode": eff_fit,
        "expected_frames": expected_frames,
        "expected_duration_s": round(expected_dur_s, 4),
        "shots_count": len(shots),
        "subtitles_count": len(sub_events),
        "transition_issues": tr_issues,
        "audio_plan": audio_plan,
        "sync_verification": sync_check,
        "prep_seconds": prep_seconds,
        "render_seconds": render_seconds,
        "total_seconds": round(prep_seconds + render_seconds, 3),
        "average_fps": avg_fps_final,
        "output_size_bytes": out_bytes,
        "output_size_mb": round(out_bytes / (1024 * 1024), 2),
        "telemetry": tel_summary,
        "keep_awake": awake_ok,
        "a2v_sync": {"plan": guard.get("plan"), "ffmpeg": guard.get("ffmpeg"), "measured": a2v_measured,
                     "stale_sources": guard.get("stale")},
    }


def _take_paths(bundle) -> dict:
    va = bundle.video_assets or {}
    out = {}
    for cid, c in (va.get("clips") or {}).items():
        v = (va.get("videos") or {}).get(c.get("chosen")) or {}
        if v.get("path"):
            out[cid] = Path(bundle.project_dir) / v["path"]
    return out


def export_guard(plan: dict, bundle, width: int, height: int, fit_mode: str = "crop", allow_stale_sources: bool = False,
                 segments: list | None = None) -> dict:
    """1.0.20 final checks before FFmpeg: current sources (SHA-256) and absolute A2V anchors (plan + filter graph)."""
    from src import logging_hub as LH
    from src.editing import sync_verify as SV
    from src.videogen import currency as CUR
    pdir = Path(getattr(bundle, "project_dir", None) or ".")
    used = {s.get("orig_clip_id") or s.get("clip_id") for s in plan.get("shots") or []}
    ia_p = pdir / "assets" / "image_assets.json"
    ia = json.loads(ia_p.read_text(encoding="utf-8")) if ia_p.exists() else None
    stale = CUR.stale_clips(ia, bundle.video_assets, used)
    if stale:
        msg = ("filmy nieaktualne względem zaakceptowanego obrazu startowego: " + CUR.describe(stale)
               + " — wygeneruj je ponownie albo przywróć poprzedni obraz.")
        if not allow_stale_sources:
            LH.log("export", "ERROR", "Eksport zablokowany — " + msg)
            raise RuntimeError("Eksport zablokowany — " + msg)
        LH.log("export", "WARNING", "Podgląd: " + msg)
    out = {"stale": [r["clip_id"] for r in stale], "anchors": {}}
    anchors = SV.anchors_from_assets(bundle.video_assets)
    if not anchors or not any((s.get("orig_clip_id") or s.get("clip_id")) in anchors for s in plan.get("shots") or []):
        return out
    out["anchors"] = anchors
    derived = any(s.get("orig_clip_id") for s in plan.get("shots") or [])
    if not derived:
        pv = SV.validate_plan(plan, anchors, bundle.clip_probes)
        out["plan"] = {k: pv[k] for k in ("pass", "checked_shots", "max_abs_error_frames", "issues")}
        if not pv["pass"]:
            msg = "; ".join(i["message_pl"] for i in pv["issues"][:4])
            LH.log("export.lipsync", "ERROR", "Synchronizacja A2V naruszona w planie montażu: " + msg)
            raise RuntimeError("Eksport zablokowany — ujęcia Lip-Sync (LTX A2V) rozjechałyby się z wokalem: " + msg +
                               ". Przelicz montaż (kotwice A2V zostaną przywrócone) albo cofnij ręczną zmianę ujęcia.")
    if derived and segments is None:
        return out  # P7: the caller (postprocess.produce) passes its segments
    rg = SV.validate_render_graph(plan, bundle, anchors, width, height, fit_mode, segments=segments)
    out["ffmpeg"] = {"pass": rg["pass"], "rows": rg["rows"], "issues": rg["issues"]}
    if not rg["pass"]:
        msg = "; ".join(i["message_pl"] for i in rg["issues"][:4])
        LH.log("export.lipsync", "ERROR", "Parametry FFmpeg przesuwają ujęcia A2V: " + msg)
        raise RuntimeError("Eksport zablokowany — " + msg)
    LH.log("export.lipsync", "INFO", f"Kotwice A2V zweryfikowane przed renderem: {len(rg['rows'])} ujęć, "
                                     f"maks. błąd {max((abs(r['error_frames']) for r in rg['rows']), default=0):.3f} kl. "
                                     f"(FFmpeg: {', '.join(r['shot_id'] + ' ' + r['ffmpeg_trim'].split(']')[-1] for r in rg['rows'][:8])})")
    return out


def measure_after_render(out_p, plan, bundle, guard, width, height, range_seconds) -> dict | None:
    """Frame-match every A2V shot of the written file against its take (skipped for excerpts)."""
    anchors = (guard or {}).get("anchors")
    if not anchors:
        return None
    if range_seconds is not None:
        return {"skipped": "fragment eksportu — pomiar tylko dla pełnego teledysku"}
    from src import logging_hub as LH
    from src.editing import sync_verify as SV
    m = SV.measure_render_sync(out_p, plan, _take_paths(bundle), anchors, width, height)
    LH.log("export.lipsync", "INFO" if m["pass"] else "ERROR",
           "Pomiar synchronizacji A2V w pliku: " + ", ".join(
               f"{r['shot_id']}/{r['clip_id']} {r.get('measured_drift_frames', '?'):+} kl." if isinstance(
                   r.get("measured_drift_frames"), int) else f"{r['shot_id']}/{r['clip_id']} {r.get('status')}"
               for r in m["shots"]))
    if not m["pass"]:
        raise RuntimeError("Pomiar po renderze wykrył rozjazd ujęć Lip-Sync z wokalem: " + ", ".join(
            f"{r['shot_id']} ({r['clip_id']}) {r['measured_drift_frames']:+d} kl." for r in m["desync"])
            + f". Plik {Path(out_p).name} nie jest poprawny.")
    return m
