"""P7 GPU postprocessing worker (runs in environments\\comfyui: Python 3.13, torch cu130, nvvfx, spandrel).

    environments\\comfyui\\Scripts\\python.exe -m src.postprocess.worker <jobs.json>

Streams every segment frame by frame (FFmpeg rawvideo pipes): decode -> exact crop -> [interpolate at the
exact fractional source position] -> [upscale] -> lossless NVENC intermediate (HEVC, yuv444p, BT.709).
Never holds a whole shot in memory: at most two decoded source frames (and their upscaled versions) live on
the GPU. Interpolation only uses frames of the segment's own clip, so it never crosses a cut.
Progress / results are JSON lines on stdout. A file ``<jobs>.cancel`` stops the worker between frames.
"""
from __future__ import annotations

import src  # noqa: F401  (J:\VClipMk path guard + env redirects)
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from src import paths
from src.postprocess import geometry as GEO
from src.process_utils import silent_popen

COMFY = paths.ROOT / "engines" / "ComfyUI"
FFMPEG = "ffmpeg"


def emit(**kw):
    sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def ffenv():
    env = paths.child_env()
    fc = paths.CACHE / "fontconfig"
    env.setdefault("FONTCONFIG_PATH", str(fc))
    return env


# ---------------------------------------------------------------- decoding / encoding
class FrameReader:
    """Sequential RGB frame reader for source frames [a, b) of a clip, cropped at source resolution."""

    def __init__(self, path, a, b, crop, w, h):
        cx, cy, cw, ch = crop
        self.w, self.h = cw, ch
        vf = (f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS,crop={cw}:{ch}:{cx}:{cy},"
              f"scale=in_color_matrix=bt709:in_range=tv:out_range=pc,format=rgb24")
        self.p = silent_popen([FFMPEG, "-v", "error", "-i", str(path), "-vf", vf, "-fps_mode", "passthrough",
                               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=ffenv(), bufsize=cw * ch * 3 * 2,
                              log_module="postprocess.ffmpeg", log_cmd=False)
        self.idx = a
        self.size = cw * ch * 3

    def next(self):
        buf = self.p.stdout.read(self.size)
        if len(buf) < self.size:
            return None
        self.idx += 1
        return np.frombuffer(buf, dtype=np.uint8).reshape(self.h, self.w, 3)

    def close(self):
        try:
            self.p.stdout.close()
        except Exception:
            pass
        self.p.kill()
        self.p.wait()


class FrameWriter:
    def __init__(self, out, w, h, fps, encoder="hevc_nvenc"):
        self.tmp = Path(str(out) + ".part.mkv")
        if encoder == "hevc_nvenc":
            venc = ["-c:v", "hevc_nvenc", "-tune", "lossless", "-preset", "p4"]
        else:  # CPU fallback (still lossless)
            venc = ["-c:v", "ffv1", "-level", "3", "-slices", "16"]
        cmd = [FFMPEG, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", fps, "-i", "-",
               "-vf", "scale=in_range=pc:out_color_matrix=bt709:out_range=tv,format=yuv444p",
               *venc, "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
               "-an", str(self.tmp)]
        self.p = silent_popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, env=ffenv(),
                              log_module="postprocess.ffmpeg", log_cmd=False)
        self.out = Path(out)
        self.frames = 0

    def write(self, rgb_u8: np.ndarray):
        self.p.stdin.write(rgb_u8.tobytes())
        self.frames += 1

    def finish(self):
        self.p.stdin.close()
        err = self.p.stderr.read().decode("utf-8", "replace")
        rc = self.p.wait()
        if rc != 0:
            self.tmp.unlink(missing_ok=True)
            raise RuntimeError(f"FFmpeg (intermediate) rc={rc}: {err[-400:]}")
        os.replace(self.tmp, self.out)

    def abort(self):
        try:
            self.p.stdin.close()
        except Exception:
            pass
        self.p.kill()
        self.p.wait()
        for _ in range(50):  # Windows may keep the handle of a just-killed process for a moment
            try:
                self.tmp.unlink(missing_ok=True)
                return
            except PermissionError:
                time.sleep(0.1)


