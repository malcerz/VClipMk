"""Run the P3 director on one song with the local LLM (benchmark / tests).

python scripts/run_director.py AUDIO --analysis A.json [--alignment L.json] [--lyrics-file T.txt]
       [--profile standard] [--video-type auto] [--aesthetic auto] [--directions "..."] [--subdir director]
       [--until consistency] [--fresh] [--export] [--out summary.json] [--keep-model]
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src  # noqa: E402,F401
from src import paths  # noqa: E402
from src.director import budget as B  # noqa: E402
from src.director.engine import Director  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--analysis", required=True)
    ap.add_argument("--alignment")
    ap.add_argument("--lyrics-file")
    ap.add_argument("--no-lyrics", action="store_true")
    ap.add_argument("--profile", default="standard")
    ap.add_argument("--video-type", default="auto")
    ap.add_argument("--aesthetic", default="auto")
    ap.add_argument("--directions", default="")
    ap.add_argument("--subdir", default="director")
    ap.add_argument("--until")
    ap.add_argument("--fresh", action="store_true", help="usuń stan i cache LLM tego folderu roboczego przed startem")
    ap.add_argument("--export", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--keep-model", action="store_true")
    a = ap.parse_args()
    text = None
    if a.lyrics_file:
        text = Path(a.lyrics_file).read_text(encoding="utf-8")
    if a.no_lyrics:
        text = ""
    d = Director(a.audio, analysis_path=a.analysis, alignment_path=a.alignment or "", lyrics_text=text, subdir=a.subdir,
                 on_progress=lambda st, fr, msg: print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True))
    if a.no_lyrics:
        d.alignment_path = Path("__none__")
    if a.fresh:
        for p in d.work.glob("*.json"):
            p.unlink()
        if (d.work / "llm_cache").exists():
            shutil.rmtree(d.work / "llm_cache")
        d.state = d._load_state()
    d.update_settings({"video_type": a.video_type, "aesthetic": a.aesthetic, "directions": a.directions, "concept_mode": "auto",
                       "budget": B.make(a.profile)})
    d.on_call = lambda c: print(f"    · {c['stage']} {c.get('label') or ''}: " + ("cache" if c.get("cache_hit") else
                                f"{c.get('output_tokens')} tok, {c.get('tokens_per_second')} tok/s, {c.get('seconds')} s"), flush=True)
    t0 = time.perf_counter()
    err = None
    try:
        st = d.run(until=a.until)
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
        st = d.status()
    wall = time.perf_counter() - t0
    out = {"audio": Path(a.audio).name, "profile": a.profile, "wall_seconds": round(wall, 1), "error": err,
           "stages": {k: {kk: v.get(kk) for kk in ("status", "seconds", "llm")} for k, v in st.items()},
           "llm": d.llm.summary() if d._llm else None, "model": getattr(d.llm.backend, "info", None) if d._llm else None}
    m = d.out("montage")
    if m:
        out["montage"] = {"scenes": len(m["scenes"]), "shots": len(m["shots"]), "clips": len(m["clips"]), "statistics": m["statistics"],
                          "conflicts": m["conflicts"], "timeline_errors": m["timeline_errors"], "estimate": m["estimate"],
                          "reuse_ratio": m["allocation"]["reuse_ratio"]}
    if d.out("consistency"):
        v = d.out("consistency")["validation"]
        out["validation"] = {"errors": v["errors"], "warnings": v["warnings"], "llm_issues": len(d.out("consistency")["llm_issues"]),
                             "regenerated_after_review": d.out("consistency")["regenerated_after_review"]}
    for k in ("interpretation", "concepts", "bible", "story"):
        r = d.out(k)
        if r:
            out.setdefault("stage_validation", {})[k] = r.get("validation")
    if a.export and not err:
        folder, rec = d.export(note=f"run_director {a.profile}")
        out["export"] = {"folder": str(folder), **rec}
    if not a.keep_model and d._llm:
        out["stop"] = d.stop_llm()
    if a.out:
        p = paths.ensure_inside(a.out, "wynik")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("wall_seconds", "error")}, ensure_ascii=False))
    if out.get("montage"):
        print(json.dumps({k: out["montage"][k] for k in ("scenes", "shots", "clips", "reuse_ratio")}))
    return 1 if err else 0


if __name__ == "__main__":
    raise SystemExit(main())
