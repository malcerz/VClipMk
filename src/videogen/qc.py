"""Automatic video quality control & 0/25/50/75/100% contact strips (P5 §8, §9).

Extends P4's CPU-only QC models (DINOv2-small, SigLIP base, YuNet + SFace,
OpenCV) without downloading any additional large models. Uses OpenCV Farneback
optical flow as an auxiliary motion measurement and distinguishes intentionally
static shots from failed/frozen generations.

IMPORTANT (§9): A high QC score NEVER proves artistic quality and NEVER sets
manual acceptance (``approved``).
"""
import math
import re
from pathlib import Path

import numpy as np

from src import paths
from src.imagegen.qc import QC as ImageQC, SFACE_SAME, _rgb2lab, _de
from src.videogen import procedural as PROC

STATIC_INTENT_RE = re.compile(
    r"\b(static|still|subtle|slight|gentle|minimal|calm|slowly breathes|micro-movement|barely moving|locked-off)\b",
    re.I,
)
DYNAMIC_INTENT_RE = re.compile(
    r"\b(walk|walks|walking|run|running|dolly|pan|tracking|orbit|turn|turns|turning|wind|rain|fog|driving|dynamic|fast|zoom|push-in|pull-out|gesture|raises|flips)\b",
    re.I,
)


def extract_frames_cv2(video_path, max_scan_frames=180):
    """Read frames from video with OpenCV (returns BGR frames list + total count + fps)."""
    import cv2
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise IOError(f"OpenCV nie może otworzyć wideo: {video_path}")
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    frames = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        frames.append(fr)
    cap.release()
    if not frames:
        raise ValueError(f"Brak klatek w {video_path}")
    return frames, fps


def make_contact_strip(frames_bgr, out_path, labels=("0%", "25%", "50%", "75%", "100%"), tile_w=320):
    """Save a 5-frame comparison strip (0%, 25%, 50%, 75%, 100%) as JPEG."""
    from PIL import Image, ImageDraw
    out = paths.ensure_inside(out_path, "plansza klatek wideo")
    out.parent.mkdir(parents=True, exist_ok=True)
    n = len(frames_bgr)
    fracs = [0.0, 0.25, 0.5, 0.75, 1.0]
    idxs = [min(n - 1, int(round(f * (n - 1)))) for f in fracs]
    tiles = []
    h0, w0 = frames_bgr[0].shape[:2]
    tile_h = max(64, int(round(tile_w * h0 / max(1, w0))))
    for idx, lab in zip(idxs, labels):
        rgb = frames_bgr[idx][:, :, ::-1]
        im = Image.fromarray(rgb).resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        dr = ImageDraw.Draw(im)
        dr.rectangle([4, 4, 92, 24], fill=(0, 0, 0))
        dr.text((8, 7), f"{lab} (f{idx})", fill=(255, 255, 255))
        tiles.append(im)
    canvas = Image.new("RGB", (tile_w * len(tiles), tile_h), (16, 16, 16))
    for i, im in enumerate(tiles):
        canvas.paste(im, (i * tile_w, 0))
    canvas.save(out, format="JPEG", quality=88)
    return out


def save_first_thumbnail(frames_bgr, out_path, width=320):
    from PIL import Image
    out = paths.ensure_inside(out_path, "miniatura wideo")
    out.parent.mkdir(parents=True, exist_ok=True)
    h0, w0 = frames_bgr[0].shape[:2]
    th = max(64, int(round(width * h0 / max(1, w0))))
    im = Image.fromarray(frames_bgr[0][:, :, ::-1]).resize((width, th), Image.Resampling.LANCZOS)
    im.save(out, format="JPEG", quality=85)
    return out


