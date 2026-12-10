"""1.0.6: ACE-Step 1.5 Music Understanding integration for VClipMk.

Runs ``worker.py`` inside the existing ``J:\\Ace-Steps\\python_embeded\\python.exe``
environment without reinstalling or modifying ``J:\\Ace-Steps\\``, redirecting all
cache/temp writes strictly to ``J:\\VClipMk\\``.

Important rules:
* Analyzes the ACTUAL audio via ACE-Step's audio tokenizer (5Hz semantic codes)
  and 5Hz LM ``understand_music`` — never blindly copies an imported JSON caption.
* If an imported ACE-Step JSON provides ``audio_codes``, reuse is allowed ONLY
  after verifying token count matches the measured audio duration (±1.0 s at 5 Hz)
  and only when ``allow_verified_json_codes=True``.
* Declared BPM, duration, key and lyrics from ACE-Step NEVER replace measured
  Beat This!, Librosa, SongFormer, Demucs or P2 lyrics synchronization.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

from src import paths

ACESTEP_ROOT = Path(os.environ.get("VCLIPMK_ACESTEP_ROOT", r"J:\Ace-Steps"))
DEFAULT_DIT = "acestep-v15-turbo"
DEFAULT_LM = "acestep-5Hz-lm-1.7B"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ANALYZER_MODES = {
    "acestep": "ACE-Step — szybka analiza",
    "music_flamingo": "Music Flamingo — szczegółowa analiza",
    "auto": "Automatyczny",
}


def _find_python(root: Path = ACESTEP_ROOT) -> Path | None:
    for sub in ("python_embeded/python.exe", "python_embedded/python.exe"):
        p = root / sub
        if p.exists():
            return p
    return None


def _pick_dit(root: Path = ACESTEP_ROOT) -> str | None:
    ckpt = root / "checkpoints"
    for name in ("acestep-v15-turbo", "acestep-v15-base", "acestep-v15-xl-turbo", "acestep-v15-xl-base"):
        if (ckpt / name).is_dir():
            return name
    return None


def _pick_lm(root: Path = ACESTEP_ROOT) -> str | None:
    ckpt = root / "checkpoints"
    if not ckpt.is_dir():
        return None
    for name in ("acestep-5Hz-lm-1.7B", "acestep-5Hz-lm-4B", "acestep-5Hz-lm-0.6B"):
        if (ckpt / name).is_dir():
            return name
    for d in sorted(ckpt.glob("acestep-5Hz-lm*")):
        if d.is_dir():
            return d.name
    return None


def status(root: Path = ACESTEP_ROOT) -> dict:
    py = _find_python(root)
    dit = _pick_dit(root)
    lm = _pick_lm(root)
    vae = (root / "checkpoints" / "vae").is_dir()
    ok = bool(py and dit and lm and vae)
    return {
        "available": ok,
        "root": str(root),
        "python": str(py) if py else None,
        "dit_model": dit,
        "lm_model": lm,
        "vae": vae,
    }


def is_available(root: Path = ACESTEP_ROOT) -> bool:
    return status(root)["available"]


def verify_json_audio_codes(json_path: str | Path, measured_duration_s: float) -> tuple[str | None, dict]:
    """Check whether an imported ACE-Step JSON contains valid 5Hz audio_codes matching measured audio duration."""
    p = Path(json_path)
    if not p.exists():
        return None, {"verified": False, "reason": "json_missing"}
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return None, {"verified": False, "reason": "json_invalid"}
    codes = str(raw.get("audio_codes") or "").strip()
    n = len(re.findall(r"<\|audio_code_\d+\|>", codes))
    if n < 10:
        return None, {"verified": False, "reason": "no_audio_codes"}
    est_dur = n / 5.0
    diff = abs(est_dur - float(measured_duration_s or 0.0))
    if diff > 1.2:
        return None, {
            "verified": False,
            "reason": "duration_mismatch",
            "codes_count": n,
            "codes_duration_est_s": round(est_dur, 2),
            "measured_duration_s": round(float(measured_duration_s), 2),
        }
    return codes, {
        "verified": True,
        "codes_count": n,
        "codes_duration_est_s": round(est_dur, 2),
        "measured_duration_s": round(float(measured_duration_s), 2),
    }


def caption_to_answers(raw: dict) -> dict:
    """Map ACE-Step ``understand_music`` output into VClipMk's standard descriptive fields.

    Preserves the full caption as ``summary`` and extracts structured cues for
    ``genre``, ``mood``, ``instruments``, ``vocals``, ``production``, ``dynamics``
    without inventing facts that aren't in the caption.
    """
    cap = (raw.get("caption") or "").strip()
    lang = (raw.get("language") or "").strip()
    lyr = (raw.get("lyrics") or "").strip()
    parts = [p.strip() for p in re.split(r"[,;]+", cap) if p.strip()]

    genre_kw = re.compile(r"\b(rock|metal|punk|pop|jazz|blues|folk|hip[- ]?hop|rap|electronic|edm|house|techno|ambient|classical|indie|post[- ]?punk|grunge|hardcore|soul|funk|reggae|country|ballad|synthwave|lo[- ]?fi|alternative|shoegaze|doom|thrash)\b", re.I)
    mood_kw = re.compile(r"\b(dark|melanchol|energetic|aggressive|calm|peaceful|sad|happy|upbeat|intense|atmospheric|brooding|nostalgic|epic|dramatic|emotional|raw|gritty|dreamy|haunting|somber|driving|heavy|uplifting|tense|intimate)\b", re.I)
    instr_kw = re.compile(r"\b(guitar|bass|drum|piano|keyboard|synth|violin|cello|sax|trumpet|brass|strings|organ|percussion|riff|distorted|acoustic|electric|cymbal|snare|808|pad|arpeggio)\b", re.I)
    voc_kw = re.compile(r"\b(vocal|voice|sing|singer|male|female|choir|rap|whisper|shout|scream|growl|instrumental|no vocals)\b", re.I)
    prod_kw = re.compile(r"\b(reverb|lo[- ]?fi|polished|raw|live|studio|compressed|warm|crisp|analog|digital|distortion|overdrive|clean|punchy|wide|mix|production)\b", re.I)
    dyn_kw = re.compile(r"\b(build|climax|crescendo|quiet|loud|soft|heavy|dynamic|steady|driving|slow|fast|tempo|drop|breakdown|fade)\b", re.I)

    def _pick(rx):
        hits = [p for p in parts if rx.search(p)]
        return ", ".join(hits) if hits else ""

    genre = _pick(genre_kw) or (parts[0] if parts else "")
    mood = _pick(mood_kw)
    instruments = _pick(instr_kw)
    vocals = _pick(voc_kw)
    if not vocals:
        if lang and lang.lower() not in ("unknown", "instrumental", "none", "n/a"):
            vocals = f"Vocals ({lang})"
        elif lyr and "[instrumental]" in lyr.lower():
            vocals = "Instrumental (no vocals)"
        elif lyr:
            vocals = "Vocals present"
    production = _pick(prod_kw)
    dynamics = _pick(dyn_kw)

    return {
        "genre": genre or cap[:160],
        "mood": mood or cap[:160],
        "instruments": instruments or cap[:200],
        "vocals": vocals or "Not specified by ACE-Step caption",
        "production": production or "See summary",
        "dynamics": dynamics or "See summary",
        "summary": cap,
    }


def analyze(
    audio_path: str | Path,
    *,
    root: Path = ACESTEP_ROOT,
    dit_model: str | None = None,
    lm_model: str | None = None,
    backend: str = "pt",
    device: str = "cuda",
    acestep_json_path: str | Path | None = None,
    allow_verified_json_codes: bool = False,
    measured_duration_s: float | None = None,
    cancelled=None,
    timeout_s: int = 300,
) -> dict:
    """Run ACE-Step 1.5 Music Understanding on ``audio_path`` in an isolated child process."""
    st = status(root)
    if not st["available"]:
        raise RuntimeError(f"ACE-Step Music Understanding niedostępny w {root}: {st}")

    worker_script = Path(__file__).resolve().parent / "worker.py"
    run_id = uuid.uuid4().hex[:10]
    tmp_dir = paths.ensure_inside(paths.TEMP / "acestep_understanding", "katalog tymczasowy ACE-Step")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_file = tmp_dir / f"result_{run_id}.json"
    codes_file = None
    json_verify_info = None

    if allow_verified_json_codes and acestep_json_path and measured_duration_s:
        codes, json_verify_info = verify_json_audio_codes(acestep_json_path, measured_duration_s)
        if codes:
            codes_file = tmp_dir / f"codes_{run_id}.txt"
            codes_file.write_text(codes, encoding="utf-8")

    cmd = [
        st["python"],
        str(worker_script),
        "--acestep-root", str(root),
        "--audio", str(audio_path),
        "--out", str(out_file),
        "--dit-model", dit_model or st["dit_model"] or DEFAULT_DIT,
        "--lm-model", lm_model or st["lm_model"] or DEFAULT_LM,
        "--backend", backend,
        "--device", device,
    ]
    if codes_file:
        cmd += ["--verified-codes-file", str(codes_file)]

    # Redirect ALL caches & temp to J:\VClipMk\; do NOT write to C: or modify J:\Ace-Steps\
    env = paths.child_env({
        "TOKENIZERS_PARALLELISM": "false",
        "ACESTEP_CACHE_DIR": str(paths.CACHE / "acestep"),
        "GRADIO_TEMP_DIR": str(paths.TEMP / "acestep_gradio"),
    })
    (paths.CACHE / "acestep").mkdir(parents=True, exist_ok=True)

    from src.process_utils import silent_popen, stream_pipe
    t0 = time.perf_counter()
    proc = silent_popen(
        cmd,
        cwd=str(paths.ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        log_module="acestep",
        log_cmd=True,
        log_level="INFO",
    )
    stdout_chunks, stderr_chunks = [], []
    t_out = stream_pipe(proc.stdout, log_module="acestep", level="DEBUG", collect=stdout_chunks, max_collect=400)
    t_err = stream_pipe(proc.stderr, log_module="acestep", level="WARNING", collect=stderr_chunks, max_collect=400)
    while proc.poll() is None:
        if cancelled and cancelled():
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise InterruptedError("Analiza ACE-Step anulowana przez użytkownika.")
        if time.perf_counter() - t0 > timeout_s:
            proc.kill()
            raise TimeoutError(f"Analiza ACE-Step przekroczyła limit {timeout_s} s.")
        time.sleep(0.2)
    t_out.join(timeout=3)
    t_err.join(timeout=3)
    stdout_chunks = ["\n".join(stdout_chunks)]
    stderr_chunks = ["\n".join(stderr_chunks)]

    wall_s = round(time.perf_counter() - t0, 3)
    if proc.returncode != 0 or not out_file.exists():
        err_tail = ("".join(stderr_chunks) or "".join(stdout_chunks))[-2000:]
        raise RuntimeError(f"Worker ACE-Step zakończył się błędem (kod {proc.returncode}): {err_tail}")

    res = json.loads(out_file.read_text(encoding="utf-8"))
    try:
        out_file.unlink()
        if codes_file and codes_file.exists():
            codes_file.unlink()
    except OSError:
        pass

    res["answers"] = caption_to_answers(res.get("raw") or {})
    res.setdefault("benchmark", {})["process_wall_seconds"] = wall_s
    if json_verify_info is not None:
        res["json_codes_verification"] = json_verify_info
    res["authoritative_note_pl"] = (
        "Opis muzyczny pochodzi z ACE-Step 1.5 (5Hz LM). Wartości BPM, beaty, długość i synchronizacja tekstu "
        "pozostają wyłącznie z pomiarów Beat This!, Librosa, SongFormer i Demucs."
    )
    return res
