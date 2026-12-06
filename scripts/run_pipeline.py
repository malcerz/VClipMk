"""Run the VClipMk analysis pipeline headlessly (same code path as the GUI).

Example:
  .venv310\\Scripts\\python.exe scripts\\run_pipeline.py <audio> --out temp\\run --detailed --qwen
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401

from src.pipeline import Pipeline  # noqa: E402
from src.project.result import export  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("audio", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--precision", default="auto")
    ap.add_argument("--detailed", action="store_true")
    ap.add_argument("--qwen", action="store_true")
    ap.add_argument("--cold", action="store_true", help="ignore all caches (results are still saved)")
    ap.add_argument("--segments", nargs="*", help="re-analyse only these segment ids (e.g. S03)")
    ap.add_argument("--cancel-after", type=float, help="request cancel after N seconds (test)")
    ap.add_argument("--engines", default="Librosa,Beat This!,SongFormer,Music Flamingo")
    a = ap.parse_args()
    engines = set(a.engines.split(","))
    if a.qwen:
        engines.add("Qwen")
    t0 = time.perf_counter()
    cancel = (lambda: time.perf_counter() - t0 > a.cancel_after) if a.cancel_after else None
    pipe = Pipeline(a.audio, engines, a.precision, a.detailed, None, a.segments, None, a.cold,
                    progress=lambda s, p: print(f"[{time.perf_counter() - t0:7.1f}s] {p:3d}% {s}", flush=True),
                    cancelled=cancel, log=lambda s: print("   ", s, flush=True))
    try:
        result = pipe.run()
    except InterruptedError as e:
        print("CANCELLED:", e, getattr(e, "process_report", None) and json.dumps(e.process_report, ensure_ascii=False))
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / "cancel_report.json").write_text(json.dumps({"message": str(e), "elapsed": time.perf_counter() - t0,
                                                              "process_report": getattr(e, "process_report", None),
                                                              "timeline": pipe.timeline}, ensure_ascii=False, indent=2), encoding="utf-8")
        return 3
    export(result, a.out)
    print("DONE", round(time.perf_counter() - t0, 1), "s; warnings:", result["warnings"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