def to_gpu(rgb: np.ndarray) -> torch.Tensor:  # HWC u8 -> CHW float [0,1] cuda
    return torch.from_numpy(rgb.copy()).cuda(non_blocking=True).permute(2, 0, 1).float().div_(255.0)


def to_u8(t: torch.Tensor) -> np.ndarray:  # CHW float -> HWC u8 cpu
    return t.clamp(0, 1).mul(255.0).round_().byte().permute(1, 2, 0).contiguous().cpu().numpy()


def resize_exact(t: torch.Tensor, w: int, h: int, method: str = "bicubic") -> torch.Tensor:
    if t.shape[-1] == w and t.shape[-2] == h:
        return t
    return F.interpolate(t.unsqueeze(0), size=(h, w), mode=method, align_corners=False, antialias=True).squeeze(0)


# ---------------------------------------------------------------- upscalers
class LanczosUp:
    """Baseline without AI. torch has no lanczos kernel, so we use antialiased bicubic on the GPU.
    (The P6 renderer path keeps true FFmpeg lanczos for the non-AI 'ffmpeg' route.)"""
    name, version = "bicubic_aa", "torch"

    def __call__(self, t, w, h):
        return resize_exact(t, w, h)


class VsrUp:
    name = "nvidia_rtx_vsr"

    def __init__(self, quality="HIGH", strength=None):
        import nvvfx
        self.nvvfx = nvvfx
        self.quality = quality
        self.strength = strength
        self.version = getattr(nvvfx, "__version__", "0.2.0.0")
        self.fx = None
        self.dims = None

    def __call__(self, t, w, h):
        in_w, in_h = int(t.shape[-1]), int(t.shape[-2])
        if t.ndim != 3 or t.shape[0] != 3 or t.dtype != torch.float32 or not t.is_cuda:
            raise RuntimeError(
                f"[VSR_PARAM_ERROR] Nieprawidłowy tensor dla NVIDIA RTX VSR: "
                f"shape={tuple(t.shape)}, dtype={t.dtype}, device={t.device} (wymagane: (3,H,W) float32 cuda)."
            )
        ok, reason = GEO.validate_vsr_params(in_w, in_h, w, h)
        if not ok:
            raise RuntimeError(
                f"[VSR_PARAM_ERROR] {reason} (wejście={in_w}×{in_h}, wyjście={w}×{h}, "
                f"jakość={self.quality}, dtype={t.dtype})."
            )
        in_dims = (in_w, in_h, w, h)
        try:
            if self.fx is None or self.dims != in_dims:
                self.close()
                from nvvfx import VideoSuperRes
                kw = {"quality": VideoSuperRes.QualityLevel[self.quality]}
                if self.strength is not None:
                    kw["strength"] = float(self.strength)
                self.fx = VideoSuperRes(**kw)
                self.fx.output_width, self.fx.output_height = w, h
                self.fx.load()
                self.dims = in_dims
            r = self.fx.run(t.contiguous())
            return torch.from_dlpack(r.image).clone()
        except Exception as exc:
            raise RuntimeError(
                f"[VSR_PARAM_ERROR] Błąd NVIDIA RTX VSR ({in_w}×{in_h} → {w}×{h}, "
                f"skala={w / max(1, in_w):.2f}×/{h / max(1, in_h):.2f}×, jakość={self.quality}): {exc}"
            ) from exc

    def close(self):
        if self.fx is not None:
            try:
                self.fx.close() if hasattr(self.fx, "close") else None
            except Exception:
                pass
            self.fx = None


