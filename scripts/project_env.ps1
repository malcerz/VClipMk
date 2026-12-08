# P3.0: dot-source in every VClipMk install / setup script:  . "$PSScriptRoot\project_env.ps1"
# Sets the cache / temp / model variables for THIS PowerShell process and its children only
# (never globally), from the single source of truth src\paths.py, and verifies them.
$ErrorActionPreference = 'Stop'
$here = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path.TrimEnd('\')
# P7 17: install folder chosen by scripts\install_vclipmk.ps1 (never the system drive); default J:\VClipMk
$rootFile = Join-Path $here 'config\install_root.txt'
$VClipRoot = if ($env:VCLIPMK_EXPECTED_ROOT) { $env:VCLIPMK_EXPECTED_ROOT } elseif (Test-Path $rootFile) { (Get-Content $rootFile -Raw).Trim() } else { 'J:\VClipMk' }
if ($here -ne $VClipRoot) { throw "VClipMk musi byc instalowany w $VClipRoot (skrypt uruchomiono z $here)." }
if ($VClipRoot.Substring(0, 2) -ieq $env:SystemDrive) { throw "VClipMk nie moze byc instalowany na dysku systemowym ($env:SystemDrive)." }
Set-Location $VClipRoot
$BasePython = 'C:\Python\python.exe'  # existing Python 3.10, used read-only to create venvs inside J:\VClipMk
if (-not (Test-Path $BasePython)) { throw 'Nie znaleziono Python 3.10 w C:\Python' }
$lines = & $BasePython -I -c "import sys; sys.path.insert(0, r'$VClipRoot'); import src.paths as p; print('\n'.join(f'{k}={v}' for k, v in p.ENV.items()))"
if ($LASTEXITCODE) { throw 'Nie udalo sie odczytac src\paths.py' }
foreach ($l in $lines) { $k, $v = $l -split '=', 2; Set-Item -Path "env:$k" -Value $v }
function Assert-InProject([string]$Path, [string]$What = 'zapis') {
    $full = [System.IO.Path]::GetFullPath($Path)
    if (-not ($full -eq $VClipRoot -or $full.StartsWith($VClipRoot + '\', [StringComparison]::OrdinalIgnoreCase))) {
        throw "VClipMk: $What poza $VClipRoot jest zablokowany: $full"
    }
}
foreach ($k in 'HF_HOME','HF_HUB_CACHE','HF_DATASETS_CACHE','TORCH_HOME','OLLAMA_MODELS','PIP_CACHE_DIR','CONDA_PKGS_DIRS','CONDA_ENVS_PATH','TEMP','TMP','TMPDIR','XDG_CACHE_HOME','CUDA_CACHE_PATH','TRITON_CACHE_DIR','TORCHINDUCTOR_CACHE_DIR','TORCH_EXTENSIONS_DIR','PYTHONPYCACHEPREFIX','MPLCONFIGDIR','NUMBA_CACHE_DIR','NLTK_DATA') {
    Assert-InProject (Get-Item "env:$k").Value "zmienna $k"
}
if ($env:PIP_REQUIRE_VIRTUALENV -ne '1') { throw 'PIP_REQUIRE_VIRTUALENV musi byc 1 (brak instalacji globalnych).' }
Write-Host "VClipMk: zmienne zapisu ustawione na $VClipRoot (tylko dla tego procesu)."
