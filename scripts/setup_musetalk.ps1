# VClipMk 1.0.11: Isolated MuseTalk 1.5 Lip-Sync environment & models strictly in J:\VClipMk.
#   environments\musetalk\   separate Python 3.13 venv (PyTorch cu130 for RTX 5070 Ti / SM 120)
#   engines\MuseTalk\        TMElyralab/MuseTalk repository
#   models\musetalk\         MuseTalk 1.5 UNet, SD-VAE-ft-mse, Whisper-tiny, BiSeNet face-parsing
# Existing environments (.venv310, comfyui, lyrics, songformer) are NEVER touched.
param([string]$PyVersion = '3.13')
. "$PSScriptRoot\project_env.ps1"
$ErrorActionPreference = 'Stop'

$tools = Join-Path $VClipRoot 'engines\tools\uv'
$pyDir = Join-Path $VClipRoot 'environments\_python'
$venv = Join-Path $VClipRoot 'environments\musetalk'
$repo = Join-Path $VClipRoot 'engines\MuseTalk'
$models = Join-Path $VClipRoot 'models\musetalk'
foreach ($p in $tools, $pyDir, $venv, $repo, $models) { Assert-InProject $p 'instalacja MuseTalk' }

$env:UV_CACHE_DIR = Join-Path $VClipRoot 'cache\uv'
$env:UV_PYTHON_INSTALL_DIR = $pyDir
$env:UV_PYTHON_BIN_DIR = Join-Path $VClipRoot 'environments\_python\bin'
$env:UV_TOOL_DIR = Join-Path $VClipRoot 'cache\uv\tools'
$env:UV_TOOL_BIN_DIR = Join-Path $VClipRoot 'cache\uv\tools\bin'
$env:UV_NO_MODIFY_PATH = '1'
$env:UV_PYTHON_INSTALL_REGISTRY = '0'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_LINK_MODE = 'copy'
$env:UV_NO_CONFIG = '1'

$uv = Join-Path $tools 'uv.exe'
if (-not (Test-Path $uv)) { throw "Brak uv.exe w $uv — uruchom najpierw setup_comfyui.ps1." }

$basePy = (& $uv python find $PyVersion).Trim()
Assert-InProject $basePy 'interpreter bazowy'

if (-not (Test-Path (Join-Path $repo '.git'))) {
    git clone --depth 1 https://github.com/TMElyralab/MuseTalk.git $repo
    if ($LASTEXITCODE) { throw 'git clone MuseTalk failed' }
}

if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
    & $uv venv $venv --python $basePy
    if ($LASTEXITCODE) { throw 'uv venv musetalk failed' }
}
$py = Join-Path $venv 'Scripts\python.exe'
$env:VIRTUAL_ENV = $venv

& $uv pip install --python $py --index-url https://download.pytorch.org/whl/cu130 torch torchvision torchaudio
if ($LASTEXITCODE) { throw 'torch cu130 install failed' }

& $uv pip install --python $py `
    "diffusers>=0.30.2,<0.36" `
    "transformers>=4.44.0,<5.0" `
    "accelerate>=0.33.0" `
    "huggingface_hub[hf_xet]>=0.26.0" `
    "safetensors" `
    "einops>=0.8.0" `
    "omegaconf" `
    "opencv-python-headless" `
    "pillow" `
    "numpy" `
    "scipy" `
    "librosa>=0.10.2" `
    "soundfile" `
    "psutil" `
    "nvidia-ml-py" `
    "tqdm"
if ($LASTEXITCODE) { throw 'MuseTalk Python deps install failed' }

# Install facenet-pytorch without overriding torch/pillow versions (for MTCNN + InceptionResnetV1 face ID)
& $uv pip install --python $py --no-deps facenet-pytorch
if ($LASTEXITCODE) { throw 'facenet-pytorch install failed' }

foreach ($d in 'musetalkV15', 'sd-vae', 'whisper', 'face-parse-bisent', 'facenet') {
    New-Item -ItemType Directory -Force (Join-Path $models $d) | Out-Null
}

# Download MuseTalk 1.5 weights strictly into J:\VClipMk\models\musetalk\
$dlScript = @"
import sys
sys.path.insert(0, r'$VClipRoot')
import src
from pathlib import Path
from huggingface_hub import hf_hub_download

root = Path(r'$models')

def dl(repo_id, filename, dest_dir, local_name=None):
    dest = dest_dir / (local_name or Path(filename).name)
    if dest.exists() and dest.stat().st_size > 1024:
        print(f'SKIP (exists): {dest}')
        return
    print(f'DOWNLOAD {repo_id}/{filename} -> {dest}')
    p = hf_hub_download(repo_id=repo_id, filename=filename, local_dir=str(dest_dir))
    print(f'  OK: {p}')

# 1. MuseTalk 1.5 UNet + config
dl('TMElyralab/MuseTalk', 'musetalkV15/musetalk.json', root)
dl('TMElyralab/MuseTalk', 'musetalkV15/unet.pth', root)

# 2. SD-VAE-ft-mse
dl('stabilityai/sd-vae-ft-mse', 'config.json', root / 'sd-vae')
dl('stabilityai/sd-vae-ft-mse', 'diffusion_pytorch_model.bin', root / 'sd-vae')

# 3. Whisper-tiny audio encoder
dl('openai/whisper-tiny', 'config.json', root / 'whisper')
dl('openai/whisper-tiny', 'pytorch_model.bin', root / 'whisper')
dl('openai/whisper-tiny', 'preprocessor_config.json', root / 'whisper')

# 4. BiSeNet face parsing
dl('ManyOtherFunctions/face-parse-bisent', '79999_iter.pth', root / 'face-parse-bisent')
dl('ManyOtherFunctions/face-parse-bisent', 'resnet18-5c106cde.pth', root / 'face-parse-bisent')

print('ALL MUSETALK 1.5 WEIGHTS READY.')
"@
& $py -c $dlScript
if ($LASTEXITCODE) { throw 'MuseTalk weights download failed' }

& $py -c "import torch, diffusers, transformers, cv2, librosa, facenet_pytorch; print('torch:', torch.__version__, 'cuda:', torch.version.cuda, 'gpu:', torch.cuda.get_device_name(0), 'cap:', torch.cuda.get_device_capability(0))"
if ($LASTEXITCODE) { throw 'MuseTalk verification import failed' }

& $uv pip freeze --python $py | Out-File -Encoding utf8 (Join-Path $venv 'freeze.txt')
Write-Host "MuseTalk 1.5 zainstalowany: $repo, venv: $venv, modele: $models"
