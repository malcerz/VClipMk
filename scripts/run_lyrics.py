"""CLI for P2 lyrics alignment.

python scripts/run_lyrics.py AUDIO LYRICS.txt --mode auto|A|B|compare --source auto|mix|vocals
       [--analysis analysis.json] [--language pl] [--compute float16|int8_float16] [--out DIR] [--cold]
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402
from src.lyrics.export import export_all  # noqa: E402
from src.lyrics.pipeline import LyricsPipeline, load_analysis  # noqa: E402
from src.lyrics.text import parse  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("lyrics")
    ap.add_argument("--mode", default="auto")
    ap.add_argument("--source", default="auto")
    ap.add_argument("--analysis")
    ap.add_argument("--language")
    ap.add_argument("--compute", default="float16")
    ap.add_argument("--demucs", default="htdemucs")
    ap.add_argument("--out", default=str(ROOT / "temp" / "lyrics_out"))
    ap.add_argument("--cold", action="store_true")
    a = ap.parse_args()
    raw = Path(a.lyrics).read_text(encoding="utf-8")
    doc = parse(raw, filename=a.lyrics, language=a.language)
    t0 = time.perf_counter()

    def prog(label, pct, eta=None):
        print(f"[{pct:5.1f}%] {label}" + (f" (ETA {eta:.0f} s)" if eta else ""), flush=True)
    pipe = LyricsPipeline(a.audio, doc, mode=a.mode, source=a.source, compute_type=a.compute, demucs_model=a.demucs,
                          analysis=load_analysis(a.analysis) if a.analysis else None, cold=a.cold, progress=prog)
    res = pipe.run()
    files = export_all(res, a.out)
    print(json.dumps({"summary": res["summary"], "source": res["method"]["source_selected"],
                      "wall_seconds": round(time.perf_counter() - t0, 1), "files": files,
                      "stages": res["benchmark"]["stages"]}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
