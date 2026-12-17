"""1.0.20 evidence: GothicMetal A2V start images (ClipBank) + 9:16 centre crop + YuNet face/mouth box."""
import src  # noqa: F401
import json, sys
from pathlib import Path
import cv2
import numpy as np
from PIL import Image, ImageDraw

bank = Path("J:/VClipMk/ClipBank/bands/gothicmetal")
rows = json.loads((bank / "a2v_start.json").read_text(encoding="utf-8"))
det = cv2.FaceDetectorYN.create(str(Path("J:/VClipMk/models/qc/face_detection_yunet_2023mar.onnx")), "", (320, 320), 0.8, 0.3, 50)
tiles = []
for r in rows:
    im = Image.open(bank / "a2v_start" / r["file"]).convert("RGB")
    W, H = im.size
    a = np.array(im)[:, :, ::-1]
    s = 640 / max(W, H)
    small = cv2.resize(a, (int(W * s), int(H * s)))
    det.setInputSize((small.shape[1], small.shape[0]))
    _, f = det.detect(small)
    d = ImageDraw.Draw(im)
    box = None
    if f is not None and len(f):
        x, y, w, h = [float(v) / s for v in f[0][:4]]
        box = (x, y, w, h)
        d.rectangle([x, y, x + w, y + h], outline="lime", width=6)
    # 9:16 centre crop window
    cw = min(W, H * 9 / 16); ch = min(H, W * 16 / 9)
    x0 = (W - cw) / 2; y0 = (H - ch) / 2
    d.rectangle([x0, y0, x0 + cw, y0 + ch], outline="yellow", width=6)
    tiles.append((r["file"][:-4], im.resize((int(240 * W / H), 240)) if W > H else im.resize((135, 240)), box, (W, H)))
    print(r["file"], r["venue"], r["aspect"], "face", [round(v) for v in box] if box else None,
          "inside_9x16_crop", bool(box and box[0] >= x0 and box[0] + box[2] <= x0 + cw))
sheet = Image.new("RGB", (sum(t[1].width + 6 for t in tiles), 270), "white")
x = 0
dd = ImageDraw.Draw(sheet)
for name, t, _, _ in tiles:
    sheet.paste(t, (x, 25)); dd.text((x, 4), name[-10:], fill="black"); x += t.width + 6
sheet.save(sys.argv[1], quality=85)