class VideoQC:
    """CPU-only video QC reusing P4 DINOv2-small, SigLIP base, YuNet/SFace, and OpenCV."""

    def __init__(self, use_embeddings=True, use_faces=True):
        self.iqc = ImageQC(use_embeddings=use_embeddings, use_faces=use_faces)
        self.use_embeddings = use_embeddings
        self.use_faces = use_faces

    def _dino_from_bgr(self, bgr):
        import torch
        from PIL import Image
        proc, model = self.iqc.dino()
        im = Image.fromarray(bgr[:, :, ::-1])
        with torch.no_grad():
            out = model(**proc(images=im, return_tensors="pt"))
        v = out.pooler_output[0] if getattr(out, "pooler_output", None) is not None else out.last_hidden_state[0, 0]
        v = v.numpy()
        return v / (np.linalg.norm(v) + 1e-9)

    def _face_from_bgr(self, bgr):
        det, rec = self.iqc.faces()
        h, w = bgr.shape[:2]
        det.setInputSize((w, h))
        _, faces = det.detect(bgr)
        if faces is None or not len(faces):
            return None
        f = max(faces, key=lambda r: r[2] * r[3])
        aligned = rec.alignCrop(bgr, f)
        emb = rec.feature(aligned).flatten()
        return {"box": [float(x) for x in f[:4]], "score": float(f[-1]),
                "emb": emb / (np.linalg.norm(emb) + 1e-9), "count": int(len(faces))}

    def _prompt_from_bgr(self, bgr, prompt):
        import torch
        from PIL import Image
        proc, model = self.iqc.siglip()
        sents = [s.strip() for s in re.split(r"(?<=[.;])\s+", prompt or "") if len(s.strip()) > 12][:10]
        if not sents:
            return None
        im = Image.fromarray(bgr[:, :, ::-1])
        with torch.no_grad():
            inp = proc(text=sents, images=im, padding="max_length", truncation=True, max_length=64, return_tensors="pt")
            logits = model(**inp).logits_per_image[0]
            prob = torch.sigmoid(logits).numpy()
        top = sorted(prob.tolist(), reverse=True)[:3]
        return round(float(np.mean(top)), 4)

    @staticmethod
    def _lab_mean(bgr):
        import cv2
        small = cv2.resize(bgr, (64, 64))[:, :, ::-1].astype(np.float32) / 255.0
        lab = _rgb2lab(small.reshape(-1, 3)).mean(0)
        return {"L": float(lab[0]), "a": float(lab[1]), "b": float(lab[2])}

    def check(self, video_path, ref_start_image=None, prompt="", camera_movement="",
              expected_frames=None, procedural=False, strip_path=None, thumb_path=None):
        """Run full video QC. Returns dict with metrics, warnings_pl, suggested_status."""
        import cv2
        out = {
            "version": 1, "pass": True, "warnings_pl": [], "errors_pl": [],
            "suggested_status": "generated", "manual_review_required": True,
            "checks": {},
        }
        try:
            probe = PROC.probe_video(video_path)
            out["checks"]["ffprobe"] = {
                "width": probe["width"], "height": probe["height"], "num_frames": probe["num_frames"],
                "fps_rational": probe["fps_rational"], "duration_seconds": probe["duration_seconds"],
                "codec": probe["codec"], "pix_fmt": probe["pix_fmt"],
            }
        except Exception as e:
            out["pass"] = False
            out["errors_pl"].append(f"Uszkodzony plik wideo (ffprobe): {e}")
            out["suggested_status"] = "failed"
            return out

        try:
            frames, fps = extract_frames_cv2(video_path)
        except Exception as e:
            out["pass"] = False
            out["errors_pl"].append(f"Nie można odczytać klatek: {e}")
            out["suggested_status"] = "failed"
            return out

        n = len(frames)
        if n < 2:
            out["pass"] = False
            out["errors_pl"].append(f"Niepełna generacja: tylko {n} klatek")
            out["suggested_status"] = "failed"
            return out

        if expected_frames and n < int(expected_frames * 0.85):
            out["warnings_pl"].append(f"Liczba klatek ({n}) wyraźnie niższa niż oczekiwana ({expected_frames})")

        if strip_path:
            make_contact_strip(frames, strip_path)
        if thumb_path:
            save_first_thumbnail(frames, thumb_path)

        # ---- 1. Temporal OpenCV scan (duplicates, freeze, flicker, brightness/color, scene cuts)
        grays = [cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (320, 180)) for f in frames]
        lums = [float(g.mean()) for g in grays]
        stds = [float(g.std()) for g in grays]
        labs = [self._lab_mean(frames[i]) for i in range(0, n, max(1, n // 16))]

        diffs = [float(np.mean(np.abs(grays[i].astype(np.float32) - grays[i - 1].astype(np.float32)))) for i in range(1, n)]
        dup_count = sum(1 for d in diffs if d < 0.25)
        dup_ratio = round(dup_count / max(1, len(diffs)), 4)

        # Longest frozen run (consecutive diffs < 0.5)
        max_freeze, cur_freeze = 0, 0
        for d in diffs:
            if d < 0.5:
                cur_freeze += 1
                max_freeze = max(max_freeze, cur_freeze)
            else:
                cur_freeze = 0

        # Flicker: high-frequency second derivative of mean luminance
        if len(lums) >= 3:
            l2 = [abs(lums[i] - 2 * lums[i - 1] + lums[i - 2]) for i in range(2, len(lums))]
            flicker = round(float(np.mean(l2)), 3)
            flicker_p95 = round(float(np.percentile(l2, 95)), 3)
        else:
            flicker = flicker_p95 = 0.0

        # Sudden scene cut spike
        med_diff = float(np.median(diffs)) if diffs else 0.0
        max_diff = float(max(diffs)) if diffs else 0.0
        cut_spikes = [i + 1 for i, d in enumerate(diffs) if d > max(22.0, med_diff * 5.0)]

        # Brightness & color drift
        lum_range = round(max(lums) - min(lums), 2)
        color_drift = round(max(_de(labs[0], x) for x in labs), 2) if labs else 0.0

        out["checks"]["temporal"] = {
            "frames_decoded": n,
            "duplicate_frames": dup_count,
            "duplicate_ratio": dup_ratio,
            "max_frozen_run": max_freeze,
            "flicker_mean": flicker,
            "flicker_p95": flicker_p95,
            "mean_frame_diff": round(float(np.mean(diffs)), 3),
            "max_frame_diff": round(max_diff, 3),
            "sudden_cut_frames": cut_spikes[:10],
            "luminance_mean": round(float(np.mean(lums)), 2),
            "luminance_std_min": round(min(stds), 2),
            "luminance_range": lum_range,
            "color_drift_delta_e": color_drift,
        }

        if not procedural and min(stds) < 2.0 and max(stds) < 3.0:
            out["pass"] = False
            out["errors_pl"].append("Wideo jest jednolite / puste (czarny lub stały ekran)")
            out["suggested_status"] = "failed"
            return out

        # ---- 2. Optical flow motion measurement (sampled pairs across clip)
        step = max(1, n // 20)
        flow_means, flow_p95s, active_ratios = [], [], []
        for i in range(0, n - step, step):
            flow = cv2.calcOpticalFlowFarneback(
                grays[i], grays[i + step], None, 0.5, 3, 15, 3, 5, 1.2, 0
            )
            mag = np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2) / float(step)
            flow_means.append(float(mag.mean()))
            flow_p95s.append(float(np.percentile(mag, 95)))
            active_ratios.append(float((mag > 0.35).mean()))
        f_mean = round(float(np.mean(flow_means)), 4) if flow_means else 0.0
        f_p95 = round(float(np.mean(flow_p95s)), 4) if flow_p95s else 0.0
        f_active = round(float(np.mean(active_ratios)), 4) if active_ratios else 0.0

        # Distinguish intentionally static vs failed animation
        cam_low = (camera_movement or "").lower()
        wants_motion = bool(DYNAMIC_INTENT_RE.search(prompt or "")) or (cam_low not in ("", "static", "none"))
        intentionally_static = (not wants_motion) or bool(STATIC_INTENT_RE.search(prompt or "") and not DYNAMIC_INTENT_RE.search(prompt or ""))

        out["checks"]["motion"] = {
            "optical_flow_mean_px_per_frame": f_mean,
            "optical_flow_p95_px_per_frame": f_p95,
            "active_area_ratio": f_active,
            "intentionally_static_hint": intentionally_static,
            "wants_motion_hint": wants_motion,
        }

        if not procedural:
            if dup_ratio > 0.35 and not intentionally_static:
                out["warnings_pl"].append(f"Dużo powielonych klatek ({dup_count}/{len(diffs)}, {dup_ratio*100:.0f}%)")
            if max_freeze >= max(12, int(fps * 0.7)) and not intentionally_static:
                out["warnings_pl"].append(f"Zamrożenie obrazu przez {max_freeze} kolejnych klatek")
            if f_mean < 0.04 and wants_motion and not intentionally_static:
                out["warnings_pl"].append("Brak zauważalnego ruchu mimo dynamicznego promptu (optical flow < 0,04 px/kl.)")
            if flicker > 4.5 or flicker_p95 > 12.0:
                out["warnings_pl"].append(f"Wykryto migotanie jasności (śr. {flicker:.1f}, p95 {flicker_p95:.1f})")
            if cut_spikes:
                out["warnings_pl"].append(f"Nagła zmiana kadru w klatkach: {cut_spikes[:5]}")
            if color_drift > 22.0:
                out["warnings_pl"].append(f"Wyraźny dryf kolorystyczny w czasie klipu (ΔE {color_drift:.1f})")

        # ---- 3. Semantic & identity consistency (0%, 25%, 50%, 75%, 100%)
        sample_idxs = sorted(set(min(n - 1, int(round(f * (n - 1)))) for f in (0.0, 0.25, 0.5, 0.75, 1.0)))
        if self.use_embeddings and not procedural:
            try:
                vecs = [self._dino_from_bgr(frames[i]) for i in sample_idxs]
                f0_sims = [round(float(vecs[0] @ v), 4) for v in vecs[1:]]
                adj_sims = [round(float(vecs[i] @ vecs[i + 1]), 4) for i in range(len(vecs) - 1)]
                drift_dict = {
                    "sample_frames": sample_idxs,
                    "dino_vs_first": f0_sims,
                    "dino_vs_first_min": min(f0_sims) if f0_sims else 1.0,
                    "dino_adjacent_min": min(adj_sims) if adj_sims else 1.0,
                }
                if ref_start_image and Path(ref_start_image).exists():
                    ref_v = self.iqc.dino_vec(ref_start_image)
                    ref_sim = round(float(ref_v @ vecs[0]), 4)
                    drift_dict["first_frame_vs_ref_dino"] = ref_sim
                    if ref_sim < 0.72:
                        out["warnings_pl"].append(f"Pierwsza klatka odbiega od referencji P4 (DINO {ref_sim:.2f})")
                if drift_dict["dino_vs_first_min"] < 0.55:
                    out["warnings_pl"].append(f"Duży dryf wizualny w trakcie klipu (DINO min {drift_dict['dino_vs_first_min']:.2f})")
                if drift_dict["dino_adjacent_min"] < 0.62:
                    out["warnings_pl"].append(f"Możliwa niechciana zmiana sceny (DINO sąsiednie {drift_dict['dino_adjacent_min']:.2f})")
                out["checks"]["appearance_drift"] = drift_dict
            except Exception as e:
                out["checks"]["appearance_drift"] = {"error": repr(e)[:200]}

            if prompt:
                try:
                    mid = frames[sample_idxs[len(sample_idxs) // 2]]
                    out["checks"]["prompt_siglip"] = self._prompt_from_bgr(mid, prompt)
                except Exception as e:
                    out["checks"]["prompt_siglip"] = {"error": repr(e)[:200]}

        if self.use_faces and not procedural:
            try:
                f0 = self._face_from_bgr(frames[0])
                ref_f = self.iqc.face(ref_start_image) if (ref_start_image and Path(ref_start_image).exists()) else f0
                if ref_f is not None:
                    sims = []
                    detected = 0
                    for idx in sample_idxs:
                        fi = self._face_from_bgr(frames[idx])
                        if fi is not None:
                            detected += 1
                            sims.append(round(float(fi["emb"] @ ref_f["emb"]), 4))
                    f_info = {
                        "faces_detected_in_samples": detected, "samples_checked": len(sample_idxs),
                        "sface_cosines": sims,
                        "sface_min": min(sims) if sims else None,
                        "sface_mean": round(float(np.mean(sims)), 4) if sims else None,
                        "same_identity_threshold": SFACE_SAME,
                    }
                    out["checks"]["face_consistency"] = f_info
                    if sims and min(sims) < 0.20:
                        out["warnings_pl"].append(f"Dryf tożsamości twarzy w klipie (SFace min {min(sims):.2f})")
            except Exception as e:
                out["checks"]["face_consistency"] = {"error": repr(e)[:200]}

        # Reference pixel MAE on frame 0 (if provided)
        if ref_start_image and Path(ref_start_image).exists():
            try:
                ref_bgr = cv2.imdecode(np.fromfile(str(ref_start_image), dtype=np.uint8), cv2.IMREAD_COLOR)  # non-ASCII paths
                if ref_bgr is not None:
                    h0, w0 = frames[0].shape[:2]
                    ref_rs = cv2.resize(ref_bgr, (w0, h0), interpolation=cv2.INTER_AREA)
                    mae = float(np.mean(np.abs(frames[0].astype(np.float32) - ref_rs.astype(np.float32))))
                    de0 = _de(self._lab_mean(frames[0]), self._lab_mean(ref_rs))
                    out["checks"]["first_frame_ref_pixel"] = {"mae_0_255": round(mae, 2), "delta_e": round(de0, 2)}
            except Exception:
                pass

        # Auxiliary scalar score (0-1) — NEVER auto-approves!
        out["score"] = _aux_score(out)
        if out["errors_pl"]:
            out["suggested_status"] = "failed"
            out["pass"] = False
        elif out["warnings_pl"]:
            out["suggested_status"] = "qc_warning"
        else:
            out["suggested_status"] = "generated"
        return out


def _aux_score(q):
    if not q["pass"]:
        return 0.0
    s = 1.0
    s -= 0.12 * len(q.get("warnings_pl") or [])
    ad = (q.get("checks") or {}).get("appearance_drift") or {}
    if isinstance(ad.get("first_frame_vs_ref_dino"), (int, float)):
        s = 0.6 * s + 0.4 * max(0.0, min(1.0, ad["first_frame_vs_ref_dino"]))
    return round(max(0.0, min(1.0, s)), 4)