class EsrganUp:
    name = "real_esrgan"

    def __init__(self, model_file="RealESRGAN_x4plus.pth", tile=512, overlap=32):
        from spandrel import ModelLoader
        p = paths.MODELS / "comfyui" / "upscale_models" / model_file
        self.desc = ModelLoader().load_from_file(str(p))
        self.model = self.desc.model.cuda().eval().half()
        self.scale = int(self.desc.scale)
        self.version = model_file
        self.tile, self.overlap = tile, overlap

    @torch.inference_mode()
    def _run(self, x):  # x: 1CHW half
        _, _, H, W = x.shape
        if max(H, W) <= self.tile:
            return self.model(x)
        s, t, o = self.scale, self.tile, self.overlap
        out = torch.zeros((1, 3, H * s, W * s), device=x.device, dtype=torch.float32)
        wsum = torch.zeros((1, 1, H * s, W * s), device=x.device, dtype=torch.float32)
        ys = list(range(0, max(1, H - o), t - o))
        xs = list(range(0, max(1, W - o), t - o))
        for y0 in ys:
            for x0 in xs:
                y1, x1 = min(H, y0 + t), min(W, x0 + t)
                y0b, x0b = max(0, y1 - t), max(0, x1 - t)
                tile = self.model(x[:, :, y0b:y1, x0b:x1]).float()
                th, tw = tile.shape[-2:]
                m = torch.ones((1, 1, th, tw), device=x.device)
                f = o * s
                if f > 0:  # linear feather on inner edges -> no visible seams
                    ramp = torch.linspace(0, 1, f, device=x.device)
                    if y0b > 0:
                        m[:, :, :f, :] *= ramp.view(1, 1, f, 1)
                    if y1 < H:
                        m[:, :, -f:, :] *= ramp.flip(0).view(1, 1, f, 1)
                    if x0b > 0:
                        m[:, :, :, :f] *= ramp.view(1, 1, 1, f)
                    if x1 < W:
                        m[:, :, :, -f:] *= ramp.flip(0).view(1, 1, 1, f)
                out[:, :, y0b * s:y1 * s, x0b * s:x1 * s] += tile * m
                wsum[:, :, y0b * s:y1 * s, x0b * s:x1 * s] += m
        return out / wsum.clamp_min(1e-6)

    def __call__(self, t, w, h):
        with torch.inference_mode():
            y = self._run(t.unsqueeze(0).half()).float().squeeze(0).clamp(0, 1)
            return resize_exact(y, w, h)


# ---------------------------------------------------------------- interpolators
class VfgInterp:
    name = "nvidia_rtx_vfg"

    def __init__(self, mode="MEDIUM", auto_shot_change=True):
        import nvvfx
        self.mode = mode
        self.auto = auto_shot_change
        self.version = getattr(nvvfx, "__version__", "0.2.0.0")
        self.fx = None
        self.dims = None

    def __call__(self, a, b, t):
        dims = (a.shape[-1], a.shape[-2])
        if self.fx is None or self.dims != dims:
            self.close()
            from nvvfx import VideoFrameGeneration
            self.fx = VideoFrameGeneration(VideoFrameGeneration.Mode[self.mode], automatic_shot_change_detection_enabled=self.auto)
            self.fx.input_width, self.fx.input_height = dims
            self.fx.load()
            self.dims = dims
        r = self.fx.run_at_timestep(a.contiguous(), b.contiguous(), float(t))
        return torch.from_dlpack(r.image).clone()

    def close(self):
        if self.fx is not None:
            try:
                self.fx.close() if hasattr(self.fx, "close") else None
            except Exception:
                pass
            self.fx = None


