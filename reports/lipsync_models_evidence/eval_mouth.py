r"""Geometria ust (BiSeNet), korelacja z obwiednią wokalu i tożsamość dla bazy, A, B, C (pełne 5 s).

  environments\musetalk\Scripts\python.exe reports/lipsync_models_evidence/eval_mouth.py

Używa tych samych funkcji co QC 1.0.14 (MuseTalkEngine.mouth_geometry, evaluate_mouth_animation).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402

import json  # noqa: E402

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
import torch  # noqa: E402

from src.lipsync import worker as WK  # noqa: E402
from src.lipsync.qc import evaluate_mouth_animation  # noqa: E402
from videos import OUT, VIDEOS  # noqa: E402

engine = WK.MuseTalkEngine(device=torch.device("cuda"))
ref_emb = engine.tracker.reference_embedding(OUT / "inputs/ref_master.png")
wav, sr = sf.read(str(OUT / "inputs/vocals_5s.wav"), dtype="float32")
wav = wav.mean(axis=1) if wav.ndim > 1 else wav
res, series_all = {}, {}
for name, rel in VIDEOS.items():
    frames, fps, w, h = WK._read_video_frames(OUT / rel)
    frames = frames[: int(round(5.0 * fps))]
    tr = engine.tracker.detect_and_track(frames, ref_emb=ref_emb)
    boxes = [None if b is None else (b[0], b[1], b[2], min(h, b[3] + 10)) for b in tr["bboxes"]]
    rms = [float(np.sqrt(np.mean(wav[int(i * sr / fps):int((i + 1) * sr / fps)] ** 2) + 1e-12))
           for i in range(len(frames))]
    s = engine.mouth_series(frames, frames, boxes)
    a = evaluate_mouth_animation(series=s, frame_rms=rms, bboxes=tr["bboxes"], fps=fps)
    ids = []
    for i in range(0, len(frames), 4):
        if boxes[i]:
            x1, y1, x2, y2 = tr["bboxes"][i]
            e = engine.tracker._embed_crop(cv2.cvtColor(frames[i][y1:y2, x1:x2], cv2.COLOR_BGR2RGB))
            if e is not None:
                ids.append(WK._cos_sim(ref_emb, e))
    face = [max(b[2] - b[0], b[3] - b[1]) for b in tr["bboxes"] if b]
    res[name] = {"frames": len(frames), "fps": fps, "face_px_median": float(np.median(face)),
                 "identity_ref_mean": round(float(np.mean(ids)), 3), "identity_ref_min": round(float(np.min(ids)), 3),
                 **{k: a[k] for k in ("used_detection_rate", "active_vocal_frames", "silent_frames",
                                      "mouth_open_active_share", "mouth_open_area_active_mean",
                                      "mouth_open_area_silent_mean", "mouth_motion_active",
                                      "envelope_corr_0ms", "envelope_corr_peak", "envelope_best_lag_ms")}}
    series_all[name] = {"fps": fps, "rms": rms, "open": s["out_open"], "boxes": [list(b) if b else None for b in tr["bboxes"]]}
(OUT / "mouth_metrics.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
(OUT / "mouth_series.json").write_text(json.dumps(series_all), encoding="utf-8")
print(json.dumps(res, indent=1))
