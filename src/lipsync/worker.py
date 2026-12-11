"""VClipMk 1.0.11: Isolated MuseTalk 1.5 GPU worker (runs in ``environments\\musetalk``).

    environments\\musetalk\\Scripts\\python.exe -m src.lipsync.worker <spec.json>

Loads MuseTalk 1.5 (FP16 UNet + SD-VAE-ft-mse + Whisper-tiny + BiSeNet + MTCNN + InceptionResnetV1)
ONCE per queue, caches face detection/tracking per clip under ``J:\\VClipMk\\cache\\lipsync\\``,
processes all queued clips with progress JSON lines on stdout, supports cancel between batches,
and releases VRAM cleanly on exit. Zero visible console windows.
"""
from __future__ import annotations

import src  # noqa: F401  (J:\VClipMk write guard + env redirects)
import copy
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import soundfile as sf
import torch
from PIL import Image
from transformers import WhisperModel

# PyTorch 2.6+ defaults torch.load(..., weights_only=True), which breaks MuseTalk's legacy .tar resnet18 checkpoint.
_ORIG_TORCH_LOAD = torch.load


def _compat_torch_load(*args, **kwargs):
    kwargs.setdefault("weights_only", False)
    return _ORIG_TORCH_LOAD(*args, **kwargs)


torch.load = _compat_torch_load

from src import paths
from src.lipsync import MUSETALK_MODELS, MUSETALK_REPO
from src.lipsync.qc import evaluate_lipsync_qc, evaluate_mouth_animation, interpolate_short_gaps, merge_animation_verdict
from src.process_utils import silent_popen, silent_run

if str(MUSETALK_REPO) not in sys.path:
    sys.path.insert(0, str(MUSETALK_REPO))

from musetalk.models.unet import PositionalEncoding, UNet  # noqa: E402
from musetalk.models.vae import VAE  # noqa: E402
from musetalk.utils.audio_processor import AudioProcessor  # noqa: E402
from musetalk.utils.blending import get_image  # noqa: E402
from musetalk.utils.face_parsing import FaceParsing  # noqa: E402
from musetalk.utils.face_parsing.model import BiSeNet  # noqa: E402


def emit(**kw) -> None:
    sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
    sys.stdout.flush()


class _ProjectFaceParsing(FaceParsing):
    """FaceParsing subclass loading BiSeNet weights strictly from ``J:\\VClipMk\\models\\musetalk``."""

    def model_init(self, resnet_path=None, model_pth=None):
        rp = str(MUSETALK_MODELS / "face-parse-bisent" / "resnet18-5c106cde.pth")
        mp = str(MUSETALK_MODELS / "face-parse-bisent" / "79999_iter.pth")
        net = BiSeNet(rp)
        if torch.cuda.is_available():
            net.cuda()
            net.load_state_dict(torch.load(mp, weights_only=False))
        else:
            net.load_state_dict(torch.load(mp, map_location="cpu", weights_only=False))
        net.eval()
        return net


def _auto_batch_size(requested: int | None = None) -> int:
    if requested and int(requested) > 0:
        return int(requested)
    if torch.cuda.is_available():
        try:
            free_b, total_b = torch.cuda.mem_get_info()
            free_gib = free_b / (1024 ** 3)
            if free_gib >= 10.0:
                return 8
            if free_gib >= 6.0:
                return 4
            return 2
        except Exception:
            return 8
    return 2


