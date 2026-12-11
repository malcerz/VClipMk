r"""Filmy porównawcze A/B/C z identyczną muzyką, zestawienie obok siebie ze zbliżeniem twarzy i arkusze klatek.

  environments\\musetalk\\Scripts\\python.exe reports/lipsync_models_evidence/compose.py   (po eval_mouth.py)
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402

import json  # noqa: E402
import subprocess  # noqa: E402

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from videos import OUT, VIDEOS  # noqa: E402

DUR, CW, CH, ZH, BAR, SFPS = 5.0, 448, 832, 448, 56, 50
MUSIC = OUT / "inputs/music_5s.wav"
LABELS = {"base_ltx": "REF: baza LTX (bez lip-sync)", "A_musetalk": "A: MuseTalk 1.5",
          "B_ltx_a2v": "B: LTX-2.5 Audio-to-Video", "C_latentsync": "C: LatentSync 1.5"}
FILES = {"A_musetalk": "A_MuseTalk15.mp4", "B_ltx_a2v": "B_LTX25_A2V.mp4", "C_latentsync": "C_LatentSync15.mp4"}
AUDIO = ["-c:a", "aac", "-b:a", "192k", "-t", f"{DUR}", "-movflags", "+faststart"]
VIDEO = ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p"]


def read(p):
    cap = cv2.VideoCapture(str(p))
    fps, frames = cap.get(cv2.CAP_PROP_FPS), []
    while True:
        ok, f = cap.read()
        if not ok:
            return frames, fps
        frames.append(f)


series = json.loads((OUT / "mouth_series.json").read_text(encoding="utf-8"))
clips, crops = {}, {}
for name, rel in VIDEOS.items():
    clips[name] = read(OUT / rel)
    b = np.array([x for x in series[name]["boxes"] if x], dtype=float)
    cx, cy = np.median((b[:, 0] + b[:, 2]) / 2), np.median((b[:, 1] + b[:, 3]) / 2)
    side = int(min(CW, np.median(np.maximum(b[:, 2] - b[:, 0], b[:, 3] - b[:, 1])) * 1.6))
    x = int(min(max(0, cx - side / 2), CW - side))
    y = int(min(max(0, cy - side * 0.45), CH - side))
    crops[name] = (x, y, side)

for name, out in FILES.items():
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(OUT / VIDEOS[name]), "-i", str(MUSIC),
                    "-map", "0:v:0", "-map", "1:a:0", *VIDEO, *AUDIO, str(OUT / out)], check=True)


def at(name, t):
    frames, fps = clips[name]
    return frames[min(len(frames) - 1, int(t * fps + 1e-6))]


def zoom(name, t, size):
    x, y, s = crops[name]
    return cv2.resize(at(name, t)[y:y + s, x:x + s], (size, size), interpolation=cv2.INTER_LANCZOS4)


def label(text, w, h, scale=0.8):
    img = np.zeros((h, w, 3), np.uint8)
    cv2.putText(img, text, (10, int(h * 0.65)), cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), 2, cv2.LINE_AA)
    return img


names = list(VIDEOS)
W, H = CW * len(names), BAR + CH + ZH
proc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
                         "-r", str(SFPS), "-i", "-", "-i", str(MUSIC), "-map", "0:v:0", "-map", "1:a:0",
                         *VIDEO, *AUDIO, str(OUT / "ABC_side_by_side_zoom.mp4")], stdin=subprocess.PIPE)
for i in range(int(DUR * SFPS)):
    t = i / SFPS
    cols = [np.vstack([label(LABELS[n], CW, BAR), at(n, t), zoom(n, t, ZH)]) for n in names]
    proc.stdin.write(np.hstack(cols).tobytes())
proc.stdin.close()
assert proc.wait() == 0

# arkusze: twarz co 0,2 s (12 kolumn x 4 filmy) w dwóch częściach
times = [0.1 + 0.2 * k for k in range(25)]
for part, chunk in enumerate((times[:13], times[13:])):
    rows = [np.hstack([label(n.split("_")[0], 110, 220, 0.7)] + [zoom(n, t, 220) for t in chunk]) for n in names]
    head = np.hstack([label("t [s]", 110, 30, 0.6)] + [label(f"{14.75 + t:.2f}", 220, 30, 0.6) for t in chunk])
    cv2.imencode(".jpg", np.vstack([head, *rows]))[1].tofile(str(OUT / f"sheet_faces_{part + 1}.jpg"))
print("OK", crops)
