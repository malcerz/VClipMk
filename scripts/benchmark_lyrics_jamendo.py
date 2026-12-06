"""P2 benchmark on JamendoLyrics (MIT annotations, CC-licensed songs).

Ground truth: manually annotated word starts/ends and line ends
(annotations/words/*.csv). Runs every model stage as a *batch* job in one
worker process of the lyrics environment (each model loaded once), then
evaluates method A / B variants, mix vs separated vocals.

python scripts/benchmark_lyrics_jamendo.py [--dataset datasets/jamendolyrics] [--out temp/p2/jamendo]
       [--limit N] [--stages sep,tr,a,b,int8,ft] [--eval-only]
"""
import argparse
import csv
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402
from src.lyrics import methods  # noqa: E402
from src.lyrics.pipeline import ALIGN_MODELS, LYRICS_PY, WORKER, _job_doc, validate  # noqa: E402
from src.lyrics.text import parse  # noqa: E402
from src.workers.process_runner import run_job  # noqa: E402

LANG = {"English": "en", "German": "de", "Spanish": "es", "French": "fr"}


def load_songs(ds):
    songs = []
    with (ds / "JamendoLyrics.csv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            stem = row["Filepath"][:-4]
            lang = LANG[row["Language"]]
            raw = (ds / "lyrics" / f"{stem}.txt").read_text(encoding="utf-8")
            doc = parse(raw, fmt="txt", language=lang)
            words = list(csv.reader((ds / "annotations" / "words" / f"{stem}.csv").open(encoding="utf-8")))[1:]
            gt_lines, cur = [], []
            for r in words:
                cur.append((float(r[0]), float(r[1])))
                if r[2] not in ("nan", ""):
                    gt_lines.append({"start": cur[0][0], "end": float(r[2]), "words": cur})
                    cur = []
            n_words = sum(len(ln["words"]) for ln in doc["lines"])
            ok = len(gt_lines) == len(doc["lines"]) and n_words == len(words) and all(
                len(g["words"]) == len(ln["words"]) for g, ln in zip(gt_lines, doc["lines"]))
            songs.append({"stem": stem, "lang": lang, "language_name": row["Language"], "genre": row["Genre"],
                          "polyphonic": row["Polyphonic"] == "true", "audio": str(ds / "mp3" / row["Filepath"]),
                          "doc": doc, "gt": gt_lines, "consistent": ok})
    return songs


def batch(jobs, label, out):
    jobs = [j for j in jobs if not Path(j["out_path"]).exists()]
    if not jobs:
        return None
    t = time.perf_counter()
    last = {"t": 0}

    def ev(e):
        if e.get("event") == "progress" and time.perf_counter() - last["t"] > 30:
            last["t"] = time.perf_counter()
            print(f"  {label}: {e.get('label')}", flush=True)
    res, rep = run_job({"type": "batch", "jobs": jobs}, on_event=ev, label=label, python=str(LYRICS_PY), module=WORKER,
                       grace_seconds=30)
    fails = [i for i in res["items"] if not i["ok"]]
    info = {"label": label, "jobs": len(jobs), "failed": len(fails), "wall_seconds": time.perf_counter() - t,
            "peak_global_vram_bytes": rep["parent_sampler"].get("peak_global_vram_bytes"),
            "global_vram_before_bytes": rep.get("global_vram_before_bytes"),
            "peak_process_tree_rss_bytes": rep["parent_sampler"].get("peak_process_tree_rss_bytes"),
            "vram_released": (rep.get("vram_release") or {}).get("released"), "exit_code": rep["exit_code"],
            "failures": [{"out": Path(i["out_path"]).name, "error": i["error"][:300]} for i in fails]}
    log = out / "batches.jsonl"
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps(info) + "\n")
    print(f"{label}: {len(jobs)} jobs, {len(fails)} failed, {info['wall_seconds']:.0f} s", flush=True)
    return info


