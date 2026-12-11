r"""SyncNet (eval/ z bytedance/LatentSync): confidence i przesunięcie A/V dla bazy, A, B, C na izolowanym wokalu.

  environments\latentsync\Scripts\python.exe reports/lipsync_models_evidence/eval_syncnet.py

Wszystkie filmy są jednakowo skalowane 2x (detektor SyncNet wymaga twarzy >= 100 px) i przycięte do 5 s.
Uwaga: SyncNet trenowano na mowie, a LatentSync uczono z nadzorem SyncNet (możliwe zawyżenie wyniku C).
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402

import json  # noqa: E402

from src import paths  # noqa: E402

REPO = paths.ROOT / "engines" / "LatentSync"
HOME = paths.ROOT / "models" / "latentsync"
sys.path.insert(0, str(Path(__file__).parent))
from videos import OUT, VIDEOS  # noqa: E402

sys.path.insert(0, str(REPO))
os.chdir(HOME)
import torch  # noqa: E402
from eval.syncnet import SyncNetEval  # noqa: E402
from eval.syncnet_detect import SyncNetDetector  # noqa: E402

work = OUT / "syncnet"
work.mkdir(exist_ok=True)
net = SyncNetEval(device="cuda")
net.loadParameters(str(HOME / "checkpoints/auxiliary/syncnet_v2.model"))
det = SyncNetDetector(device="cuda", detect_results_dir="detect_results")
res = {}
for name, rel in VIDEOS.items():
    inp = work / f"{name}.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(OUT / rel), "-i", str(OUT / "inputs/vocals_5s.wav"),
                    "-map", "0:v:0", "-map", "1:a:0", "-vf", "scale=iw*2:ih*2:flags=lanczos", "-r", "25",
                    "-t", "5", "-c:v", "libx264", "-crf", "16", "-c:a", "aac", "-b:a", "192k", str(inp)], check=True)
    try:
        det(video_path=str(inp), min_track=50)
        crops = sorted(os.listdir("detect_results/crop"))
        vals = [net.evaluate(video_path=os.path.join("detect_results/crop", c), temp_dir=str(HOME / "temp_sync"))
                for c in crops]
        res[name] = {"tracks": len(vals), "av_offset_frames": [int(v[0]) for v in vals],
                     "min_dist": [round(float(v[1]), 3) for v in vals],
                     "confidence": [round(float(v[2]), 3) for v in vals]}
    except Exception as e:  # noqa: BLE001
        res[name] = {"error": repr(e)}
(OUT / "syncnet.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
print(json.dumps(res))
