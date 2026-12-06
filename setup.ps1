$ErrorActionPreference='Stop'
$root=Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$python='C:\Python\python.exe'
if (-not (Test-Path $python)) { throw 'Nie znaleziono Python 3.10 w C:\Python' }
if (-not (Test-Path '.venv310\Scripts\python.exe')) { & $python -m venv .venv310 }
& '.venv310\Scripts\python.exe' -m pip install --upgrade pip
& '.venv310\Scripts\python.exe' -m pip install --index-url https://download.pytorch.org/whl/cu130 torch torchaudio
& '.venv310\Scripts\python.exe' -m pip install PySide6==6.12.1 pyqtgraph librosa soundfile soxr psutil transformers accelerate huggingface_hub einops rotary-embedding-torch beat-this bitsandbytes nvidia-ml-py soundcard
