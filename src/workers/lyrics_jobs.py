"""Child-process entry point for P2 lyrics models (runs in environments/lyrics).

``python -m src.workers.lyrics_jobs <job.json>`` — same event protocol as
``model_jobs`` (``@@VCLIP`` JSON lines on stdout). Jobs:

* ``separate``    Demucs (htdemucs / htdemucs_ft): vocals.wav + accompaniment.wav
* ``transcribe``  faster-whisper (Whisper Large V3, FP16 / INT8_FLOAT16)
* ``align_a``     WhisperX wav2vec2 alignment of the transcript, DP matching to
                  the supplied lyrics, forced re-alignment of the known text in
                  windows (method A)
* ``stable_ts``   stable-ts forced alignment of the supplied text (method B),
                  whole text or per window
"""
import json
import math
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import src  # noqa: F401,E402  (HF / Torch caches on J:)
from src.workers.model_jobs import emit, _cancel_checker  # noqa: E402

WHISPER_DIR = ROOT / "models" / "whisper"
_MODELS = {}  # reused only inside one ``batch`` process (benchmark); single jobs load once anyway


def _cached(key, loader):
    if key not in _MODELS:
        for k in [k for k in _MODELS if k[0] == key[0]]:  # one model per kind on the GPU
            del _MODELS[k]
        _free_cuda()
        _MODELS[key] = loader()
    return _MODELS[key]


def _free_cuda():
    import gc
    gc.collect()
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


def _torch_memory():
    import torch
    if not torch.cuda.is_available():
        return {}
    return {"torch_allocated_peak_bytes": int(torch.cuda.max_memory_allocated()),
            "torch_reserved_peak_bytes": int(torch.cuda.max_memory_reserved())}


def _check(cancelled):
    if cancelled():
        raise InterruptedError("Analiza anulowana.")


