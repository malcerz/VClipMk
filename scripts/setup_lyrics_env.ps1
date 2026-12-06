# P2 lyrics environment (Demucs, faster-whisper, WhisperX, stable-ts), isolated from the P1 .venv310
# (WhisperX 3.8 requires torch 2.8; P1 uses a newer torch). Models and caches stay on the project drive.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$python = 'C:\Python\python.exe'
if (-not (Test-Path $python)) { throw 'Nie znaleziono Python 3.10 w C:\Python' }
$env:PIP_CACHE_DIR = Join-Path $root 'cache\pip'
if (-not (Test-Path 'environments\lyrics\Scripts\python.exe')) { & $python -m venv environments\lyrics }
$py = 'environments\lyrics\Scripts\python.exe'
& $py -m pip install --upgrade pip
& $py -m pip install --index-url https://download.pytorch.org/whl/cu128 torch==2.8.0 torchaudio==2.8.0 torchvision==0.23.0
& $py -m pip install whisperx==3.8.6 faster-whisper==1.2.1 ctranslate2==4.9.2 stable-ts==2.19.1 openai-whisper==20250625 demucs==4.1.0 soundfile psutil nvidia-ml-py
& $py -c "import torch,ctranslate2,faster_whisper,whisperx,stable_whisper,demucs; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), torch.cuda.get_device_capability(0) if torch.cuda.is_available() else None, 'ct2 GPUs', ctranslate2.get_cuda_device_count())"
Write-Host 'Środowisko lyrics gotowe. Modele (Whisper Large V3, wav2vec2, Demucs) pobiorą się przy pierwszej synchronizacji do cache\ i models\ projektu.'
