"""Child-process entry point for GPU models.

Run as ``python -m src.workers.model_jobs <job.json>``. Each model runs in
its own process so that its CUDA context is destroyed on exit; the parent
then verifies the release through NVML. Events are written to stdout as
lines prefixed with ``@@VCLIP `` followed by JSON.
"""
import json
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import src  # noqa: F401  (sets HF/Torch cache variables to J:)

PREFIX = "@@VCLIP "


def emit(event, **data):
    sys.stdout.write(PREFIX + json.dumps({"event": event, **data}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _cancel_checker(path):
    p = Path(path) if path else None
    return (lambda: p.exists()) if p else (lambda: False)


def run_beat_this(job, cancelled):
    from src.audio.io import decode_audio
    from src.analyzers.beat_this.analyzer import analyze
    import torch
    audio = decode_audio(job["audio_path"])
    if cancelled():
        raise InterruptedError("Analiza anulowana.")
    result = analyze(audio)
    if torch.cuda.is_available():
        result["benchmark"]["torch_allocated_peak_bytes"] = int(torch.cuda.max_memory_allocated())
        result["benchmark"]["torch_reserved_peak_bytes"] = int(torch.cuda.max_memory_reserved())
    return result


def run_music_flamingo(job, cancelled):
    from src.audio.io import decode_audio
    from src.analyzers.music_flamingo import analyzer as mf
    session = mf.FlamingoSession(job.get("precision", "auto"), cancelled)
    emit("progress", label="Music Flamingo — ładowanie modelu (jeden raz na przebieg)", fraction=0.0)
    session.load()
    emit("progress", label=f"Music Flamingo załadowany w {session.load_seconds:.1f} s", fraction=0.02)
    audio = decode_audio(job["audio_path"], sr=session.rate)
    out = {"load_seconds": session.load_seconds, "track": None, "segments": {}}
    fields = job.get("fields")
    segs = job.get("segments") or []
    total = (len(fields) if fields else 0) + len(segs) * len(mf.SEGMENT_QUESTIONS)
    done = 0
    try:
        if fields:
            samples, offset, _ = mf.track_samples(audio, session.rate, job.get("clip_seconds"))

            def track_progress(label, i, n):
                emit("progress", label=label, fraction=(i / max(1, total)))
            out["track"] = mf.analyze_track(session, samples, offset, fields, progress=track_progress)
            emit("track", result=out["track"])
            done += len(fields)
        for k, seg in enumerate(segs):
            if cancelled():
                raise InterruptedError("Analiza anulowana.")
            emit("progress", label=f"Music Flamingo — segment {seg['id']} ({k + 1}/{len(segs)}), "
                                   f"audio {seg['window']['start']:.2f}–{seg['window']['end']:.2f} s",
                 fraction=done / max(1, total))
            res = mf.analyze_segment(session, audio.samples, seg["window"])
            res["segment_id"] = seg["id"]
            res["requested_window"] = seg["window"]
            out["segments"][seg["id"]] = res
            emit("segment", id=seg["id"], key=seg.get("cache_key"), result=res)
            done += len(mf.SEGMENT_QUESTIONS)
        out["memory"] = session.memory()
        out["device"] = session.device
        out["precision"] = mf.precision_label(session.precision, session.cuda)
        return out
    finally:
        session.close()


JOBS = {"beat_this": run_beat_this, "music_flamingo": run_music_flamingo}


def main():
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    cancelled = _cancel_checker(job.get("cancel_file"))
    from src.gpu.monitor import ResourceSampler
    sampler = ResourceSampler(pid=os.getpid(), interval=0.2)
    sampler.start()
    started = time.perf_counter()
    try:
        result = JOBS[job["type"]](job, cancelled)
        sampler.stop()
        emit("result", result=result, child={"pid": os.getpid(), "wall_seconds": time.perf_counter() - started,
                                             **sampler.as_dict()})
        return 0
    except InterruptedError as e:
        sampler.stop()
        emit("cancelled", message=str(e), child={"pid": os.getpid(), **sampler.as_dict()})
        return 3
    except Exception as e:
        sampler.stop()
        emit("error", message=str(e), traceback=traceback.format_exc())
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
