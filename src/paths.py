from pathlib import Path
import os
ROOT = Path(__file__).resolve().parents[2]
for key, value in {
    "HF_HOME": ROOT / "cache" / "huggingface",
    "HF_HUB_CACHE": ROOT / "cache" / "huggingface" / "hub",
    "TRANSFORMERS_CACHE": ROOT / "cache" / "huggingface" / "transformers",
    "TORCH_HOME": ROOT / "cache" / "torch",
    "TEMP": ROOT / "temp",
    "TMP": ROOT / "temp",
}.items():
    Path(value).mkdir(parents=True, exist_ok=True)
    os.environ.setdefault(key, str(value))
