# VClipMk: izolowane srodowisko LatentSync 1.5 wylacznie na J: (test porownawczy, bez integracji z produkcja).
#   environments\latentsync\   venv Python 3.13 (PyTorch cu130, RTX 5070 Ti / sm_120)
#   engines\LatentSync\        bytedance/LatentSync (kod Apache-2.0)
#   models\latentsync\         wagi ByteDance/LatentSync-1.5 (OpenRAIL++), InsightFace buffalo_l (TYLKO uzytek niekomercyjny)
# VAE sd-vae-ft-mse jest wspoldzielony z models\musetalk\sd-vae. Inne srodowiska nie sa modyfikowane.
. "$PSScriptRoot\project_env.ps1"
$ErrorActionPreference = 'Stop'

$uv = Join-Path $VClipRoot 'engines\tools\uv\uv.exe'
$pyDir = Join-Path $VClipRoot 'environments\_python'
$venv = Join-Path $VClipRoot 'environments\latentsync'
$repo = Join-Path $VClipRoot 'engines\LatentSync'
$models = Join-Path $VClipRoot 'models\latentsync'
foreach ($p in $uv, $pyDir, $venv, $repo, $models) { Assert-InProject $p 'instalacja LatentSync' }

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
$env:NO_ALBUMENTATIONS_UPDATE = '1'

if (-not (Test-Path $uv)) { throw "Brak uv.exe w $uv" }
$basePy = (& $uv python find 3.13).Trim()
Assert-InProject $basePy 'interpreter bazowy'

if (-not (Test-Path (Join-Path $repo '.git'))) {
    git clone --depth 20 https://github.com/bytedance/LatentSync.git $repo
    if ($LASTEXITCODE) { throw 'git clone LatentSync failed' }
}
if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
    & $uv venv $venv --python $basePy
    if ($LASTEXITCODE) { throw 'uv venv latentsync failed' }
}
$py = Join-Path $venv 'Scripts\python.exe'
$env:VIRTUAL_ENV = $venv

& $uv pip install --python $py --index-url https://download.pytorch.org/whl/cu130 torch torchvision torchaudio
if ($LASTEXITCODE) { throw 'torch cu130 install failed' }

# Tylko zaleznosci inferencji (bez treningu, gradio, mediapipe, face-alignment).
& $uv pip install --python $py 'diffusers==0.32.2' 'transformers==4.48.0' accelerate einops omegaconf `
    opencv-python-headless numpy scipy librosa soundfile imageio imageio-ffmpeg decord kornia 'DeepCache==0.1.1' `
    onnxruntime-gpu onnx psutil nvidia-ml-py tqdm pillow requests scikit-image easydict prettytable matplotlib python_speech_features ffmpeg-python more-itertools click platformdirs
if ($LASTEXITCODE) { throw 'LatentSync deps install failed' }
# scenedetect 0.6.1 (API VideoManager z eval/) bez zaleznosci, by nie dublowac opencv-python-headless.
& $uv pip install --python $py --no-deps 'scenedetect==0.6.1'
if ($LASTEXITCODE) { throw 'scenedetect install failed' }
# insightface 1.0.1 ma gotowy wheel (0.7.3 wymaga kompilatora C++); --no-deps, aby nie dociagac albumentations.
& $uv pip install --python $py --no-deps 'insightface==1.0.1'
if ($LASTEXITCODE) { throw 'insightface install failed' }

$dl = @"
import sys, zipfile, urllib.request
sys.path.insert(0, r'$VClipRoot')
import src
from pathlib import Path
from huggingface_hub import hf_hub_download

ck = Path(r'$models') / 'checkpoints'
# auxiliary/*: tylko ocena SyncNet (eval/), nie sa potrzebne do inferencji
for name in ('latentsync_unet.pt', 'whisper/tiny.pt', 'auxiliary/syncnet_v2.model', 'auxiliary/sfd_face.pth'):
    if not (ck / name).exists():
        print('DOWNLOAD', name, flush=True)
        hf_hub_download('ByteDance/LatentSync-1.5', name, local_dir=str(ck))

aux = ck / 'auxiliary' / 'models'
dest = aux / 'buffalo_l'
if not (dest / '2d106det.onnx').exists():
    aux.mkdir(parents=True, exist_ok=True)
    z = aux / 'buffalo_l.zip'
    print('DOWNLOAD buffalo_l.zip', flush=True)
    urllib.request.urlretrieve('https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip', z)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(z) as zf:
        for m in zf.namelist():
            n = Path(m).name
            if n.endswith('.onnx'):
                (dest / n).write_bytes(zf.read(m))
    z.unlink()
print('LatentSync 1.5 weights ready.')
"@
& $py -c $dl
if ($LASTEXITCODE) { throw 'LatentSync weights download failed' }

& $py -c "import torch; print('torch', torch.__version__, torch.version.cuda, torch.cuda.get_device_name(0), torch.cuda.get_device_capability(0)); x=torch.ones(8,8,device='cuda'); print('cuda matmul ok', float((x@x).sum()))"
if ($LASTEXITCODE) { throw 'CUDA verification failed' }
& $uv pip freeze --python $py | Out-File -Encoding utf8 (Join-Path $venv 'freeze.txt')
Write-Host "LatentSync 1.5 zainstalowany: $repo, venv: $venv, modele: $models"
