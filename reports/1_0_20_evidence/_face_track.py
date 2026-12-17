"""1.0.20 evidence: YuNet face / mouth visibility in every frame of an A2V take (+ private frame strip)."""
import src  # noqa: F401
import json, subprocess, sys
from pathlib import Path
import cv2
import numpy as np
from src import paths

vid, out = Path(sys.argv[1]), Path(sys.argv[2]); strip = Path(sys.argv[3]) if len(sys.argv) > 3 else None
W, H = 448, 832
raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(vid), "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                     capture_output=True, check=True, env=paths.child_env()).stdout
fr = np.frombuffer(raw, np.uint8).reshape(-1, H, W, 3)
det = cv2.FaceDetectorYN.create(str(paths.ROOT / "models/qc/face_detection_yunet_2023mar.onnx"), "", (W, H), 0.6, 0.3, 50)
rows = []
for i, f in enumerate(fr):
    _, faces = det.detect(np.ascontiguousarray(f))
    if faces is None or not len(faces):
        rows.append(None); continue
    b = max(faces, key=lambda r: r[2] * r[3])
    mouth_in = all(0 <= b[k] < W and 0 <= b[k + 1] < H for k in (10, 12))
    rows.append({"w": float(b[2]), "cx": float(b[0] + b[2] / 2), "mouth_in": bool(mouth_in), "score": float(b[14])})
det_ok = [r for r in rows if r]
rep = {"video": vid.name, "frames": len(rows), "face_detected": len(det_ok), "mouth_in_frame": sum(r["mouth_in"] for r in det_ok),
       "face_width_px": [round(det_ok[0]["w"]), round(det_ok[-1]["w"])] if det_ok else None,
       "face_width_change": round(det_ok[-1]["w"] / det_ok[0]["w"], 3) if det_ok else None,
       "luma_first_last": [round(float(fr[0].mean()), 1), round(float(fr[-1].mean()), 1)]}
out.write_text(json.dumps(rep, indent=1), encoding="utf-8")
print(json.dumps(rep))
if strip:
    cv2.imencode(".jpg", np.hstack([cv2.resize(fr[i], (W // 2, H // 2)) for i in (0, 30, 60, 90, 120)]))[1].tofile(str(strip))
