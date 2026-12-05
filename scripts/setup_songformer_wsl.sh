#!/usr/bin/env bash
set -euo pipefail
ROOT=/mnt/j/VClipMk
PYTHON=python3
mkdir -p "$ROOT/environments" "$ROOT/cache/huggingface" "$ROOT/cache/torch" "$ROOT/temp" "$ROOT/reports"
if [ ! -x "$ROOT/environments/songformer/bin/python" ]; then "$PYTHON" -m venv "$ROOT/environments/songformer"; fi
source "$ROOT/environments/songformer/bin/activate"
export HF_HOME="$ROOT/cache/huggingface"
export HUGGINGFACE_HUB_CACHE="$ROOT/cache/huggingface/hub"
export TORCH_HOME="$ROOT/cache/torch"
export TMPDIR="$ROOT/temp"
export PIP_CACHE_DIR="$ROOT/cache/pip"
python -m pip install --upgrade pip
python -m pip install --index-url https://download.pytorch.org/whl/cu128 torch==2.9.1+cu128 torchvision==0.24.1+cu128 torchaudio==2.9.1+cu128
python -m pip install transformers==4.51.1 accelerate==1.5.2 huggingface_hub==0.30.1 safetensors==0.5.3 numpy==1.26.4 scipy==1.15.2 scikit-learn==1.6.1 pandas==2.2.3 matplotlib==3.10.1 contourpy==1.3.2 librosa==0.11.0 soundfile==0.13.1 soxr==0.5.0.post1 einops==0.8.1 einx==0.3.0 x-transformers==2.4.14 x-clip==0.14.4 ema-pytorch==0.7.7 schedulefree==1.4.1 torchmetrics==1.7.1 hydra-core==1.3.2 omegaconf==2.3.0 muq==0.1.0 vmo==0.30.5 msaf==0.1.80 loguru==0.7.3 easydict==1.13 addict==2.4.0 beartype==0.21.0 fire==0.7.1 pypinyin==0.54.0 textgrid==1.6.1 pylrc==0.1.2
python - <<'PY'
import torch,transformers,librosa,muq
print('torch',torch.__version__,'cuda',torch.cuda.is_available(),'gpu',torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
print('transformers',transformers.__version__,'librosa',librosa.__version__)
PY