# --------------------------------------------------------------- separation
def run_separate(job, cancelled):
    import numpy as np
    import soundfile as sf
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model
    from src.lyrics.audio import decode
    name = job.get("model", "htdemucs")
    out = Path(job["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    emit("progress", label=f"Demucs {name} — ładowanie modelu", fraction=0.0)
    model = _cached(("demucs", name), lambda: get_model(name).eval().to("cuda"))
    load_s = time.perf_counter() - t0
    sr = model.samplerate
    wav = decode(job["audio_path"], sr=sr, channels=2)
    n = wav.shape[1]
    _check(cancelled)
    x = torch.from_numpy(wav)
    ref = x.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    x = (x - mean) / std
    t1 = time.perf_counter()
    state = {"done": 0}

    def cb(d):
        if cancelled():
            raise InterruptedError("Analiza anulowana.")
        if d.get("state") == "end":
            state["done"] = max(state["done"], d.get("segment_offset", 0) + 1)
            frac = min(0.99, d.get("segment_offset", 0) / max(1, d.get("audio_length", n)))
            el = time.perf_counter() - t1
            emit("progress", label=f"Demucs {name} — separacja wokalu", fraction=frac,
                 eta_seconds=round(el / frac - el, 1) if frac > 0.02 else None)
    with torch.inference_mode():
        sources = apply_model(model, x[None], device="cuda", shifts=int(job.get("shifts", 1)), split=True,
                              overlap=0.25, progress=False, callback=cb)[0]
    sources = sources * std + mean
    infer_s = time.perf_counter() - t1
    names = list(model.sources)
    vocals = sources[names.index("vocals")].cpu().numpy()
    acc = sum(sources[k] for k in range(len(names)) if names[k] != "vocals").cpu().numpy()
    assert vocals.shape[1] == n, "length mismatch"
    sf.write(out / "vocals.wav", vocals.T, sr, subtype="FLOAT")
    sf.write(out / "accompaniment.wav", acc.T, sr, subtype="FLOAT")
    recon = float(np.abs((vocals + acc) - wav).max())
    mem = _torch_memory()
    dur = n / sr
    return {"model": name, "sample_rate": sr, "samples": int(n), "duration_seconds": dur,
            "files": {"vocals": str(out / "vocals.wav"), "accompaniment": str(out / "accompaniment.wav")},
            "load_seconds": load_s, "inference_seconds": infer_s, "rtf": infer_s / dur,
            "reconstruction_max_abs_error": recon, "peak_abs": {"vocals": float(np.abs(vocals).max()), "accompaniment": float(np.abs(acc).max())},
            "memory": mem, "torch": torch.__version__}


# ------------------------------------------------------------ transcription
def run_transcribe(job, cancelled):
    from faster_whisper import WhisperModel
    from src.lyrics.audio import decode
    compute = job.get("compute_type", "float16")
    t0 = time.perf_counter()
    emit("progress", label=f"Whisper Large V3 ({compute}) — ładowanie", fraction=0.0)
    model = _cached(("faster_whisper", job.get("model", "large-v3"), compute),
                    lambda: WhisperModel(job.get("model", "large-v3"), device="cuda", compute_type=compute))
    load_s = time.perf_counter() - t0
    audio = decode(job["audio_path"], sr=16000)
    dur = len(audio) / 16000
    t1 = time.perf_counter()
    segs_iter, info = model.transcribe(
        audio, language=job.get("language"), beam_size=int(job.get("beam_size", 5)), word_timestamps=True,
        vad_filter=bool(job.get("vad", False)), condition_on_previous_text=False,
        temperature=[0.0, 0.2, 0.4, 0.6], compression_ratio_threshold=2.4, no_speech_threshold=0.6,
        hallucination_silence_threshold=job.get("hallucination_silence_threshold", 2.0))
    segments = []
    for s in segs_iter:
        segments.append({"start": s.start, "end": s.end, "text": s.text.strip(), "avg_logprob": s.avg_logprob,
                         "no_speech_prob": s.no_speech_prob, "compression_ratio": s.compression_ratio,
                         "temperature": s.temperature,
                         "words": [{"word": w.word.strip(), "start": w.start, "end": w.end, "probability": w.probability}
                                   for w in (s.words or [])]})
        frac = min(0.99, s.end / dur) if dur else 0
        el = time.perf_counter() - t1
        emit("progress", label=f"Whisper — transkrypcja {s.end:.0f}/{dur:.0f} s", fraction=frac,
             eta_seconds=round(el / frac - el, 1) if frac > 0.05 else None)
        _check(cancelled)
    infer_s = time.perf_counter() - t1
    import ctranslate2
    return {"model": job.get("model", "large-v3"), "compute_type": compute, "language": info.language,
            "language_probability": info.language_probability, "duration_seconds": dur, "vad": bool(job.get("vad", False)),
            "segments": segments, "load_seconds": load_s, "inference_seconds": infer_s, "rtf": infer_s / dur if dur else None,
            "ctranslate2": ctranslate2.__version__}


# ------------------------------------------------------------------ method A
def _hyp_from_aligned(segments):
    from src.lyrics.text import tokenize
    hyp = []
    for s in segments:
        for w in s.get("words", []):
            toks = tokenize(w.get("word", ""))
            if not toks:
                continue
            ok = "score" in w and w.get("start") is not None and not (isinstance(w.get("start"), float) and math.isnan(w["start"]))
            for t in toks:
                hyp.append({**t, "text": w.get("word", ""), "start": float(w["start"]) if ok else None,
                            "end": float(w["end"]) if ok else None, "prob": w.get("score"),
                            "interpolated_by_aligner": not ok})
    return hyp


def run_align_a(job, cancelled):
    import whisperx
    from src.lyrics.audio import decode
    from src.lyrics.matching import match, windows_for_refinement
    lang = job["language"]
    t0 = time.perf_counter()
    emit("progress", label=f"WhisperX — model wyrównania ({lang})", fraction=0.0)
    model, meta = _cached(("wav2vec2", lang, job.get("align_model")),
                          lambda: whisperx.load_align_model(language_code=lang, device="cuda", model_name=job.get("align_model")))
    load_s = time.perf_counter() - t0
    audio = decode(job["audio_path"], sr=16000)
    dur = len(audio) / 16000
    t1 = time.perf_counter()
    doc = job["lyrics"]
    if job.get("transcript") is not None:
        tr = [{"start": s["start"], "end": s["end"], "text": s["text"]} for s in job["transcript"]["segments"] if s["text"].strip()]
        emit("progress", label="WhisperX — wyrównanie transkrypcji", fraction=0.2)
        aligned = whisperx.align(tr, model, meta, audio, "cuda", interpolate_method="nearest", return_char_alignments=False)
        _check(cancelled)
        hyp = _hyp_from_aligned(aligned["segments"])
        res = match(doc, hyp)
        emit("progress", label="Dopasowanie tekstu i ponowne wyrównanie znanego tekstu w oknach", fraction=0.6)
        windows = windows_for_refinement(doc, res, dur) if job.get("refine", True) else []
    else:  # windows only: re-alignment of selected lines (no new transcription)
        aligned, hyp, res = {"segments": []}, [], None
        windows = job["windows"]
    text_by_line = {ln["id"]: ln["text"] for ln in doc["lines"]}
    refined = {}
    for k, w in enumerate(windows):
        _check(cancelled)
        seg = [{"start": w["start"], "end": w["end"], "text": text_by_line[w["line_id"]]}]
        try:
            out = whisperx.align(seg, model, meta, audio, "cuda", interpolate_method="nearest", return_char_alignments=False)
        except Exception as e:  # noqa: BLE001
            refined[w["line_id"]] = {"error": str(e), "window": w}
            continue
        words = [x for s in out["segments"] for x in s.get("words", [])]
        refined[w["line_id"]] = {"window": w, "words": [
            {"word": x.get("word"), "start": x.get("start") if "score" in x else None,
             "end": x.get("end") if "score" in x else None, "score": x.get("score"),
             "interpolated_by_aligner": "score" not in x} for x in words]}
        if k % 5 == 0:
            emit("progress", label=f"Wyrównanie okien {k + 1}/{len(windows)}", fraction=0.6 + 0.35 * k / max(1, len(windows)))
    infer_s = time.perf_counter() - t1
    return {"align_model": meta.get("language") and (job.get("align_model") or whisperx.alignment.DEFAULT_ALIGN_MODELS_HF.get(lang)
                                                     or whisperx.alignment.DEFAULT_ALIGN_MODELS_TORCH.get(lang)),
            "language": lang, "aligned_transcript": aligned["segments"], "hyp_words": hyp, "match": res,
            "windows": windows, "refined": refined, "load_seconds": load_s, "inference_seconds": infer_s,
            "rtf": infer_s / dur if dur else None, "duration_seconds": dur, "memory": _torch_memory()}


# ------------------------------------------------------------------ method B
def run_stable_ts(job, cancelled):
    import stable_whisper
    import torch
    from src.lyrics.audio import decode
    t0 = time.perf_counter()
    emit("progress", label="stable-ts — ładowanie Whisper Large V3", fraction=0.0)
    WHISPER_DIR.mkdir(parents=True, exist_ok=True)
    model = _cached(("stable_ts", job.get("model", "large-v3")),
                    lambda: stable_whisper.load_model(job.get("model", "large-v3"), device="cuda", download_root=str(WHISPER_DIR)))
    load_s = time.perf_counter() - t0
    audio = decode(job["audio_path"], sr=16000)
    dur = len(audio) / 16000
    lang = job["language"]
    t1 = time.perf_counter()
    blocks = job.get("windows") or [{"start": 0.0, "end": dur, "line_ids": [ln["id"] for ln in job["lyrics"]["lines"] if ln["words"]]}]
    text_by_line = {ln["id"]: ln["text"] for ln in job["lyrics"]["lines"]}
    results = []
    for k, b in enumerate(blocks):
        _check(cancelled)
        ids = [i for i in b["line_ids"] if text_by_line.get(i, "").strip()]
        if not ids:
            continue
        a, e = int(b["start"] * 16000), int(b["end"] * 16000)
        chunk = audio[a:e]
        if len(chunk) < 1600:
            continue
        text = "\n".join(text_by_line[i] for i in ids)
        try:
            r = model.align(chunk, text, language=lang, original_split=True)
        except Exception as ex:  # noqa: BLE001
            results.append({"window": b, "error": str(ex)})
            continue
        words = []
        if r is not None:
            for s in r.segments:
                for w in s.words:
                    words.append({"word": w.word.strip(), "start": w.start + b["start"], "end": w.end + b["start"],
                                  "probability": w.probability})
        results.append({"window": b, "line_ids": ids, "words": words, "failed": r is None})
        emit("progress", label=f"stable-ts — wyrównanie {k + 1}/{len(blocks)}", fraction=(k + 1) / len(blocks))
    infer_s = time.perf_counter() - t1
    return {"model": job.get("model", "large-v3"), "language": lang, "results": results, "load_seconds": load_s,
            "inference_seconds": infer_s, "rtf": infer_s / dur if dur else None, "duration_seconds": dur,
            "memory": _torch_memory(), "torch": torch.__version__, "stable_ts": stable_whisper.__version__}


def run_batch(job, cancelled):
    """Several jobs in one process (benchmark): each model is loaded once.
    Each sub-job result is written to its ``out_path``; failures are recorded
    per item and do not stop the batch."""
    items = []
    for k, sub in enumerate(job["jobs"]):
        _check(cancelled)
        t = time.perf_counter()
        emit("progress", label=f"Wsad {k + 1}/{len(job['jobs'])}: {sub['type']}", fraction=k / len(job["jobs"]))
        try:
            import torch
            torch.cuda.reset_peak_memory_stats()
            res = JOBS[sub["type"]](sub, cancelled)
            Path(sub["out_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(sub["out_path"]).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
            items.append({"out_path": sub["out_path"], "ok": True, "seconds": time.perf_counter() - t})
        except InterruptedError:
            raise
        except Exception as e:  # noqa: BLE001
            items.append({"out_path": sub.get("out_path"), "ok": False, "error": str(e)[-2000:],
                          "traceback": traceback.format_exc()[-4000:]})
    return {"items": items}


JOBS = {"separate": run_separate, "transcribe": run_transcribe, "align_a": run_align_a, "stable_ts": run_stable_ts,
        "batch": run_batch}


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
        emit("result", result=result, child={"pid": os.getpid(), "wall_seconds": time.perf_counter() - started, **sampler.as_dict()})
        return 0
    except InterruptedError as e:
        sampler.stop()
        emit("cancelled", message=str(e), child={"pid": os.getpid(), **sampler.as_dict()})
        return 3
    except Exception as e:  # noqa: BLE001
        sampler.stop()
        emit("error", message=str(e), traceback=traceback.format_exc())
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
