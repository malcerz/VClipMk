"""VClipMk 1.0.14 — diagnostyka Lip-Sync: porównanie zdekodowanych klatek bazowych (v001) i MuseTalk (v002).

Uruchamiaj środowiskiem MuseTalk (MTCNN z facenet_pytorch):

    environments\\musetalk\\Scripts\\python.exe -m scripts.diag_lipsync_1014 <projekt> [CLIP_003 ...] [--out raport.json]

Dla każdego klipu mierzy:
* liczbę klatek, w których obszar ust faktycznie się zmienił (ponad szum kodeka mierzony poza twarzą),
* wielkość twarzy i ust w pikselach (MTCNN, 5 punktów),
* ruch ust (zmienność ROI ust między klatkami) w v001 i v002 oraz jego korelację z RMS wokalu,
* RMS / zawartość vocal_fragment.wav i jego zgodność z oryginalnym utworem (korelacja z mix_fragment.wav).
"""
from __future__ import annotations

import src  # noqa: F401
import json
import sys
from pathlib import Path

import cv2
import numpy as np
import soundfile as sf


def read_frames(p: Path) -> tuple[list[np.ndarray], float]:
    cap = cv2.VideoCapture(str(p))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    out = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        out.append(fr)
    cap.release()
    return out, fps


def mouth_box(lm: np.ndarray, box: np.ndarray, w: int, h: int) -> tuple[int, int, int, int]:
    """Mouth ROI from MTCNN mouth corners (lm[3], lm[4]) and nose (lm[2])."""
    ml, mr, nose = lm[3], lm[4], lm[2]
    mw = max(8.0, float(mr[0] - ml[0]))
    cy = float((ml[1] + mr[1]) * 0.5)
    x1 = int(max(0, ml[0] - 0.35 * mw))
    x2 = int(min(w, mr[0] + 0.35 * mw))
    y1 = int(max(0, (nose[1] + cy) * 0.5))
    y2 = int(min(h, cy + 0.75 * mw))
    return x1, y1, x2, y2


def frame_rms(wav: Path, n: int, fps: float) -> list[float]:
    d, sr = sf.read(str(wav), dtype="float32")
    if d.ndim > 1:
        d = d.mean(axis=1)
    hop = sr / fps
    return [float(np.sqrt(np.mean(d[int(i * hop):int((i + 1) * hop)] ** 2) + 1e-12)) for i in range(n)]


def audio_info(vocal: Path, mix: Path) -> dict:
    v, sr = sf.read(str(vocal), dtype="float32")
    m, sr2 = sf.read(str(mix), dtype="float32")
    if v.ndim > 1:
        v = v.mean(axis=1)
    if m.ndim > 1:
        m = m.mean(axis=1)
    n = min(len(v), len(m))
    corr = float(np.corrcoef(v[:n], m[:n])[0, 1]) if n > 100 and v[:n].std() > 0 and m[:n].std() > 0 else None
    # envelope correlation (50 ms) — robust to the Demucs residual phase
    hop = int(sr * 0.05)
    ev = np.array([np.sqrt(np.mean(v[i:i + hop] ** 2)) for i in range(0, n - hop, hop)])
    em = np.array([np.sqrt(np.mean(m[i:i + hop] ** 2)) for i in range(0, n - hop, hop)])
    env_corr = float(np.corrcoef(ev, em)[0, 1]) if len(ev) > 4 and ev.std() > 0 and em.std() > 0 else None
    rms_v = float(np.sqrt(np.mean(v ** 2)))
    rms_m = float(np.sqrt(np.mean(m ** 2)))
    active = float((ev > max(1e-4, 0.25 * np.percentile(ev, 90))).mean()) if len(ev) else 0.0
    return {
        "sr": sr, "sr_mix": sr2, "duration_s": round(len(v) / sr, 4), "mix_duration_s": round(len(m) / sr2, 4),
        "vocal_rms_dbfs": round(20 * np.log10(rms_v + 1e-9), 2), "vocal_peak": round(float(np.abs(v).max()), 4),
        "mix_rms_dbfs": round(20 * np.log10(rms_m + 1e-9), 2),
        "waveform_corr_vocal_vs_mix": round(corr, 4) if corr is not None else None,
        "envelope_corr_vocal_vs_mix": round(env_corr, 4) if env_corr is not None else None,
        "active_vocal_share": round(active, 3),
    }


