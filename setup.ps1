# VClipMk main environment (.venv310). P3.0: everything is installed and cached inside J:\VClipMk only.
. "$PSScriptRoot\scripts\project_env.ps1"
Assert-InProject '.venv310' 'srodowisko Python'
if (-not (Test-Path '.venv310\Scripts\python.exe')) { & $BasePython -m venv .venv310 }
$py = '.venv310\Scripts\python.exe'
& $py -m pip install --upgrade pip
& $py -m pip install --index-url https://download.pytorch.org/whl/cu130 torch torchaudio
& $py -m pip install PySide6==6.12.1 pyqtgraph librosa soundfile soxr psutil transformers accelerate huggingface_hub einops rotary-embedding-torch beat-this bitsandbytes nvidia-ml-py soundcard
& $py -m src.pathcheck --check