class ComfyInterp:
    """RIFE 4.26 / FILM through ComfyUI's own built-in model code (comfy_extras.frame_interpolation_models)."""

    def __init__(self, model_file="rife_v4.26.safetensors"):
        if str(COMFY) not in sys.path:
            sys.path.insert(0, str(COMFY))
        import comfy.utils
        from comfy_extras.nodes_frame_interpolation import FrameInterpolationModelLoader
        sd = comfy.utils.load_torch_file(str(paths.MODELS / "comfyui" / "frame_interpolation" / model_file), safe_load=True)
        self.model = FrameInterpolationModelLoader._detect_and_load(sd).eval().half().cuda()
        self.align = int(getattr(self.model, "pad_align", 64) or 64)
        self.name = "film" if "film" in model_file else "rife"
        self.version = model_file
        self._feat = {}

    @torch.inference_mode()
    def __call__(self, a, b, t):
        H, W = a.shape[-2:]
        ph, pw = (-H) % self.align, (-W) % self.align
        x0 = F.pad(a.unsqueeze(0), (0, pw, 0, ph), mode="reflect").half()
        x1 = F.pad(b.unsqueeze(0), (0, pw, 0, ph), mode="reflect").half()
        if self.name == "rife":
            ts = torch.full((1, 1, H + ph, W + pw), float(t), device=a.device, dtype=torch.float16)
            y = self.model(x0, x1, timestep=ts)
        else:
            y = self.model(x0, x1, timestep=float(t))
        return y[0, :, :H, :W].float().clamp_(0, 1)


# ---------------------------------------------------------------- job execution
def make_upscaler(cfg):
    kind = (cfg or {}).get("kind", "none")
    if kind == "vsr":
        return VsrUp(cfg.get("quality", "HIGH"), cfg.get("strength"))
    if kind == "esrgan":
        return EsrganUp(cfg.get("model", "RealESRGAN_x4plus.pth"), int(cfg.get("tile", 512)))
    return LanczosUp()


def make_interp(cfg):
    kind = (cfg or {}).get("kind", "none")
    if kind == "vfg":
        return VfgInterp(cfg.get("mode", "MEDIUM"), bool(cfg.get("auto_shot_change", True)))
    if kind in ("rife", "film"):
        return ComfyInterp(cfg.get("model", "rife_v4.26.safetensors" if kind == "rife" else "film_net_fp16.safetensors"))
    return None


