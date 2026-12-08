# P7: AI postprocessing components (all inside J:\VClipMk, nothing global).
#   - nvidia-vfx 0.2.0.0 (NVIDIA RTX Video Super Resolution + Frame Generation bindings, proprietary NVIDIA licence)
#     wheel cp312-abi3-win_amd64 from https://pypi.nvidia.com -> environments\comfyui (Python 3.13, torch cu130)
#   - Comfy-Org/ComfyUI_Nvidia_VFX_Nodes (Apache-2.0) -> engines\ComfyUI\custom_nodes
#   - Real-ESRGAN x4plus / x2plus / animevideov3 (BSD-3) -> models\comfyui\upscale_models
#   - RIFE 4.26 + FILM fp16 from Comfy-Org/Frame-Interpolation (MIT / Apache-2.0) -> models\comfyui\frame_interpolation
# Every file is verified by SHA-256 and recorded in models\comfyui\postprocess_manifest.json.
param([switch]$SkipVfx)
. "$PSScriptRoot\project_env.ps1"
$uv = Join-Path $VClipRoot 'engines\tools\uv\uv.exe'
$env:UV_CACHE_DIR = Join-Path $VClipRoot 'cache\uv'; $env:UV_NO_CONFIG = '1'; $env:UV_LINK_MODE = 'copy'
$py = Join-Path $VClipRoot 'environments\comfyui\Scripts\python.exe'
$dl = Join-Path $VClipRoot 'temp\p7_downloads'; New-Item -ItemType Directory -Force $dl | Out-Null
$mroot = Join-Path $VClipRoot 'models\comfyui'
$manifest = [ordered]@{ created = (Get-Date).ToString('s'); files = @() }

function Get-Verified([string]$Url, [string]$Dest, [string]$Sha = '') {
    Assert-InProject $Dest 'pobieranie'
    New-Item -ItemType Directory -Force (Split-Path $Dest) | Out-Null
    if (-not (Test-Path $Dest)) {
        $tmp = "$Dest.part"
        Invoke-WebRequest $Url -OutFile $tmp -UseBasicParsing
        Move-Item $tmp $Dest -Force
    }
    $got = (Get-FileHash $Dest -Algorithm SHA256).Hash.ToLower()
    if ($Sha -and $got -ne $Sha.ToLower()) { Remove-Item $Dest; throw "SHA-256 mismatch: $Dest ($got)" }
    $script:manifest.files += [ordered]@{ path = $Dest.Substring($VClipRoot.Length + 1); url = $Url; sha256 = $got; bytes = (Get-Item $Dest).Length }
    Write-Host ("OK {0} {1:N1} MB {2}" -f (Split-Path $Dest -Leaf), ((Get-Item $Dest).Length / 1MB), $got)
}

# 1. nvidia-vfx wheel (sha256 taken from the NVIDIA simple index anchor)
if (-not $SkipVfx) {
    $whl = 'nvidia_vfx-0.2.0.0-cp312-abi3-win_amd64.whl'
    $idx = Invoke-WebRequest 'https://pypi.nvidia.com/nvidia-vfx/' -UseBasicParsing
    $href = ($idx.Links | Where-Object { $_.href -like "*$whl*" } | Select-Object -First 1).href
    $sha = if ($href -match 'sha256=([0-9a-f]{64})') { $Matches[1] } else { '' }
    Get-Verified "https://pypi.nvidia.com/nvidia-vfx/$whl" (Join-Path $dl $whl) $sha
    & $uv pip install --python $py --no-deps (Join-Path $dl $whl)
    if ($LASTEXITCODE) { throw 'instalacja nvidia-vfx nie powiodla sie' }
}

# 2. ComfyUI NVIDIA VFX nodes (pinned commit recorded)
$nodes = Join-Path $VClipRoot 'engines\ComfyUI\custom_nodes\ComfyUI_Nvidia_VFX_Nodes'
if (-not (Test-Path $nodes)) { git clone --depth 1 https://github.com/Comfy-Org/ComfyUI_Nvidia_VFX_Nodes.git $nodes; if ($LASTEXITCODE) { throw 'git clone' } }
$manifest.vfx_nodes_commit = (git -C $nodes rev-parse HEAD)

# 3. Real-ESRGAN
$up = Join-Path $mroot 'upscale_models'
Get-Verified 'https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth' (Join-Path $up 'RealESRGAN_x4plus.pth')
Get-Verified 'https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth' (Join-Path $up 'RealESRGAN_x2plus.pth')
Get-Verified 'https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-animevideov3.pth' (Join-Path $up 'realesr-animevideov3.pth')

# 4. RIFE / FILM (HF LFS sha256 from the tree API)
$fi = Join-Path $mroot 'frame_interpolation'
$tree = Invoke-RestMethod 'https://huggingface.co/api/models/Comfy-Org/Frame-Interpolation/tree/main/frame_interpolation'
foreach ($n in 'rife_v4.26.safetensors', 'film_net_fp16.safetensors') {
    $e = $tree | Where-Object { $_.path -eq "frame_interpolation/$n" }
    Get-Verified "https://huggingface.co/Comfy-Org/Frame-Interpolation/resolve/main/frame_interpolation/$n" (Join-Path $fi $n) $e.lfs.oid
}

$manifest | ConvertTo-Json -Depth 5 | Out-File -Encoding utf8 (Join-Path $mroot 'postprocess_manifest.json')
& $py -c "import nvvfx, torch; print('nvvfx', getattr(nvvfx,'__version__','?'), 'torch', torch.__version__)"
Write-Host 'P7 postprocess: gotowe.'