def load(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------- metrics
def pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def evaluate(song, final):
    doc, gt = song["doc"], song["gt"]
    rows = []
    for ln, g in zip(doc["lines"], gt):
        r = final["lines"][ln["id"]]
        e = {"status": r["status"], "repeat": ln.get("repeat_group") is not None}
        if r["start"] is not None:
            e["start_err"] = r["start"] - g["start"]
            e["end_err"] = r["end"] - g["end"]
        w_ok = w_t = 0
        for w, (gs, ge) in zip(r["words"], g["words"]):
            if w["start"] is not None:
                w_t += 1
                w_ok += abs(w["start"] - gs) <= 0.3
        e["words"], e["words_timed"], e["words_ok"] = len(g["words"]), w_t, w_ok
        rows.append(e)
    return rows


def aggregate(rows):
    n = len(rows)
    al = [r for r in rows if r["status"] == "aligned"]
    timed = [r for r in rows if "start_err" in r]
    s_al = [abs(r["start_err"]) for r in al if "start_err" in r]
    e_al = [abs(r["end_err"]) for r in al if "end_err" in r]
    s_t = [abs(r["start_err"]) for r in timed]
    words = sum(r["words"] for r in rows)
    return {
        "lines": n, "aligned_share": len(al) / n, "timed_share": len(timed) / n,
        "unmatched_share": sum(r["status"] == "unmatched" for r in rows) / n,
        "correct_lines_share": sum(1 for r in timed if abs(r["start_err"]) <= 1.0 and r["status"] != "unmatched") / n,
        "aligned_precision_1s": (sum(1 for x in s_al if x <= 1.0) / len(s_al)) if s_al else None,
        "line_start_median_ms_aligned": 1000 * statistics.median(s_al) if s_al else None,
        "line_start_p95_ms_aligned": 1000 * pct(s_al, 0.95) if s_al else None,
        "line_end_median_ms_aligned": 1000 * statistics.median(e_al) if e_al else None,
        "line_end_p95_ms_aligned": 1000 * pct(e_al, 0.95) if e_al else None,
        "line_start_median_ms_timed": 1000 * statistics.median(s_t) if s_t else None,
        "line_start_p95_ms_timed": 1000 * pct(s_t, 0.95) if s_t else None,
        "words_timed_share": sum(r["words_timed"] for r in rows) / words,
        "words_within_300ms_share": sum(r["words_ok"] for r in rows) / words,
        "repeated_lines_wrong_over_2s": sum(1 for r in timed if r["repeat"] and abs(r["start_err"]) > 2.0),
        "repeated_lines_timed": sum(1 for r in timed if r["repeat"]),
        "aligned_wrong_over_2s": sum(1 for x in s_al if x > 2.0),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(ROOT / "datasets" / "jamendolyrics"))
    ap.add_argument("--out", default=str(ROOT / "temp" / "p2" / "jamendo"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--stages", default="sep,tr,a,b,int8,ft")
    ap.add_argument("--eval-only", action="store_true")
    ap.add_argument("--subset-lang", default="en", help="language subset for INT8 / htdemucs_ft variants")
    a = ap.parse_args()
    ds, out = Path(a.dataset), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    songs = [s for s in load_songs(ds) if s["consistent"]]
    if a.limit:
        songs = songs[:a.limit]
    sub = [s for s in songs if s["lang"] == a.subset_lang]
    stages = set(a.stages.split(","))
    print(f"songs: {len(songs)} (subset {a.subset_lang}: {len(sub)})", flush=True)
    sep = lambda s, m="htdemucs": out / "sep" / m / s["stem"]  # noqa: E731
    voc = lambda s, m="htdemucs": str(sep(s, m) / "vocals.wav")  # noqa: E731
    src_audio = lambda s, src: s["audio"] if src == "mix" else voc(s, "htdemucs_ft" if src == "vocals_ft" else "htdemucs")  # noqa: E731
    variants = [("mix", "float16"), ("vocals", "float16")]
    sub_variants = [("vocals", "int8_float16"), ("mix", "int8_float16"), ("vocals_ft", "float16")]
    trp = lambda s, src, ct: out / "tr" / f"{s['stem']}__{src}__{ct}.json"  # noqa: E731
    ap_ = lambda s, src, ct: out / "a" / f"{s['stem']}__{src}__{ct}.json"  # noqa: E731
    bp = lambda s, src, kind: out / "b" / f"{s['stem']}__{src}__{kind}.json"  # noqa: E731
    if not a.eval_only:
        if "sep" in stages:
            batch([{"type": "separate", "audio_path": s["audio"], "model": "htdemucs", "out_dir": str(sep(s)),
                    "out_path": str(sep(s) / "meta.json")} for s in songs], "Demucs htdemucs", out)
        if "ft" in stages:
            batch([{"type": "separate", "audio_path": s["audio"], "model": "htdemucs_ft", "out_dir": str(sep(s, "htdemucs_ft")),
                    "out_path": str(sep(s, "htdemucs_ft") / "meta.json")} for s in sub], "Demucs htdemucs_ft", out)
        trj = []
        if "tr" in stages:
            trj += [(s, src, ct) for s in songs for src, ct in variants]
        if "int8" in stages:
            trj += [(s, src, ct) for s in sub for src, ct in sub_variants if ct == "int8_float16"]
        if "ft" in stages:
            trj += [(s, "vocals_ft", "float16") for s in sub]
        for ct in ("float16", "int8_float16"):
            js = [{"type": "transcribe", "audio_path": src_audio(s, src), "language": s["lang"], "compute_type": ct,
                   "out_path": str(trp(s, src, ct))} for s, src, c in trj if c == ct]
            if js:
                batch(js, f"Whisper {ct}", out)
        if "a" in stages:
            by_lang = {}
            every = [(s, src, ct) for s in songs for src, ct in variants] + [(s, src, ct) for s in sub for src, ct in sub_variants]
            for s, src, ct in every:
                tr = load(trp(s, src, ct))
                if not tr:
                    continue
                by_lang.setdefault(s["lang"], []).append(
                    {"type": "align_a", "audio_path": src_audio(s, src), "language": s["lang"],
                     "align_model": ALIGN_MODELS.get(s["lang"]), "lyrics": _job_doc(s["doc"]),
                     "transcript": {"segments": [{k: x[k] for k in ("start", "end", "text")} for x in tr["segments"]]},
                     "out_path": str(ap_(s, src, ct))})
            for lang, js in by_lang.items():
                batch(js, f"WhisperX align {lang}", out)
        if "b" in stages:
            js = []
            for s in songs:
                for src in ("mix", "vocals"):
                    js.append({"type": "stable_ts", "audio_path": src_audio(s, src), "language": s["lang"],
                               "lyrics": _job_doc(s["doc"]), "windows": None, "out_path": str(bp(s, src, "whole"))})
                    A = load(ap_(s, src, "float16"))
                    if A:
                        blocks = [{"start": w["start"], "end": w["end"], "line_ids": [w["line_id"]]} for w in A["windows"]]
                        js.append({"type": "stable_ts", "audio_path": src_audio(s, src), "language": s["lang"],
                                   "lyrics": _job_doc(s["doc"]), "windows": blocks, "out_path": str(bp(s, src, "win"))})
            batch(js, "stable-ts", out)
    # ------------------------------------------------------------ evaluate
    results, per_song, timing = {}, [], {}

    def add(cfg, song, final):
        rows = evaluate(song, final)
        results.setdefault(cfg, {"all": []})
        results[cfg]["all"] += rows
        results[cfg].setdefault(song["lang"], []).extend(rows)
        return aggregate(rows)

    for s in songs:
        rec = {"stem": s["stem"], "lang": s["lang"], "lines": len(s["gt"])}
        fa = {}
        for src in ("mix", "vocals"):
            A = load(ap_(s, src, "float16"))
            if not A:
                continue
            raw_match = {"lines": {k: {**v, "flags": list(v.get("flags", [])),
                                       "words": [{**w, "timing": "recognized_match" if w["status"] == "matched" else None} for w in v["words"]]}
                                   for k, v in A["match"]["lines"].items()}}
            add(f"A_{src}_recognition_only", s, raw_match)
            fa[src] = methods.finalize_a(s["doc"], A)
            rec[f"A_{src}"] = add(f"A_{src}", s, fa[src])
            for kind in ("whole", "win"):
                B = load(bp(s, src, kind))
                if B:
                    B["windowed"] = kind == "win"
                    fb = methods.finalize_b(s["doc"], B)
                    rec[f"B_{kind}_{src}"] = add(f"B_{kind}_{src}", s, fb)
                    if kind == "win":
                        fa[f"Bwin_{src}"] = fb
        if "mix" in fa and "vocals" in fa:
            ratio = lambda src: fa[src]["summary"]["recognition_match"]["word_match_ratio"] or 0  # noqa: E731
            ch = methods.choose_source({"mix": ratio("mix"), "vocals": ratio("vocals")})
            rec["auto_source"] = ch
            add("A_auto_source", s, fa[ch])
            if f"Bwin_{ch}" in fa:
                comb = methods.combine(s["doc"], fa[ch], fa[f"Bwin_{ch}"])
                A = load(ap_(s, ch, "float16"))
                validate(s["doc"], comb, A["match"]["insertions"], voc(s))
                rec["auto"] = add("auto", s, comb)
                comb_b = methods.combine(s["doc"], fa[ch], fa[f"Bwin_{ch}"], primary="B")
                add("auto_primary_B", s, comb_b)
                add("auto_no_agreement_required", s, methods.combine(s["doc"], fa[ch], fa[f"Bwin_{ch}"], require_agreement=False))
            if "Bwin_vocals" in fa:
                add("auto_vocals_fixed", s, methods.combine(s["doc"], fa["vocals"], fa["Bwin_vocals"]))
        for src, ct in sub_variants:
            if s["lang"] != a.subset_lang:
                continue
            A = load(ap_(s, src, ct))
            if A:
                add(f"A_{src}_{ct}", s, methods.finalize_a(s["doc"], A))
                if (src, ct) != ("vocals_ft", "float16"):
                    add(f"A_{src}_float16_same_subset", s, methods.finalize_a(s["doc"], load(ap_(s, src, "float16"))))
        per_song.append(rec)
        for p, key in [(trp(s, "mix", "float16"), "whisper_fp16_mix"), (trp(s, "vocals", "float16"), "whisper_fp16_vocals"),
                       (trp(s, "vocals", "int8_float16"), "whisper_int8_vocals"), (ap_(s, "vocals", "float16"), "whisperx_vocals"),
                       (bp(s, "vocals", "whole"), "stable_ts_whole_vocals"), (bp(s, "vocals", "win"), "stable_ts_win_vocals"),
                       (sep(s) / "meta.json", "demucs_htdemucs"), (sep(s, "htdemucs_ft") / "meta.json", "demucs_htdemucs_ft")]:
            d = load(p)
            if d:
                t = timing.setdefault(key, {"inference_seconds": [], "rtf": [], "load_seconds": [], "torch_peak": []})
                t["inference_seconds"].append(d.get("inference_seconds"))
                t["rtf"].append(d.get("rtf"))
                t["load_seconds"].append(d.get("load_seconds"))
                t["torch_peak"].append((d.get("memory") or {}).get("torch_reserved_peak_bytes"))
    summary = {cfg: {k: aggregate(v) for k, v in d.items() if v} for cfg, d in results.items()}
    tsum = {k: {"n": len(v["rtf"]), "rtf_median": statistics.median([x for x in v["rtf"] if x is not None] or [0]),
                "inference_seconds_median": statistics.median([x for x in v["inference_seconds"] if x is not None] or [0]),
                "load_seconds_max": max([x for x in v["load_seconds"] if x is not None] or [0]),
                "torch_reserved_peak_gb_max": round(max([x for x in v["torch_peak"] if x] or [0]) / 1e9, 2)} for k, v in timing.items()}
    batches = [json.loads(x) for x in (out / "batches.jsonl").read_text(encoding="utf-8").splitlines()] if (out / "batches.jsonl").exists() else []
    report = {"songs": len(songs), "subset_lang": a.subset_lang, "subset_songs": len(sub), "metrics": summary,
              "timing": tsum, "batches": batches, "per_song": per_song, "thresholds": methods.THRESHOLDS}
    (out / "benchmark_summary.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    keys = ["aligned_share", "correct_lines_share", "aligned_precision_1s", "line_start_median_ms_aligned", "line_start_p95_ms_aligned",
            "line_end_median_ms_aligned", "words_within_300ms_share", "unmatched_share", "repeated_lines_wrong_over_2s"]
    print("cfg".ljust(40) + " ".join(k[:12].rjust(12) for k in keys))
    for cfg, d in summary.items():
        m = d["all"]
        print(cfg.ljust(40) + " ".join(("%12.3f" % m[k]) if isinstance(m[k], float) else str(m[k]).rjust(12) for k in keys))


if __name__ == "__main__":
    main()