def run_segment(job, up, interp, order, cancel_file, encoder):
    g = job["geometry"]
    positions = job["positions"]
    n = len(positions)
    a = max(0, int(math.floor(min(positions))))
    b = min(int(job["src_frames"]), int(math.floor(max(positions))) + 2)
    reader = FrameReader(job["src_path"], a, b, (g["crop_x"], g["crop_y"], g["crop_w"], g["crop_h"]), g["src_w"], g["src_h"])
    writer = FrameWriter(job["out_path"], g["dst_w"], g["dst_h"], job["fps"], encoder)
    cache = {}  # source index -> (raw CHW, upscaled CHW or None)
    scaling = job.get("scaling") or GEO.decide_clip_scaling(
        g["crop_w"], g["crop_h"], g["scaled_w"], g["scaled_h"], getattr(up, "name", "none")
    )
    use_ai_up = bool(scaling.get("use_ai")) and up is not None and getattr(up, "name", "bicubic_aa") != "bicubic_aa"
    stats = {"interpolated": 0, "duplicated": 0, "upscaled": 0, "non_ai_scaled": 0, "decoded": 0,
             "scaling_mode": scaling.get("mode", "unknown")}
    use_interp = interp is not None and not job.get("static")
    pad = (g["pad_x"], g["pad_y"], g["scaled_w"], g["scaled_h"])

    def src(i):
        i = max(a, min(b - 1, i))
        while i not in cache:
            fr = reader.next()
            if fr is None:  # clip shorter than probe: hold last decoded frame
                last = max(cache) if cache else None
                if last is None:
                    raise RuntimeError("Brak klatek źródłowych")
                cache[i] = cache[last]
                break
            cache[reader.idx - 1] = [to_gpu(fr), None]
            stats["decoded"] += 1
        for k in [k for k in cache if k < i - 1]:
            del cache[k]
        return cache[i]

    def _scale_frame(pic):
        if pic.shape[-1] == g["scaled_w"] and pic.shape[-2] == g["scaled_h"]:
            return pic
        if use_ai_up:
            stats["upscaled"] += 1
            return resize_exact(up(pic, g["ai_w"], g["ai_h"]), g["scaled_w"], g["scaled_h"])
        stats["non_ai_scaled"] += 1
        return resize_exact(pic, g["scaled_w"], g["scaled_h"])

    def upscaled(entry):
        if entry[1] is None:
            entry[1] = _scale_frame(entry[0])
        return entry[1]

    def finalize(pic):
        if pad[0] or pad[1]:
            canvas = torch.zeros((3, g["dst_h"], g["dst_w"]), device=pic.device)
            canvas[:, pad[1]:pad[1] + pad[3], pad[0]:pad[0] + pad[2]] = pic
            pic = canvas
        return to_u8(pic)

    try:
        t0 = time.perf_counter()
        for j, p in enumerate(positions):
            if cancel_file and os.path.exists(cancel_file):
                raise KeyboardInterrupt
            i0 = int(math.floor(p + 1e-6))
            frac = p - i0
            if frac < 1e-4 or frac > 1 - 1e-4 or not use_interp:
                k = int(round(p)) if (not use_interp or frac > 1 - 1e-4) else i0
                out = upscaled(src(k))
                if 1e-4 <= frac <= 1 - 1e-4:
                    stats["duplicated"] += 1  # static board or interpolation disabled: nearest source frame
            else:
                e0, e1 = src(i0), src(i0 + 1)
                if order == "upscale_first":
                    out = interp(upscaled(e0), upscaled(e1), frac)
                else:
                    mid = interp(e0[0], e1[0], frac)
                    out = _scale_frame(mid)
                stats["interpolated"] += 1
            writer.write(finalize(out))
            if j % 12 == 0 or j == n - 1:
                el = time.perf_counter() - t0
                emit(event="progress", seg_id=job["seg_id"], frame=j + 1, frames=n, fps=round((j + 1) / max(el, 1e-3), 2),
                     vram=round(torch.cuda.max_memory_allocated() / 2 ** 30, 3))
        reader.close()
        writer.finish()
    except BaseException:
        reader.close()
        writer.abort()
        raise
    return stats


def main(argv):
    spec = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    cancel_file = spec.get("cancel_file")
    t_load = time.perf_counter()
    torch.cuda.reset_peak_memory_stats()
    any_ai_up = any((j.get("scaling") or {}).get("use_ai", True) for j in spec["jobs"])
    up = make_upscaler(spec.get("upscaler")) if any_ai_up else LanczosUp()
    interp = make_interp(spec.get("interpolator"))
    load_s = time.perf_counter() - t_load
    emit(event="loaded", load_seconds=round(load_s, 3), upscaler=getattr(up, "name", None),
         interpolator=getattr(interp, "name", None) if interp else None,
         versions={"upscaler": getattr(up, "version", None), "interpolator": getattr(interp, "version", None) if interp else None})
    order = spec.get("order", "interp_first")
    encoder = spec.get("intermediate_encoder", "hevc_nvenc")
    try:
        torch.set_grad_enabled(False)
        for job in spec["jobs"]:
            ts = time.perf_counter()
            with torch.inference_mode():
                st = run_segment(job, up, interp, order, cancel_file, encoder)
            emit(event="segment_done", seg_id=job["seg_id"], seconds=round(time.perf_counter() - ts, 3), stats=st,
                 frames=len(job["positions"]), out_path=job["out_path"])
    except KeyboardInterrupt:
        emit(event="cancelled")
        return 3
    finally:
        for o in (up, interp):
            if o is not None and hasattr(o, "close"):
                o.close()
        peak = torch.cuda.max_memory_allocated() / 2 ** 30
        del up, interp
        torch.cuda.empty_cache()
        emit(event="released", torch_peak_vram_gib=round(peak, 3))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
