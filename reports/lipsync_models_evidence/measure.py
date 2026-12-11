"""Czas ścienny i szczyt VRAM (NVML, cały GPU) dla wariantów A i C — ta sama metoda co dla B.

  .venv310\\Scripts\\python.exe reports/lipsync_models_evidence/measure.py a|c
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402

import json  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402

from src import paths  # noqa: E402
from src.videogen.runner import VideoTelemetry  # noqa: E402

OUT = paths.ROOT / "projects" / "lipsync_compare_CLIP_003"
IN, RAW = OUT / "inputs", OUT / "raw"


def main(which):
    RAW.mkdir(parents=True, exist_ok=True)
    if which == "a":  # ponowny pomiar MuseTalk (wynik do porównania pozostaje istniejący CLIP_003_v003)
        project = next(paths.ROOT.glob("projects/*20261211_1008_T1014"))
        old = project / "assets/lipsync/CLIP_003/v1014_mouth"
        spec = RAW / "A_measure_spec.json"
        spec.write_text(json.dumps({"jobs": [{
            "clip_id": "CLIP_003", "base_mp4": str(IN / "base_ltx.mp4"), "vocal_wav": str(old / "vocal_fragment.wav"),
            "out_dir": str(RAW / "A_measure"), "target_face_ref": str(IN / "ref_master.png"),
            "source_frame_range": [0, 92], "blend_mode": "mouth",
            "base_sha256": f"measure-{time.time()}"}]}), encoding="utf-8")  # bez cache śledzenia twarzy
        cmd = [str(paths.ENVIRONMENTS / "musetalk/Scripts/python.exe"), "-m", "src.lipsync.worker", str(spec)]
    else:
        cmd = [str(paths.ENVIRONMENTS / "latentsync/Scripts/python.exe"),
               str(Path(__file__).with_name("run_latentsync.py")),
               str(IN / "base_ltx.mp4"), str(IN / "vocals_5s.wav"), str(RAW / "C_latentsync15.mp4")]
    tel = VideoTelemetry().start()
    time.sleep(1.0)
    log = RAW / f"{which.upper()}_run.log"
    t0 = time.time()
    with open(log, "w", encoding="utf-8", errors="replace") as lf:
        rc = subprocess.call(cmd, cwd=str(paths.ROOT), env=paths.child_env(), stdout=lf, stderr=subprocess.STDOUT)
    t1 = time.time()
    tel.stop()
    w = tel.window(t0, t1)
    res = {"exit_code": rc, "total_s": round(t1 - t0, 2),
           "vram_peak_gib": round(w["vram_peak_bytes"] / 1024 ** 3, 3),
           "vram_before_gib": round(tel.samples[0]["vram_used"] / 1024 ** 3, 3)}
    (RAW / f"{which.upper()}_stats.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps(res))
    print(log.read_text(encoding="utf-8", errors="replace")[-3000:])
    return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
