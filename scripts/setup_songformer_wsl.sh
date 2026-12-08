#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"  # P7 17: install folder chosen by the installer (default /mnt/j/VClipMk)
PYTHON=python3
# P3.0: everything (venv, pip cache, HF/torch/CUDA/matplotlib caches, temp) under $ROOT only.
# The same variables as src/paths.py WSL_ENV (python -m src.pathcheck --print-wsl-env).
case "$ROOT" in /mnt/c/*) echo "VClipMk nie moze byc na dysku systemowym C:"; exit 1;; /mnt/[a-z]/*) ;; *) echo "VClipMk musi byc na dysku Windows (/mnt/<dysk>/...), a jest w $ROOT"; exit 1;; esac
export HF_HOME="$ROOT/cache/huggingface" HF_HUB_CACHE="$ROOT/cache/huggingface/hub" HUGGINGFACE_HUB_CACHE="$ROOT/cache/huggingface/hub"
export HF_MODULES_CACHE="$ROOT/cache/huggingface/modules" TORCH_HOME="$ROOT/cache/torch" TMPDIR="$ROOT/temp" TEMP="$ROOT/temp" TMP="$ROOT/temp"
export XDG_CACHE_HOME="$ROOT/cache/wsl/xdg" XDG_CONFIG_HOME="$ROOT/cache/wsl/config" CUDA_CACHE_PATH="$ROOT/cache/wsl/cuda"
export PYTORCH_KERNEL_CACHE_PATH="$ROOT/cache/wsl/torch_kernels" PIP_CACHE_DIR="$ROOT/cache/wsl/pip" PYTHONPYCACHEPREFIX="$ROOT/cache/wsl/pycache"
export MPLCONFIGDIR="$ROOT/cache/wsl/matplotlib" NUMBA_CACHE_DIR="$ROOT/cache/wsl/numba" TRITON_CACHE_DIR="$ROOT/cache/wsl/triton" PIP_REQUIRE_VIRTUALENV=1
mkdir -p "$ROOT/environments" "$HF_HUB_CACHE" "$TORCH_HOME" "$TMPDIR" "$ROOT/reports" "$XDG_CACHE_HOME" "$XDG_CONFIG_HOME" "$CUDA_CACHE_PATH" "$PIP_CACHE_DIR" "$MPLCONFIGDIR"
if [ ! -x "$ROOT/environments/songformer/bin/python" ]; then "$PYTHON" -m venv "$ROOT/environments/songformer"; fi
source "$ROOT/environments/songformer/bin/activate"
python -m pip install --upgrade pip
python -m pip install --index-url https://download.pytorch.org/whl/cu128 torch==2.9.1+cu128 torchvision==0.24.1+cu128 torchaudio==2.9.1+cu128
python -m pip install transformers==4.51.1 accelerate==1.5.2 huggingface_hub==0.30.1 safetensors==0.5.3 numpy==1.26.4 scipy==1.15.2 scikit-learn==1.6.1 pandas==2.2.3 matplotlib==3.10.1 contourpy==1.3.2 librosa==0.11.0 soundfile==0.13.1 soxr==0.5.0.post1 einops==0.8.1 einx==0.3.0 x-transformers==2.4.14 x-clip==0.14.4 ema-pytorch==0.7.7 schedulefree==1.4.1 torchmetrics==1.7.1 hydra-core==1.3.2 omegaconf==2.3.0 muq==0.1.0 vmo==0.30.5 msaf==0.1.80 loguru==0.7.3 easydict==1.13 addict==2.4.0 beartype==0.21.0 fire==0.7.1 pypinyin==0.54.0 textgrid==1.6.1 pylrc==0.1.2
python - <<'PY'
import torch,transformers,librosa,muq
print('torch',torch.__version__,'cuda',torch.cuda.is_available(),'gpu',torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
print('transformers',transformers.__version__,'librosa',librosa.__version__)
PY
