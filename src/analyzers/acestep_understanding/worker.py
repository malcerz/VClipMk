"""Isolated worker executed by ``J:\\Ace-Steps\\python_embeded\\python.exe``.

Analyzes actual audio using ACE-Step 1.5's official pipeline:
1. ``AceStepHandler.initialize_service`` + ``convert_src_audio_to_codes(audio_path)``
   (VAE + 5Hz audio tokenizer on the real audio waveform);
2. ``LLMHandler.initialize`` (``acestep-5Hz-lm-1.7B``) + ``understand_music(llm_handler, audio_codes)``.

Does NOT modify ``J:\\Ace-Steps\\`` and does NOT write outside ``J:\\VClipMk\\``
(all cache/temp environment variables are redirected by the parent via ``paths.child_env()``).
"""
import argparse
import gc
import json
import os
import re
import sys
import time
from pathlib import Path


def _count_codes(codes: str) -> int:
    return len(re.findall(r"<\|audio_code_\d+\|>", codes or ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--acestep-root", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dit-model", default="acestep-v15-turbo")
    ap.add_argument("--lm-model", default="acestep-5Hz-lm-1.7B")
    ap.add_argument("--backend", default="pt")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--verified-codes-file", default="")
    args = ap.parse_args()

    t_total0 = time.perf_counter()
    acestep_root = Path(args.acestep_root)
    if str(acestep_root) not in sys.path:
        sys.path.insert(0, str(acestep_root))

    import torch
    from acestep.handler import AceStepHandler
    from acestep.llm_inference import LLMHandler
    from acestep.inference import understand_music

    device = args.device
    if device == "cuda" and not torch.cuda.is_available():
        device = "cpu"

    ckpt_dir = str(acestep_root / "checkpoints")
    dit_load_s = 0.0
    tok_s = 0.0
    codes_source = "audio_tokenizer"
    codes_string = ""

    if args.verified_codes_file and Path(args.verified_codes_file).exists():
        codes_string = Path(args.verified_codes_file).read_text(encoding="utf-8").strip()
        if _count_codes(codes_string) > 0:
            codes_source = "verified_json_codes"

    if not codes_string:
        t0 = time.perf_counter()
        dit = AceStepHandler()
        init_msg, ok = dit.initialize_service(
            project_root=str(acestep_root),
            config_path=args.dit_model,
            device=device,
            use_flash_attention=False,
            compile_model=False,
            offload_to_cpu=(device == "cuda"),
        )
        dit_load_s = time.perf_counter() - t0
        if not ok:
            raise RuntimeError(f"AceStepHandler.initialize_service failed: {init_msg}")

        t1 = time.perf_counter()
        codes_string = dit.convert_src_audio_to_codes(args.audio)
        tok_s = time.perf_counter() - t1

        # Release DiT/VAE VRAM before loading 5Hz LM
        del dit
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        if not codes_string or _count_codes(codes_string) == 0:
            raise RuntimeError(f"convert_src_audio_to_codes produced no tokens: {str(codes_string)[:300]}")

    n_codes = _count_codes(codes_string)

    t2 = time.perf_counter()
    llm = LLMHandler()
    lm_msg, lm_ok = llm.initialize(
        checkpoint_dir=ckpt_dir,
        lm_model_path=args.lm_model,
        backend=args.backend,
        device=device,
        offload_to_cpu=False,
    )
    lm_load_s = time.perf_counter() - t2
    if not lm_ok:
        raise RuntimeError(f"LLMHandler.initialize failed: {lm_msg}")

    t3 = time.perf_counter()
    res = understand_music(
        llm_handler=llm,
        audio_codes=codes_string,
        temperature=0.35,
        use_constrained_decoding=True,
    )
    und_s = time.perf_counter() - t3

    peak_vram = int(torch.cuda.max_memory_allocated()) if torch.cuda.is_available() else 0
    del llm
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    total_s = time.perf_counter() - t_total0
    out = {
        "status": "success" if res.success else "failed",
        "error": res.error,
        "status_message": res.status_message,
        "source": "ACE-Step 1.5 (5Hz LM)",
        "model": args.lm_model,
        "dit_model": args.dit_model,
        "backend": args.backend,
        "device": device,
        "codes_source": codes_source,
        "audio_codes_count": n_codes,
        "audio_codes_duration_est_s": round(n_codes / 5.0, 2),
        "raw": {
            "caption": res.caption or "",
            "lyrics": res.lyrics or "",
            "bpm": res.bpm,
            "duration": res.duration,
            "keyscale": res.keyscale or "",
            "language": res.language or "",
            "timesignature": res.timesignature or "",
        },
        "benchmark": {
            "dit_load_seconds": round(dit_load_s, 3),
            "tokenize_seconds": round(tok_s, 3),
            "lm_load_seconds": round(lm_load_s, 3),
            "understand_seconds": round(und_s, 3),
            "load_seconds": round(dit_load_s + lm_load_s, 3),
            "inference_seconds": round(tok_s + und_s, 3),
            "total_seconds": round(total_s, 3),
            "peak_vram_bytes": peak_vram,
        },
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