def analyse_pair(base: Path, ls: Path, vocal: Path | None, mtcnn) -> dict:
    from PIL import Image

    fa, fps = read_frames(base)
    fb, fps_b = read_frames(ls)
    n = min(len(fa), len(fb))
    h, w = fa[0].shape[:2]
    face_px, mouth_px, mouth_diff, bg_diff, face_diff = [], [], [], [], []
    mot_a, mot_b = [], []
    open_a, open_b = [], []
    prev_a = prev_b = None
    modified = 0
    detected = 0
    for i in range(n):
        rgb = cv2.cvtColor(fa[i], cv2.COLOR_BGR2RGB)
        boxes, probs, lms = mtcnn.detect(Image.fromarray(rgb), landmarks=True)
        if boxes is None or len(boxes) == 0:
            mouth_diff.append(None)
            mot_a.append(None)
            mot_b.append(None)
            open_a.append(None)
            open_b.append(None)
            prev_a = prev_b = None
            continue
        k = int(np.argmax([(b[2] - b[0]) * (b[3] - b[1]) for b in boxes]))
        b, lm = boxes[k], lms[k]
        detected += 1
        fx1, fy1, fx2, fy2 = [int(round(v)) for v in b]
        face_px.append(max(fx2 - fx1, fy2 - fy1))
        mx1, my1, mx2, my2 = mouth_box(lm, b, w, h)
        mouth_px.append(mx2 - mx1)
        ga = cv2.cvtColor(fa[i], cv2.COLOR_BGR2GRAY).astype(np.float32)
        gb = cv2.cvtColor(fb[i], cv2.COLOR_BGR2GRAY).astype(np.float32)
        d = np.abs(ga - gb)
        md = float(d[my1:my2, mx1:mx2].mean())
        mask = np.ones_like(d, dtype=bool)
        mask[max(0, fy1 - 20):min(h, fy2 + 40), max(0, fx1 - 20):min(w, fx2 + 20)] = False
        bd = float(d[mask].mean())
        fd = float(d[max(0, fy1):fy2, max(0, fx1):fx2].mean())
        mouth_diff.append(md)
        bg_diff.append(bd)
        face_diff.append(fd)
        if md > max(2.5, 3.0 * bd):
            modified += 1
        ra = cv2.resize(ga[my1:my2, mx1:mx2], (48, 32))
        rb = cv2.resize(gb[my1:my2, mx1:mx2], (48, 32))
        # mouth "openness" proxy: darkest-band fraction in the mouth ROI relative to the ROI median
        open_a.append(float((ra < 0.55 * np.median(ra)).mean()))
        open_b.append(float((rb < 0.55 * np.median(rb)).mean()))
        mot_a.append(float(np.abs(ra - prev_a).mean()) if prev_a is not None else None)
        mot_b.append(float(np.abs(rb - prev_b).mean()) if prev_b is not None else None)
        prev_a, prev_b = ra, rb

    res = {
        "frames": n, "fps": fps, "size": [w, h], "face_detected_frames": detected,
        "face_px_median": float(np.median(face_px)) if face_px else None,
        "mouth_width_px_median": float(np.median(mouth_px)) if mouth_px else None,
        "mouth_absdiff_mean": round(float(np.mean([x for x in mouth_diff if x is not None])), 3) if detected else None,
        "face_absdiff_mean": round(float(np.mean(face_diff)), 3) if face_diff else None,
        "background_absdiff_mean": round(float(np.mean(bg_diff)), 3) if bg_diff else None,
        "frames_mouth_modified": modified,
        "mouth_motion_base_mean": round(float(np.mean([x for x in mot_a if x is not None] or [0])), 3),
        "mouth_motion_lipsync_mean": round(float(np.mean([x for x in mot_b if x is not None] or [0])), 3),
        "mouth_open_std_base": round(float(np.std([x for x in open_a if x is not None] or [0])), 4),
        "mouth_open_std_lipsync": round(float(np.std([x for x in open_b if x is not None] or [0])), 4),
    }
    if vocal and vocal.exists():
        rms = frame_rms(vocal, n, fps)
        thr = 0.25 * np.percentile(rms, 90)
        act = [i for i in range(n) if rms[i] >= thr]
        sil = [i for i in range(n) if rms[i] < 0.08 * np.percentile(rms, 90)]

        def _m(arr, idx):
            v = [arr[i] for i in idx if arr[i] is not None]
            return round(float(np.mean(v)), 3) if v else None

        res["mouth_motion_lipsync_active"] = _m(mot_b, act)
        res["mouth_motion_lipsync_silent"] = _m(mot_b, sil)
        res["mouth_motion_base_active"] = _m(mot_a, act)
        pairs = [(rms[i], open_b[i]) for i in range(n) if open_b[i] is not None]
        if len(pairs) > 10:
            a = np.array(pairs)
            if a[:, 0].std() > 0 and a[:, 1].std() > 0:
                res["corr_rms_vs_mouth_open_lipsync"] = round(float(np.corrcoef(a[:, 0], a[:, 1])[0, 1]), 3)
        pairs = [(rms[i], open_a[i]) for i in range(n) if open_a[i] is not None]
        if len(pairs) > 10:
            a = np.array(pairs)
            if a[:, 0].std() > 0 and a[:, 1].std() > 0:
                res["corr_rms_vs_mouth_open_base"] = round(float(np.corrcoef(a[:, 0], a[:, 1])[0, 1]), 3)
        res["active_vocal_frames"] = len(act)
    res["_series"] = {"mouth_diff": mouth_diff, "open_base": open_a, "open_lipsync": open_b}
    return res


def main(argv: list[str]) -> int:
    import torch
    from facenet_pytorch import MTCNN

    out_json = None
    if "--out" in argv:
        i = argv.index("--out")
        out_json = Path(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    pdir = Path(argv[0])
    clips = argv[1:]
    mtcnn = MTCNN(keep_all=True, device="cuda" if torch.cuda.is_available() else "cpu", min_face_size=24)
    report = {}
    for cid in clips:
        ls_dirs = sorted((pdir / "assets" / "lipsync" / cid).glob("v*"))
        ls_dir = ls_dirs[-1] if ls_dirs else None
        base = pdir / "assets" / "videos" / "alternatives" / cid / f"{cid}_v001.mp4"
        if ls_dir is None:
            continue
        ls = ls_dir / "lipsync.mp4"
        vocal = ls_dir / "vocal_fragment.wav"
        r = analyse_pair(base, ls, vocal, mtcnn)
        r["audio"] = audio_info(vocal, ls_dir / "mix_fragment.wav") if (ls_dir / "mix_fragment.wav").exists() else None
        r["lipsync_dir"] = ls_dir.name
        series = r.pop("_series")
        report[cid] = r
        if out_json:
            (out_json.parent / f"{out_json.stem}_{cid}_series.json").write_text(json.dumps(series), encoding="utf-8")
        print(cid, json.dumps(r, ensure_ascii=False))
    if out_json:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
