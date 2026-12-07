# VClipMk P4: local ComfyUI image backend. Everything lives in J:\VClipMk:
#   engines\tools\uv\uv.exe            standalone uv (downloaded once)
#   environments\_python\              standalone CPython 3.13 (no PATH, no registry, no shims)
#   environments\comfyui\              separate venv (torch cu130 for RTX 50 / SM 120)
#   engines\ComfyUI\                   ComfyUI git checkout (pinned tag)
#   models\comfyui\                    model files (extra_model_paths.yaml points here)
# The P1/P2/P3 environments (.venv310, environments\lyrics, environments\songformer) are not touched.
param([string]$ComfyTag = 'v0.47.3', [string]$UvVersion = '0.13.13', [string]$PyVersion = '3.13')
. "$PSScriptRoot\project_env.ps1"
$ErrorActionPreference = 'Stop'

$tools = Join-Path $VClipRoot 'engines\tools\uv'
$pyDir = Join-Path $VClipRoot 'environments\_python'
$venv = Join-Path $VClipRoot 'environments\comfyui'
$comfy = Join-Path $VClipRoot 'engines\ComfyUI'
$models = Join-Path $VClipRoot 'models\comfyui'
foreach ($p in $tools, $pyDir, $venv, $comfy, $models) { Assert-InProject $p 'instalacja ComfyUI' }

# uv: cache, python installs, tool dirs inside the project; never touch PATH or the registry.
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
foreach ($k in 'UV_CACHE_DIR', 'UV_PYTHON_INSTALL_DIR', 'UV_PYTHON_BIN_DIR', 'UV_TOOL_DIR', 'UV_TOOL_BIN_DIR') { Assert-InProject (Get-Item "env:$k").Value $k }

$uv = Join-Path $tools 'uv.exe'
if (-not (Test-Path $uv)) {
    New-Item -ItemType Directory -Force $tools | Out-Null
    $zip = Join-Path $VClipRoot "temp\uv-$UvVersion.zip"
    $url = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
    Invoke-WebRequest -UseBasicParsing $url -OutFile $zip
    Invoke-WebRequest -UseBasicParsing "$url.sha256" -OutFile "$zip.sha256"
    $want = ((Get-Content "$zip.sha256" -Raw) -split '\s+')[0]
    Remove-Item "$zip.sha256"
    $got = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
    if ($got -ne ([string]$want).Trim().ToLower()) { throw "uv: zly SHA-256 ($got)" }
    Expand-Archive $zip -DestinationPath $tools -Force
    Remove-Item $zip
}
& $uv --version

& $uv python install $PyVersion --no-bin --no-registry
if ($LASTEXITCODE) { throw 'uv python install failed' }
$basePy = (& $uv python find $PyVersion).Trim()
Assert-InProject $basePy 'interpreter bazowy'

if (-not (Test-Path (Join-Path $comfy '.git'))) {
    git -c advice.detachedHead=false clone --depth 1 --branch $ComfyTag https://github.com/comfyanonymous/ComfyUI $comfy
    if ($LASTEXITCODE) { throw 'git clone ComfyUI failed' }
}

if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) { & $uv venv $venv --python $basePy }
$py = Join-Path $venv 'Scripts\python.exe'
$env:VIRTUAL_ENV = $venv
& $uv pip install --python $py --index-url https://download.pytorch.org/whl/cu130 torch torchvision torchaudio
if ($LASTEXITCODE) { throw 'torch install failed' }
& $uv pip install --python $py -r (Join-Path $comfy 'requirements.txt') websocket-client nvidia-ml-py opencv-python-headless protobuf sentencepiece
if ($LASTEXITCODE) { throw 'ComfyUI requirements failed' }

foreach ($d in 'diffusion_models', 'text_encoders', 'vae', 'loras', 'unet', 'clip') { New-Item -ItemType Directory -Force (Join-Path $models $d) | Out-Null }
foreach ($d in 'input', 'output', 'temp', 'user') { New-Item -ItemType Directory -Force (Join-Path $VClipRoot "cache\comfyui\$d") | Out-Null }
& $py -c "import torch, sys; print(sys.version); print('torch', torch.__version__, 'cuda', torch.version.cuda, torch.cuda.get_device_name(0), torch.cuda.get_device_capability(0)); print('arch list', torch.cuda.get_arch_list())"
& $uv pip freeze --python $py | Out-File -Encoding utf8 (Join-Path $VClipRoot 'environments\comfyui\freeze.txt')
Write-Host "ComfyUI $ComfyTag zainstalowany: $comfy, venv: $venv"
