"""P1.2 technical validation: cancellation during active inference (Music
Flamingo, SongFormer/WSL2, Qwen) and manual Music Flamingo precisions.

Usage: run_p1_2_validation.py <audio> --out <folder> [--tests cancel-mf cancel-songformer cancel-qwen precision]
"""
import argparse
import glob
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import src  # noqa: E402,F401
from src.gpu.monitor import global_vram  # noqa: E402
from src.pipeline import Pipeline  # noqa: E402


def mb(x):
    return round(x / 2 ** 20, 1) if x is not None else None


def cancel_run(audio, engines, trigger, cold=False, detailed=False, qwen_cold=False):
    state = {"armed_at": None, "label": None}
    t0 = time.perf_counter()

    def progress(label, pct):
        print(f"[{time.perf_counter() - t0:6.1f}] {label}", flush=True)
        state["label"] = label

    def cancelled():
        if state["armed_at"] is None and trigger(state):
            state["armed_at"] = time.perf_counter()
            state["vram_at_cancel"] = (global_vram() or {}).get("used_bytes")
            print("  -> cancel requested", flush=True)
        return state["armed_at"] is not None
    base = (global_vram() or {}).get("used_bytes")
    pipe = Pipeline(audio, engines, "auto", detailed, None, None, None, cold, progress=progress, cancelled=cancelled)
    if qwen_cold:
        import src.pipeline as pl
        orig = pl.cache_load
        pl.cache_load = lambda sha, engine, cfg: None if engine == "qwen" else orig(sha, engine, cfg)
    out = {"baseline_global_vram_mb": mb(base)}
    try:
        pipe.run()
        out["status"] = "FAIL"
        out["error"] = "pipeline finished without cancellation"
    except InterruptedError as e:
        t_exc = time.perf_counter()
        time.sleep(1.0)
        after = (global_vram() or {}).get("used_bytes")
        rep = getattr(e, "process_report", None)
        out.update({"message": str(e), "cancel_to_exception_seconds": round(t_exc - state["armed_at"], 3),
                    "label_at_cancel": state["label"], "vram_at_cancel_mb": mb(state.get("vram_at_cancel")),
                    "vram_after_mb": mb(after), "vram_delta_vs_baseline_mb": mb(after - base) if after and base else None,
                    "process_report": rep})
        out["status"] = "PASS" if after is not None and base is not None and after - base < 300 * 2 ** 20 else "FAIL"
    finally:
        if qwen_cold:
            pl.cache_load = orig
    return out


def precision_test(audio, precision):
    from src.workers.process_runner import run_job
    t = time.perf_counter()
    result, report = run_job({"type": "music_flamingo", "audio_path": str(audio), "precision": precision,
                              "fields": ["genre", "summary"], "segments": []}, label=f"MF {precision}")
    tr = result["track"]
    return {"precision": precision, "status": tr["status"], "answers": tr["answers"],
            "load_seconds": round(result["load_seconds"], 1), "inference_seconds": round(tr["benchmark"]["inference_seconds"], 1),
            "process_wall_seconds": report["wall_seconds"], "torch_allocated_peak_mb": mb(result["memory"].get("torch_allocated_peak_bytes")),
            "torch_reserved_peak_mb": mb(result["memory"].get("torch_reserved_peak_bytes")),
            "global_vram_peak_mb": mb(report["parent_sampler"]["peak_global_vram_bytes"]),
            "process_rss_peak_mb": mb(report["parent_sampler"]["peak_process_tree_rss_bytes"]),
            "vram_released": report["vram_release"]["released"], "pid_listed_after_exit": report["vram_release"]["pid_listed_by_nvml"],
            "wall_seconds": round(time.perf_counter() - t, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--tests", nargs="*", default=["cancel-mf", "cancel-songformer", "cancel-qwen", "precision"])
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / "validation.json"
    report = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def save():
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    full = {"Librosa", "Beat This!", "SongFormer", "Music Flamingo"}
    if "cancel-mf" in a.tests:
        # Track answers are cached; detailed segments are re-run by bypassing the
        # segment cache through a forced id list.
        def trig(state, seen={"t": None}):
            if state["label"] and "segment S02" in state["label"]:
                seen["t"] = seen["t"] or time.perf_counter()
                return time.perf_counter() - seen["t"] > 3.0
            return False
        pipe_engines = full
        import src.pipeline as pl
        orig = pl.cache_load
        pl.cache_load = lambda sha, engine, cfg: None if engine == "music_flamingo_segment" else orig(sha, engine, cfg)
        try:
            report["cancel_music_flamingo"] = cancel_run(a.audio, pipe_engines, trig, detailed=True)
        finally:
            pl.cache_load = orig
        save()
    if "cancel-songformer" in a.tests:
        def trig(state):
            for f in glob.glob(str(ROOT / "temp" / "songformer_*.pid.phase")):
                try:
                    if Path(f).read_text().strip() == "inference":
                        return True
                except OSError:
                    pass
            return False
        import src.pipeline as pl
        orig = pl.cache_load
        pl.cache_load = lambda sha, engine, cfg: None if engine == "songformer" else orig(sha, engine, cfg)
        orig_cached = pl.Pipeline.cached

        def cached(self, sha, engine, config, fn):
            if engine == "songformer":
                return fn(), False
            return orig_cached(self, sha, engine, config, fn)
        pl.Pipeline.cached = cached
        try:
            report["cancel_songformer_wsl"] = cancel_run(a.audio, {"Librosa", "SongFormer"}, lambda s: trig(s))
        finally:
            pl.cache_load = orig
            pl.Pipeline.cached = orig_cached
        save()
    if "cancel-qwen" in a.tests:
        def trig(state, seen={"t": None}):
            if state["label"] and "Qwen" in state["label"]:
                seen["t"] = seen["t"] or time.perf_counter()
                return time.perf_counter() - seen["t"] > 15.0
            return False
        report["cancel_qwen"] = cancel_run(a.audio, full | {"Qwen"}, trig, detailed=True, qwen_cold=True)
        save()
    if "precision" in a.tests:
        report["precision"] = [precision_test(a.audio, p) for p in ("auto", "8-bit", "bf16")]
        save()
    print(json.dumps(report, indent=2, ensure_ascii=False)[:6000])


if __name__ == "__main__":
    main()
