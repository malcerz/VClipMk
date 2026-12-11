"""VClipMk 1.0.11: Parent-side MuseTalk 1.5 Lip-Sync queue runner (stage P5.5).

Spawns ``J:\\VClipMk\\environments\\musetalk\\Scripts\\python.exe -m src.lipsync.worker`` silently
(zero console windows), streams stdout/stderr live into ``logging_hub``, supports progress callbacks,
cancellation, resume, and single-clip ms-offset re-sync without re-generating the base LTX clip.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from src import logging_hub as LH
from src import paths
from src.lipsync import MUSETALK_PY, is_available, model_status
from src.lipsync.audio import extract_vocal_fragment, find_project_vocals, resolve_song_sha256, verify_vocals_alignment
from src.process_utils import kill_tree, silent_popen, stream_pipe


class LipSyncCancelled(Exception):
    pass


def run_lipsync_queue(
    jobs: list[dict],
    *,
    use_fp16: bool = True,
    batch_size: int | None = None,
    on_progress: Callable[[dict], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict:
    """Run one or more Lip-Sync jobs in a single isolated MuseTalk worker process (model loaded once)."""
    if not jobs:
        return {"results": [], "load_seconds": 0.0, "wall_seconds": 0.0, "peak_vram_gib": 0.0}
    st = model_status()
    if not st["available"]:
        raise RuntimeError(
            f"MuseTalk 1.5 nie jest w pełni zainstalowany (brak: {', '.join(st['missing_weights']) or 'środowisko'}). "
            "Uruchom scripts\\setup_musetalk.ps1."
        )

    stamp = f"{os.getpid()}_{int(time.time() * 1000)}"
    spec_path = paths.ensure_inside(paths.TEMP / f"vclipmk_lipsync_{stamp}.json", "specyfikacja Lip-Sync")
    cancel_file = paths.TEMP / f"vclipmk_lipsync_{stamp}.cancel"
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(
        json.dumps(
            {
                "jobs": jobs,
                "use_fp16": bool(use_fp16),
                "batch_size": batch_size,
                "cancel_file": str(cancel_file),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    env = paths.child_env({"PYTHONPATH": str(paths.ROOT)})
    t0 = time.perf_counter()
    LH.log("lipsync", "INFO", f"Start workera MuseTalk 1.5 ({len(jobs)} klipów, fp16={use_fp16})")
    proc = silent_popen(
        [str(MUSETALK_PY), "-m", "src.lipsync.worker", str(spec_path)],
        cwd=str(paths.ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        log_module="lipsync",
        log_cmd=True,
        log_level="DEBUG",
    )
    err_lines: list[str] = []
    err_t = stream_pipe(proc.stderr, log_module="lipsync", level="WARNING", collect=err_lines, max_collect=400)

    def _watch_cancel():
        while proc.poll() is None:
            if cancel_check and cancel_check():
                try:
                    cancel_file.write_text("cancel", encoding="utf-8")
                except OSError:
                    pass
                return
            time.sleep(0.2)

    threading.Thread(target=_watch_cancel, daemon=True).start()

    results: list[dict] = []
    clip_errors: list[dict] = []
    loaded_ev: dict = {}
    released_ev: dict = {}
    cancelled = False
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                LH.log("lipsync", "DEBUG", line)
                continue
            kind = ev.get("event")
            if kind == "loaded":
                loaded_ev = ev
                LH.log(
                    "lipsync",
                    "INFO",
                    f"Załadowano MuseTalk 1.5 w {ev.get('load_seconds')}s "
                    f"(precyzja={ev.get('precision')}, batch={ev.get('batch_size')}, VRAM={ev.get('vram_gib')} GiB)",
                )
            elif kind == "progress" and on_progress:
                on_progress({"stage": "lipsync", **ev})
            elif kind == "clip_done":
                meta = ev.get("meta") or {}
                results.append(meta)
                qc = meta.get("qc") or {}
                LH.log(
                    "lipsync",
                    "WARNING" if qc.get("warnings_pl") or not qc.get("pass") else "INFO",
                    f"Lip-Sync gotowy [{ev.get('clip_id')}]: {meta.get('frames_out')} kl., "
                    f"inf={meta.get('inference_seconds')}s ({meta.get('inference_fps')} kl./s), "
                    f"VRAM={meta.get('peak_vram_gib')} GiB, QC={'OK' if qc.get('pass') else 'UWAGA'}, "
                f"status={qc.get('lipsync_status_pl') or qc.get('lipsync_status') or '—'}, "
                f"zmienione_usta={(qc.get('animation') or {}).get('modified_share')}, "
                f"usta_otwarte_przy_wokalu={(qc.get('animation') or {}).get('mouth_open_active_share')}",
                )
            elif kind == "clip_error":
                clip_errors.append({"clip_id": ev.get("clip_id"), "error": ev.get("error"), "kind": ev.get("kind")})
                LH.log("lipsync", "ERROR", f"Lip-Sync [{ev.get('clip_id')}] przerwany: {ev.get('error')}")
            elif kind == "cancelled":
                cancelled = True
            elif kind == "released":
                released_ev = ev
        rc = proc.wait()
        err_t.join(timeout=3)
    finally:
        spec_path.unlink(missing_ok=True)
        cancel_file.unlink(missing_ok=True)
        if proc.poll() is None:
            kill_tree(proc.pid)

    wall = round(time.perf_counter() - t0, 3)
    if cancelled or (cancel_check and cancel_check()):
        raise LipSyncCancelled("Synchronizacja Lip-Sync anulowana — ukończone klipy zostały zachowane.")
    if rc != 0:
        tail = "\n".join(err_lines[-20:])
        LH.log("lipsync", "ERROR", f"Worker MuseTalk zakończył się błędem (rc={rc}):\n{tail}")
        raise RuntimeError(f"Worker Lip-Sync (MuseTalk) zakończył się błędem (rc={rc}): {tail}")

    return {
        "results": results,
        "errors": clip_errors,
        "load_seconds": loaded_ev.get("load_seconds"),
        "batch_size": loaded_ev.get("batch_size"),
        "precision": loaded_ev.get("precision"),
        "wall_seconds": wall,
        "peak_vram_gib": released_ev.get("peak_vram_gib"),
    }


def prepare_clip_job(
    project_dir: str | Path,
    *,
    clip_id: str,
    base_mp4: str | Path,
    original_audio: str | Path,
    audio_start_s: float,
    audio_duration_s: float,
    out_dir: str | Path,
    offset_ms: float = 0.0,
    use_isolated_vocals: bool = True,
    fps_mode: str = "native",
    target_face_ref: str | Path | None = None,
    source_frame_range: list[int] | None = None,
    target_face_ref_version: str | None = None,
    blend_mode: str = "mouth",
) -> dict:
    """Prepare a single Lip-Sync job dict (extracts exact vocal fragment from Demucs cache or full mix)."""
    pdir = Path(project_dir)
    out = paths.ensure_inside(Path(out_dir), "katalog Lip-Sync klipu")
    out.mkdir(parents=True, exist_ok=True)
    song_sha = resolve_song_sha256(pdir) or paths.sha256_file(original_audio)

    audio_src = Path(original_audio)
    used_isolated = False
    if use_isolated_vocals:
        voc = find_project_vocals(pdir, audio_sha256=song_sha)
        if voc and voc.exists():
            chk = verify_vocals_alignment(voc, original_audio)
            if chk["ok"]:
                audio_src = voc
                used_isolated = True
            else:
                LH.log("lipsync", "WARNING", f"Pomijam izolowany wokal ({chk.get('reason_pl')}) — używam oryginalnego miksu.")

    vocal_wav = out / "vocal_fragment.wav"
    extract_vocal_fragment(audio_src, audio_start_s, audio_duration_s, vocal_wav, offset_ms=offset_ms)

    # Also prepare exact original-mix preview audio slice for comfortable playback review
    mix_preview_wav = out / "mix_fragment.wav"
    extract_vocal_fragment(original_audio, audio_start_s, audio_duration_s, mix_preview_wav, offset_ms=offset_ms)

    return {
        "clip_id": clip_id,
        "base_mp4": str(Path(base_mp4)),
        "base_sha256": paths.sha256_file(base_mp4),
        "vocal_wav": str(vocal_wav),
        "mux_audio_path": str(mix_preview_wav),
        "out_dir": str(out),
        "song_sha256": song_sha,
        "audio_start_s": round(float(audio_start_s), 4),
        "audio_end_s": round(float(audio_start_s) + float(audio_duration_s), 4),
        "offset_ms": float(offset_ms),
        "use_isolated_vocals": used_isolated,
        "fps_mode": fps_mode,
        "target_face_ref": str(target_face_ref) if target_face_ref else None,
        "target_face_ref_version": target_face_ref_version,
        "blend_mode": blend_mode,
        "source_frame_range": source_frame_range,
    }
