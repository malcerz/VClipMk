"""VClipMk 1.0.11: Isolated MuseTalk 1.5 Lip-Sync subsystem (stage P5.5).

Runs exclusively inside ``J:\\VClipMk\\environments\\musetalk\\`` with weights in
``J:\\VClipMk\\models\\musetalk\\`` and repository code in ``J:\\VClipMk\\engines\\MuseTalk\\``.
Never modifies ComfyUI, ACE-Step, Whisper, or Music Flamingo environments.
"""
from __future__ import annotations

from pathlib import Path

from src import paths

MUSETALK_VENV = paths.ENVIRONMENTS / "musetalk"
MUSETALK_PY = MUSETALK_VENV / "Scripts" / "python.exe"
MUSETALK_REPO = paths.ROOT / "engines" / "MuseTalk"
MUSETALK_MODELS = paths.MODELS / "musetalk"

REQUIRED_WEIGHTS = {
    "unet_config": MUSETALK_MODELS / "musetalkV15" / "musetalk.json",
    "unet_weights": MUSETALK_MODELS / "musetalkV15" / "unet.pth",
    "sd_vae_config": MUSETALK_MODELS / "sd-vae" / "config.json",
    "sd_vae_weights": MUSETALK_MODELS / "sd-vae" / "diffusion_pytorch_model.bin",
    "whisper_config": MUSETALK_MODELS / "whisper" / "config.json",
    "whisper_weights": MUSETALK_MODELS / "whisper" / "pytorch_model.bin",
    "bisent_weights": MUSETALK_MODELS / "face-parse-bisent" / "79999_iter.pth",
    "bisent_resnet": MUSETALK_MODELS / "face-parse-bisent" / "resnet18-5c106cde.pth",
}

LICENSE_NOTES = {
    "musetalk_code": "MIT License (TMElyralab/MuseTalk)",
    "musetalk_weights": "Commercial use allowed; verify HDTF dataset terms for commercial deployment",
    "sd_vae_ft_mse": "MIT / CreativeML Open RAIL-M (Stability AI)",
    "whisper_tiny": "MIT License (OpenAI)",
    "face_parse_bisent": "MIT License (BiSeNet / ResNet-18)",
    "facenet_pytorch": "MIT License (MTCNN + InceptionResnetV1)",
}

LIPSYNC_ENGINES = {
    "musetalk": "MuseTalk 1.5",
    "ltx_a2v": "LTX Audio-to-Video (eksperymentalny)",
}

VOCAL_GENDER_CHOICES = {
    "auto": "Automatyczny",
    "male": "Męski",
    "female": "Żeński",
}


def model_status() -> dict:
    missing = [k for k, p in REQUIRED_WEIGHTS.items() if not (p.exists() and p.stat().st_size > 100)]
    return {
        "env_exists": MUSETALK_PY.exists(),
        "repo_exists": (MUSETALK_REPO / "musetalk").is_dir(),
        "models_ready": len(missing) == 0,
        "missing_weights": missing,
        "available": MUSETALK_PY.exists() and (MUSETALK_REPO / "musetalk").is_dir() and len(missing) == 0,
        "python": str(MUSETALK_PY),
        "models_dir": str(MUSETALK_MODELS),
        "licenses": dict(LICENSE_NOTES),
    }


def is_available() -> bool:
    return bool(model_status()["available"])