def _read_video_frames(video_path: Path, target_fps: float | None = None) -> tuple[list[np.ndarray], float, int, int]:
    """Decode BGR frames via OpenCV (or FFmpeg resample if target_fps differs) without opening a console."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Nie można otworzyć klipu wideo: {video_path}")
    src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    frames = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        frames.append(fr)
    cap.release()
    if not frames:
        raise RuntimeError(f"Brak klatek w klipie wideo: {video_path}")

    if target_fps is not None and abs(float(target_fps) - src_fps) > 0.05:
        # Exact-duration resampling via nearest-time frame indexing (zero playback speed change)
        dur = len(frames) / src_fps
        n_target = max(1, int(round(dur * float(target_fps))))
        resampled = []
        for i in range(n_target):
            t = i / float(target_fps)
            idx = min(len(frames) - 1, max(0, int(round(t * src_fps))))
            resampled.append(frames[idx])
        return resampled, src_fps, w, h
    return frames, src_fps, w, h


def _write_video_ffmpeg(
    frames_bgr: list[np.ndarray],
    out_mp4: Path,
    fps: float,
    audio_path: Path | None = None,
    crf: int = 16,
) -> None:
    """Encode BGR frames to H.264/yuv420p/BT.709 MP4 via silent FFmpeg pipe, optionally muxing audio."""
    if not frames_bgr:
        raise RuntimeError("Brak klatek do zapisu Lip-Sync.")
    h, w = frames_bgr[0].shape[:2]
    out_mp4 = paths.ensure_inside(out_mp4, "wynik Lip-Sync MP4")
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_mp4.with_suffix(".tmp.mp4")

    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", f"{fps:.6f}", "-i", "-",
    ]
    if audio_path and audio_path.exists():
        cmd += ["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k", "-shortest"]
    else:
        cmd += ["-an"]
    cmd += [
        "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-movflags", "+faststart",
        str(tmp),
    ]
    proc = silent_popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, env=paths.child_env(),
                        log_module="lipsync.ffmpeg", log_cmd=False)
    try:
        assert proc.stdin is not None
        for fr in frames_bgr:
            proc.stdin.write(np.ascontiguousarray(fr).tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        rc = proc.wait()
        if rc != 0:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"FFmpeg (lipsync) rc={rc}: {err[-400:]}")
        os.replace(tmp, out_mp4)
    except BaseException:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
        tmp.unlink(missing_ok=True)
        raise


def imread_unicode(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """1.0.14: Unicode-safe image read. ``cv2.imread`` cannot open non-ASCII Windows paths (e.g. Polish ``ę``)."""
    try:
        buf = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, flags)


class ReferenceFaceError(RuntimeError):
    """The vocalist reference image cannot be read or contains no detectable face."""


# BiSeNet (CelebAMask-HQ) classes: 1 skin, 10 nose, 11 inner mouth, 12 upper lip, 13 lower lip
_LIP_CLASSES = (11, 12, 13)


def _cos_sim(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-8 or nb < 1e-8:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    if inter <= 0:
        return 0.0
    aa = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    ab = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / float(aa + ab - inter)


class FaceTracker:
    """MTCNN face detection + InceptionResnetV1 identity verification + temporal tracking."""

    def __init__(self, device: torch.device):
        from facenet_pytorch import InceptionResnetV1, MTCNN

        self.device = device
        self.mtcnn = MTCNN(keep_all=True, device=device, min_face_size=40, thresholds=[0.6, 0.7, 0.75])
        self.resnet = InceptionResnetV1(pretrained="vggface2").eval().to(device)

    @torch.inference_mode()
    def _embed_crop(self, rgb_crop: np.ndarray) -> np.ndarray | None:
        if rgb_crop is None or rgb_crop.size == 0 or min(rgb_crop.shape[:2]) < 16:
            return None
        img = cv2.resize(rgb_crop, (160, 160), interpolation=cv2.INTER_LINEAR)
        t = torch.from_numpy(img).permute(2, 0, 1).float().unsqueeze(0).to(self.device)
        t = (t - 127.5) / 128.0
        emb = self.resnet(t)[0].detach().cpu().numpy()
        return emb

    def reference_embedding(self, ref_path: str | Path | None) -> np.ndarray | None:
        """Embedding of the accepted vocalist reference. ``None`` only when no reference was given at all;
        an unreadable reference or one without a face raises :class:`ReferenceFaceError` (never silently ignored)."""
        if not ref_path:
            return None
        if not Path(ref_path).is_file():
            raise ReferenceFaceError(f"Brak pliku referencji wokalisty: {ref_path}")
        bgr = imread_unicode(ref_path)
        if bgr is None:
            raise ReferenceFaceError(f"Nie można odczytać referencji wokalisty (uszkodzony plik?): {ref_path}")
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        boxes, probs = self.mtcnn.detect(Image.fromarray(rgb))
        if boxes is not None and len(boxes) > 0:
            best_i = int(np.argmax([float(p or 0.0) for p in probs]))
            x1, y1, x2, y2 = [int(round(v)) for v in boxes[best_i]]
            h, w = rgb.shape[:2]
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w, x2), min(h, y2)
            emb = self._embed_crop(rgb[y1:y2, x1:x2])
            if emb is not None:
                return emb
        raise ReferenceFaceError(f"Na referencji wokalisty nie wykryto twarzy: {ref_path}")

    def detect_and_track(
        self,
        frames_bgr: list[np.ndarray],
        ref_emb: np.ndarray | None = None,
        sim_threshold: float = 0.40,
        max_interp_gap: int = 6,
    ) -> dict:
        """Return tracked bboxes per frame (only the target vocalist, never other musicians)."""
        bboxes: list[tuple[int, int, int, int] | None] = []
        id_scores: list[float] = []
        multi_face_flags: list[bool] = []
        multi_face_frames = 0
        ambiguous_frames = 0
        prev_box: tuple[int, int, int, int] | None = None
        locked_emb: np.ndarray | None = ref_emb
        clip_emb: np.ndarray | None = None

        for fr in frames_bgr:
            h, w = fr.shape[:2]
            rgb = cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)
            boxes, probs = self.mtcnn.detect(Image.fromarray(rgb))
            if boxes is None or len(boxes) == 0:
                bboxes.append(None)
                multi_face_flags.append(False)
                continue

            cands = []
            for box, prob in zip(boxes, probs):
                if prob is None or float(prob) < 0.75:
                    continue
                x1, y1, x2, y2 = [int(round(v)) for v in box]
                x1, y1 = max(0, x1), max(0, y1)
                x2, y2 = min(w, x2), min(h, y2)
                if x2 - x1 < 32 or y2 - y1 < 32:
                    continue
                cands.append((x1, y1, x2, y2, float(prob)))

            if not cands:
                bboxes.append(None)
                multi_face_flags.append(False)
                continue

            is_multi = len(cands) > 1
            multi_face_flags.append(is_multi)
            if is_multi:
                multi_face_frames += 1

            chosen = None
            chosen_sim = None
            chosen_emb = None

            if locked_emb is not None or clip_emb is not None:
                best_score = -1.0
                for x1, y1, x2, y2, prob in cands:
                    emb = self._embed_crop(rgb[y1:y2, x1:x2])
                    if emb is None:
                        continue
                    s_ref = _cos_sim(locked_emb, emb) if locked_emb is not None else -1.0
                    s_clip = _cos_sim(clip_emb, emb) if clip_emb is not None else -1.0
                    # Clip-local embedding handles expression / eye-closing / lighting changes inside the same shot
                    sim = max(s_ref, s_clip) if (locked_emb is not None and clip_emb is not None) else max(s_ref, s_clip)
                    iou_val = _iou(prev_box, (x1, y1, x2, y2)) if prev_box is not None else 0.0
                    score = sim + 0.15 * iou_val
                    if score > best_score:
                        best_score = score
                        chosen = (x1, y1, x2, y2)
                        chosen_sim = sim
                        chosen_emb = emb

                if chosen is None or chosen_sim is None:
                    bboxes.append(None)
                    continue
                if is_multi and chosen_sim < sim_threshold:
                    ambiguous_frames += 1
                    bboxes.append(None)  # Never animate a different musician when multiple faces appear!
                    continue
                if not is_multi and chosen_sim < sim_threshold:
                    cont_iou = _iou(prev_box, chosen) if prev_box is not None else 0.0
                    if chosen_sim < 0.18 or (prev_box is not None and cont_iou < 0.20 and chosen_sim < 0.30):
                        ambiguous_frames += 1
                        bboxes.append(None)
                        continue
            else:
                if len(cands) == 1:
                    x1, y1, x2, y2, _ = cands[0]
                    chosen = (x1, y1, x2, y2)
                    emb = self._embed_crop(rgb[y1:y2, x1:x2])
                    if emb is not None:
                        locked_emb = emb
                        chosen_emb = emb
                        chosen_sim = 1.0
                else:
                    ambiguous_frames += 1
                    if prev_box is not None:
                        chosen = max(((c[0], c[1], c[2], c[3]) for c in cands), key=lambda b: _iou(prev_box, b))
                        if _iou(prev_box, chosen) < 0.25:
                            bboxes.append(None)
                            continue
                    else:
                        chosen = min(
                            ((c[0], c[1], c[2], c[3]) for c in cands),
                            key=lambda b: abs(((b[0] + b[2]) * 0.5) / w - 0.5) + abs(((b[1] + b[3]) * 0.5) / h - 0.38),
                        )
                        emb = self._embed_crop(rgb[chosen[1]:chosen[3], chosen[0]:chosen[2]])
                        if emb is not None:
                            locked_emb = emb
                            chosen_emb = emb

            # Update adaptive in-clip vocalist embedding only on confident single-person matches
            if chosen_emb is not None and not is_multi and (chosen_sim is None or chosen_sim >= 0.28):
                if clip_emb is None:
                    clip_emb = chosen_emb.copy()
                else:
                    clip_emb = 0.85 * clip_emb + 0.15 * chosen_emb

            # Temporal EMA smoothing to avoid micro-jitter
            if prev_box is not None and chosen is not None and _iou(prev_box, chosen) > 0.35:
                alpha = 0.65
                chosen = tuple(int(round(alpha * c + (1.0 - alpha) * p)) for c, p in zip(chosen, prev_box))

            prev_box = chosen
            bboxes.append(chosen)
            if chosen_sim is not None:
                id_scores.append(float(chosen_sim))

        bboxes_interp, interp_indices = interpolate_short_gaps(bboxes, multi_face_flags, max_gap=max_interp_gap)
        return {
            "bboxes": bboxes_interp,
            "raw_bboxes": bboxes,
            "interpolated_indices": interp_indices,
            "id_scores": id_scores,
            "multi_face_frames": multi_face_frames,
            "ambiguous_frames": ambiguous_frames,
            "locked_emb": clip_emb if clip_emb is not None else locked_emb,
        }


class MuseTalkEngine:
    """Loaded once per worker queue (FP16 on RTX 5070 Ti SM120)."""

    def __init__(self, device: torch.device, use_fp16: bool = True):
        self.device = device
        self.use_fp16 = bool(use_fp16 and device.type == "cuda")
        self.dtype = torch.float16 if self.use_fp16 else torch.float32

        self.vae = VAE(model_path=str(MUSETALK_MODELS / "sd-vae"), use_float16=self.use_fp16)
        self.unet = UNet(
            unet_config=str(MUSETALK_MODELS / "musetalkV15" / "musetalk.json"),
            model_path=str(MUSETALK_MODELS / "musetalkV15" / "unet.pth"),
            use_float16=self.use_fp16,
            device=device,
        )
        self.pe = PositionalEncoding(d_model=384).to(device)
        if self.use_fp16:
            self.pe = self.pe.half()
        self.audio_processor = AudioProcessor(feature_extractor_path=str(MUSETALK_MODELS / "whisper"))
        self.whisper = WhisperModel.from_pretrained(str(MUSETALK_MODELS / "whisper")).to(device=device, dtype=self.dtype)
        self.whisper.requires_grad_(False)
        self.fp = _ProjectFaceParsing(left_cheek_width=90, right_cheek_width=90)
        self.tracker = FaceTracker(device)
        self.timesteps = torch.tensor([0], device=device)

    # ------------------------------------------------------------- 1.0.14 mouth geometry & compositing
    @torch.no_grad()
    def parse_crop(self, bgr_crop: np.ndarray) -> np.ndarray:
        """BiSeNet class map (512x512) of a BGR face crop."""
        im = Image.fromarray(cv2.cvtColor(np.ascontiguousarray(bgr_crop), cv2.COLOR_BGR2RGB)).resize((512, 512), Image.BILINEAR)
        t = self.fp.preprocess(im).unsqueeze(0)
        if torch.cuda.is_available():
            t = t.cuda()
        return self.fp.net(t)[0].squeeze(0).cpu().numpy().argmax(0)

    @staticmethod
    def mouth_geometry(par: np.ndarray) -> dict:
        """Inner-mouth area share and vertical opening (fraction of face-box height) from a BiSeNet map."""
        inner = par == 11
        lips = np.isin(par, _LIP_CLASSES)
        col = inner.sum(axis=0)
        return {
            "open_area": float(inner.mean()),
            "open_h": float(col.max()) / par.shape[0] if col.size else 0.0,
            "lips_area": float(lips.mean()),
        }

    @staticmethod
    def blend_mouth(frame: np.ndarray, face: np.ndarray, box: tuple[int, int, int, int],
                    par_orig: np.ndarray, par_gen: np.ndarray) -> tuple[np.ndarray, bool]:
        """Composite ONLY the mouth region (lips + inner mouth, feathered) of the generated face.

        MuseTalk regenerates the whole lower half of the crop; BiSeNet labels a microphone in front of the chin as
        skin/neck, so the official "jaw" mask paints over it. Restricting the paste to the lips area keeps the
        microphone, hands and the chin of the original LTX frame intact."""
        x1, y1, x2, y2 = box
        bw, bh = x2 - x1, y2 - y1
        lips = np.isin(par_orig, _LIP_CLASSES) | np.isin(par_gen, _LIP_CLASSES)
        lips[: par_orig.shape[0] * 2 // 5] = False  # only the regenerated lower part of the crop
        if int(lips.sum()) < 40:
            return frame, False
        ys, xs = np.nonzero(lips)
        mw = max(8, int(xs.max() - xs.min()))
        k = max(5, int(0.22 * mw)) | 1
        m = cv2.dilate(lips.astype(np.uint8) * 255, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
        m = cv2.resize(m, (bw, bh), interpolation=cv2.INTER_LINEAR).astype(np.float32) / 255.0
        sig = max(1.0, 0.06 * mw * bw / 512.0)
        m = cv2.GaussianBlur(m, (0, 0), sig)[..., None]
        out = frame.copy()
        roi = out[y1:y2, x1:x2].astype(np.float32)
        out[y1:y2, x1:x2] = np.clip(roi * (1.0 - m) + face.astype(np.float32) * m, 0, 255).astype(np.uint8)
        return out, True

    def mouth_series(self, frames_base: list[np.ndarray], frames_out: list[np.ndarray],
                     boxes: list[tuple[int, int, int, int] | None]) -> dict:
        """Per-frame mouth geometry of base and output plus the real pixel change in the mouth area."""
        n = min(len(frames_base), len(frames_out))
        s = {"base_open": [], "out_open": [], "base_open_h": [], "out_open_h": [], "mouth_diff": [], "bg_diff": []}
        for i in range(n):
            b = boxes[i] if i < len(boxes) else None
            if b is None:
                for k in s:
                    s[k].append(None)
                continue
            x1, y1, x2, y2 = b
            fb, fo = frames_base[i], frames_out[i]
            pb, po = self.parse_crop(fb[y1:y2, x1:x2]), self.parse_crop(fo[y1:y2, x1:x2])
            gb, go = self.mouth_geometry(pb), self.mouth_geometry(po)
            s["base_open"].append(gb["open_area"])
            s["out_open"].append(go["open_area"])
            s["base_open_h"].append(gb["open_h"])
            s["out_open_h"].append(go["open_h"])
            lips = np.isin(pb, _LIP_CLASSES) | np.isin(po, _LIP_CLASSES)
            d = np.abs(cv2.cvtColor(fb, cv2.COLOR_BGR2GRAY).astype(np.float32) - cv2.cvtColor(fo, cv2.COLOR_BGR2GRAY).astype(np.float32))
            if lips.any():
                ys, xs = np.nonzero(lips)
                bw, bh = x2 - x1, y2 - y1
                mx1, mx2 = x1 + int(xs.min() * bw / 512), x1 + int(np.ceil((xs.max() + 1) * bw / 512))
                my1, my2 = y1 + int(ys.min() * bh / 512), y1 + int(np.ceil((ys.max() + 1) * bh / 512))
                s["mouth_diff"].append(float(d[my1:my2, mx1:mx2].mean()) if (mx2 > mx1 and my2 > my1) else 0.0)
            else:
                s["mouth_diff"].append(0.0)
            mask = np.ones(d.shape, dtype=bool)
            mask[max(0, y1 - 20):y2 + 40, max(0, x1 - 20):x2 + 20] = False
            s["bg_diff"].append(float(d[mask].mean()) if mask.any() else 0.0)
        return s

    @torch.inference_mode()
    def process_job(self, job: dict, batch_size: int, cancel_file: str | None) -> dict:
        t0 = time.perf_counter()
        base_mp4 = Path(job["base_mp4"])
        vocal_wav = Path(job["vocal_wav"])
        out_dir = paths.ensure_inside(Path(job["out_dir"]), "katalog wyjściowy Lip-Sync")
        out_dir.mkdir(parents=True, exist_ok=True)
        fps_mode = str(job.get("fps_mode") or "native").lower()  # "native" (24fps) or "25fps"
        extra_margin = int(job.get("extra_margin", 10))
        ref_image = job.get("target_face_ref")
        blend_mode = str(job.get("blend_mode") or "mouth").lower()  # 1.0.14: "mouth" (keeps mic/chin) or legacy "jaw"
        mux_audio_path = Path(job["mux_audio_path"]) if job.get("mux_audio_path") else vocal_wav

        # Save original.mp4 separately (never overwrite base clip)
        orig_copy = out_dir / "original.mp4"
        if not orig_copy.exists():
            try:
                os.link(base_mp4, orig_copy)
            except OSError:
                shutil.copy2(base_mp4, orig_copy)

        # Copy vocal_fragment.wav into out_dir if not already there
        vocal_out = out_dir / "vocal_fragment.wav"
        if vocal_wav.resolve() != vocal_out.resolve():
            shutil.copy2(vocal_wav, vocal_out)

        work_fps_req = 25.0 if fps_mode == "25fps" else None
        frames_bgr, src_fps, orig_w, orig_h = _read_video_frames(base_mp4, target_fps=work_fps_req)
        work_fps = 25.0 if fps_mode == "25fps" else float(src_fps)
        n_frames = len(frames_bgr)

        # Cache key for face detection/tracking
        cache_dir = paths.ensure_inside(paths.CACHE / "lipsync", "cache detekcji twarzy Lip-Sync")
        cache_dir.mkdir(parents=True, exist_ok=True)
        ref_sha = paths.sha256_file(ref_image) if (ref_image and Path(ref_image).exists()) else "none"
        src_sha = job.get("base_sha256") or paths.sha256_file(base_mp4)
        # v3: 1.0.14 — earlier caches were computed with ref_emb=None (cv2.imread failed on Unicode paths)
        track_key = hashlib.sha256(f"{src_sha}|{ref_sha}|{fps_mode}|{n_frames}|v3_ref_unicode".encode()).hexdigest()[:20]
        track_cache = cache_dir / f"track_{track_key}.json"

        if not ref_image and not job.get("allow_no_reference"):
            raise ReferenceFaceError(
                f"{job.get('clip_id')}: brak zaakceptowanej referencji wokalisty — nie można zidentyfikować właściwej twarzy."
            )
        ref_emb = self.tracker.reference_embedding(ref_image)
        if track_cache.exists():
            cached = json.loads(track_cache.read_text(encoding="utf-8"))
            bboxes = [tuple(b) if b is not None else None for b in cached["bboxes"]]
            interpolated_indices = list(cached.get("interpolated_indices") or [])
            id_scores = list(cached.get("id_scores") or [])
            multi_face_frames = int(cached.get("multi_face_frames") or 0)
            ambiguous_frames = int(cached.get("ambiguous_frames") or 0)
            locked_emb = ref_emb
        else:
            tr = self.tracker.detect_and_track(frames_bgr, ref_emb=ref_emb)
            bboxes = tr["bboxes"]
            interpolated_indices = tr.get("interpolated_indices") or []
            id_scores = tr["id_scores"]
            multi_face_frames = tr["multi_face_frames"]
            ambiguous_frames = tr["ambiguous_frames"]
            locked_emb = tr["locked_emb"]
            track_cache.write_text(
                json.dumps({
                    "bboxes": [list(b) if b is not None else None for b in bboxes],
                    "interpolated_indices": interpolated_indices,
                    "id_scores": id_scores,
                    "multi_face_frames": multi_face_frames,
                    "ambiguous_frames": ambiguous_frames,
                }),
                encoding="utf-8",
            )

        detected_indices = [i for i, b in enumerate(bboxes) if b is not None]
        if not detected_indices:
            raise RuntimeError("Nie wykryto twarzy wybranego wokalisty w żadnej klatce klipu bazowego.")

        # Extract Whisper audio features aligned to work_fps
        whisper_feats, librosa_len = self.audio_processor.get_audio_feature(str(vocal_out), weight_dtype=self.dtype)
        whisper_chunks = self.audio_processor.get_whisper_chunk(
            whisper_feats,
            self.device,
            self.dtype,
            self.whisper,
            librosa_len,
            fps=int(round(work_fps)),
            audio_padding_length_left=2,
            audio_padding_length_right=2,
        )
        # Ensure whisper_chunks length matches n_frames exactly (pad/trim edge frame if +/-1 rounding)
        if whisper_chunks.shape[0] < n_frames:
            pad_n = n_frames - whisper_chunks.shape[0]
            whisper_chunks = torch.cat([whisper_chunks, whisper_chunks[-1:].repeat(pad_n, 1, 1)], dim=0)
        elif whisper_chunks.shape[0] > n_frames:
            whisper_chunks = whisper_chunks[:n_frames]

        # Encode face latents only for detected frames
        latents_by_idx: dict[int, torch.Tensor] = {}
        adj_boxes: dict[int, tuple[int, int, int, int]] = {}
        for idx in detected_indices:
            if cancel_file and os.path.exists(cancel_file):
                raise KeyboardInterrupt
            x1, y1, x2, y2 = bboxes[idx]
            y2_adj = min(frames_bgr[idx].shape[0], y2 + extra_margin)
            adj_boxes[idx] = (x1, y1, x2, y2_adj)
            crop = frames_bgr[idx][y1:y2_adj, x1:x2]
            crop256 = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_LANCZOS4)
            latents_by_idx[idx] = self.vae.get_latents_for_unet(crop256)

        # Batched UNet + VAE decode in FP16
        t_inf0 = time.perf_counter()
        recon_by_idx: dict[int, np.ndarray] = {}
        total_det = len(detected_indices)
        for b0 in range(0, total_det, batch_size):
            if cancel_file and os.path.exists(cancel_file):
                raise KeyboardInterrupt
            idxs = detected_indices[b0:b0 + batch_size]
            w_batch = whisper_chunks[idxs].to(device=self.device, dtype=self.dtype)
            l_batch = torch.cat([latents_by_idx[i] for i in idxs], dim=0).to(device=self.device, dtype=self.dtype)
            audio_emb = self.pe(w_batch)
            pred_latents = self.unet.model(l_batch, self.timesteps, encoder_hidden_states=audio_emb).sample
            recon = self.vae.decode_latents(pred_latents)
            for k, i in enumerate(idxs):
                recon_by_idx[i] = recon[k]
            done = min(total_det, b0 + len(idxs))
            el = time.perf_counter() - t_inf0
            emit(
                event="progress",
                clip_id=job.get("clip_id"),
                frame=done,
                frames=total_det,
                fps=round(done / max(el, 1e-3), 2),
                vram_gib=round(torch.cuda.max_memory_allocated() / (1024 ** 3), 3) if torch.cuda.is_available() else 0.0,
            )
        inf_s = time.perf_counter() - t_inf0

        # Blend synthesized lower face back onto original frames (preserving background, camera, body, other musicians)
        out_frames: list[np.ndarray] = []
        blend_fail = 0
        seam_deltas: list[float] = []
        after_id_scores: list[float] = []
        mouth_motion_all: list[float] = []
        mouth_open_energy: list[float] = []
        prev_mouth: np.ndarray | None = None

        for i in range(n_frames):
            if i not in recon_by_idx:
                out_frames.append(frames_bgr[i])
                mouth_motion_all.append(0.0)
                mouth_open_energy.append(0.0)
                continue
            x1, y1, x2, y2 = adj_boxes[i]
            res_face = cv2.resize(recon_by_idx[i].astype(np.uint8), (max(2, x2 - x1), max(2, y2 - y1)))
            if blend_mode == "jaw":
                blended = get_image(copy.deepcopy(frames_bgr[i]), res_face, [x1, y1, x2, y2], mode="jaw", fp=self.fp)
            else:
                blended, ok_b = self.blend_mouth(frames_bgr[i], res_face, (x1, y1, x2, y2),
                                                 self.parse_crop(frames_bgr[i][y1:y2, x1:x2]), self.parse_crop(res_face))
                if not ok_b:
                    blend_fail += 1
            out_frames.append(blended)

            # Lightweight QC metrics: seam delta, mouth motion, and inner mouth darkness/openness proxy
            roi_orig = frames_bgr[i][y1:y2, x1:x2]
            roi_new = blended[y1:y2, x1:x2]
            if roi_orig.shape == roi_new.shape and roi_orig.shape[0] > 10:
                mid_y = roi_orig.shape[0] // 2
                border_diff = np.abs(roi_orig[mid_y - 2:mid_y + 2].astype(np.float32) - roi_new[mid_y - 2:mid_y + 2].astype(np.float32))
                seam_deltas.append(float(border_diff.mean()))
                mouth_roi = cv2.cvtColor(roi_new[mid_y:, :], cv2.COLOR_BGR2GRAY)
                mouth_roi = cv2.resize(mouth_roi, (64, 32))
                # Inner lip darkness fraction correlates with mouth opening during sung vowels
                inner = mouth_roi[6:24, 16:48]
                mouth_open_energy.append(float((inner < 55).mean()))
                if prev_mouth is not None:
                    mouth_motion_all.append(float(np.abs(mouth_roi.astype(np.float32) - prev_mouth.astype(np.float32)).mean()))
                else:
                    mouth_motion_all.append(0.0)
                prev_mouth = mouth_roi
            else:
                mouth_motion_all.append(0.0)
                mouth_open_energy.append(0.0)

            # Sample identity preservation every 8 frames
            if locked_emb is not None and i % 8 == 0:
                rgb_new = cv2.cvtColor(blended[y1:y2, x1:x2], cv2.COLOR_BGR2RGB)
                emb_new = self.tracker._embed_crop(rgb_new)
                if emb_new is not None:
                    after_id_scores.append(_cos_sim(locked_emb, emb_new))

        # If fps_mode == "25fps" and source was different (e.g. 24fps), map back to exact original FPS & duration
        final_frames = out_frames
        final_fps = work_fps
        if fps_mode == "25fps" and abs(src_fps - 25.0) > 0.05:
            dur = len(out_frames) / 25.0
            n_out = max(1, int(round(dur * src_fps)))
            final_frames = [out_frames[min(len(out_frames) - 1, int(round((k / src_fps) * 25.0)))] for k in range(n_out)]
            final_fps = src_fps

        lipsync_mp4 = out_dir / "lipsync.mp4"
        _write_video_ffmpeg(final_frames, lipsync_mp4, fps=final_fps, audio_path=mux_audio_path)

        # Compute vocal RMS per frame for silent-mouth QC check
        wav_data, wav_sr = sf.read(str(vocal_out), dtype="float32")
        if wav_data.ndim > 1:
            wav_data = wav_data.mean(axis=1)
        audio_dur = len(wav_data) / float(wav_sr)
        video_dur = len(final_frames) / float(final_fps)

        frame_rms = []
        hop = max(1, int(round(wav_sr / work_fps)))
        for i in range(n_frames):
            seg = wav_data[i * hop:(i + 1) * hop]
            frame_rms.append(float(np.sqrt(np.mean(seg ** 2))) if len(seg) else 0.0)
        p90 = float(np.percentile(frame_rms, 90)) if frame_rms else 0.0
        active_m, silent_m = [], []
        for rms, mot in zip(frame_rms, mouth_motion_all):
            if p90 > 1e-4 and rms < p90 * 0.08:
                silent_m.append(mot)
            elif p90 > 1e-4 and rms >= p90 * 0.25:
                active_m.append(mot)

        # 1.0.14: real mouth geometry (BiSeNet) on base vs output, used for the animation/sync verdict
        series = self.mouth_series(frames_bgr, out_frames, [adj_boxes.get(i) for i in range(n_frames)])
        anim = evaluate_mouth_animation(
            series=series,
            frame_rms=frame_rms,
            bboxes=bboxes,
            source_frame_range=job.get("source_frame_range"),
            fps=work_fps,
        )
        qc = evaluate_lipsync_qc(
            total_frames=n_frames,
            detected_frames=len(detected_indices),
            bboxes=bboxes,
            multi_face_frames=multi_face_frames,
            identity_scores=id_scores,
            after_identity_scores=after_id_scores,
            seam_deltas=seam_deltas,
            mouth_motion_active=active_m,
            mouth_motion_silent=silent_m,
            video_duration_s=video_dur,
            audio_duration_s=audio_dur,
            identity_ambiguous_frames=ambiguous_frames,
            interpolated_frames=len(interpolated_indices),
            source_frame_range=job.get("source_frame_range"),
            frame_rms=frame_rms,
            mouth_open_energy=mouth_open_energy,
            fps=work_fps,
        )
        qc = merge_animation_verdict(qc, anim)
        qc["blend_mode"] = blend_mode
        qc["blend_failed_frames"] = int(blend_fail)
        try:
            (out_dir / "mouth_series.json").write_text(json.dumps(series), encoding="utf-8")
        except OSError:
            pass

        wall_s = time.perf_counter() - t0
        meta = {
            "format": "vclipmk.lipsync.v1",
            "clip_id": job.get("clip_id"),
            "engine": "musetalk_1.5",
            "precision": "fp16" if self.use_fp16 else "fp32",
            "batch_size": batch_size,
            "fps_mode": fps_mode,
            "source_fps": round(src_fps, 4),
            "work_fps": round(work_fps, 4),
            "output_fps": round(final_fps, 4),
            "width": orig_w,
            "height": orig_h,
            "frames_out": len(final_frames),
            "song_sha256": job.get("song_sha256"),
            "audio_start_s": job.get("audio_start_s"),
            "audio_end_s": job.get("audio_end_s"),
            "offset_ms": float(job.get("offset_ms") or 0.0),
            "source_frame_range": job.get("source_frame_range"),
            "use_isolated_vocals": bool(job.get("use_isolated_vocals", True)),
            "target_face_ref": str(ref_image) if ref_image else None,
            "target_face_ref_sha256": ref_sha if ref_image else None,
            "target_face_ref_version": job.get("target_face_ref_version"),
            "reference_identity_used": ref_emb is not None,
            "blend_mode": blend_mode,
            "original_mp4": str(orig_copy),
            "lipsync_mp4": str(lipsync_mp4),
            "vocal_fragment_wav": str(vocal_out),
            "inference_seconds": round(inf_s, 3),
            "inference_fps": round(total_det / max(inf_s, 1e-3), 2),
            "wall_seconds": round(wall_s, 3),
            "peak_vram_gib": round(torch.cuda.max_memory_allocated() / (1024 ** 3), 3) if torch.cuda.is_available() else 0.0,
            "qc": qc,
        }
        meta_path = out_dir / "lipsync_metadata.json"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta


def main(argv: list[str]) -> int:
    spec = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    cancel_file = spec.get("cancel_file")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_fp16 = bool(spec.get("use_fp16", True))
    batch_size = _auto_batch_size(spec.get("batch_size"))

    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    t_load = time.perf_counter()
    engine = MuseTalkEngine(device=device, use_fp16=use_fp16)
    load_s = round(time.perf_counter() - t_load, 3)
    emit(
        event="loaded",
        engine="musetalk_1.5",
        load_seconds=load_s,
        precision="fp16" if engine.use_fp16 else "fp32",
        batch_size=batch_size,
        vram_gib=round(torch.cuda.max_memory_allocated() / (1024 ** 3), 3) if torch.cuda.is_available() else 0.0,
    )

    results = []
    try:
        for job in spec.get("jobs") or []:
            if cancel_file and os.path.exists(cancel_file):
                raise KeyboardInterrupt
            try:
                meta = engine.process_job(job, batch_size=batch_size, cancel_file=cancel_file)
            except (ReferenceFaceError, RuntimeError) as exc:
                # 1.0.14: a clip without an identifiable vocalist face fails loudly but does not abort the queue
                emit(event="clip_error", clip_id=job.get("clip_id"), error=str(exc), kind=type(exc).__name__)
                continue
            results.append(meta)
            emit(event="clip_done", clip_id=job.get("clip_id"), meta=meta)
    except KeyboardInterrupt:
        emit(event="cancelled")
        return 3
    finally:
        peak = round(torch.cuda.max_memory_allocated() / (1024 ** 3), 3) if torch.cuda.is_available() else 0.0
        del engine
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        emit(event="released", peak_vram_gib=peak)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
