# VClipMk installer / bootstrap (P7 §17).
# Lets the user choose the install folder (any drive except the system drive), puts the code there, records the
# folder in config\install_root.txt (read by src\paths.py, project_env.ps1 and the launcher) and runs setup.ps1
# in the NEW folder, so every environment, cache, model and temp file is created there — nothing on C:.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install_vclipmk.ps1 -Target D:\VClipMk [-Source <git url or folder>] [-DryRun]
param(
    [string]$Target,
    [string]$Source = 'https://github.com/malcerz/VClipMk.git',
    [switch]$DryRun,
    [switch]$SkipSetup
)
$ErrorActionPreference = 'Stop'
if (-not $Target) {
    Add-Type -AssemblyName System.Windows.Forms
    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
    $dlg.Description = 'VClipMk: wybierz folder instalacji (NIE na dysku systemowym). Modele zajmą ok. 200 GB.'
    if ($dlg.ShowDialog() -ne 'OK') { throw 'Anulowano.' }
    $Target = Join-Path $dlg.SelectedPath 'VClipMk'
}
$Target = [System.IO.Path]::GetFullPath($Target).TrimEnd('\')
$drive = $Target.Substring(0, 2)
if ($drive -ieq $env:SystemDrive) { throw "VClipMk nie może być instalowany na dysku systemowym ($env:SystemDrive). Wybierz inny dysk." }
if (-not (Test-Path "$drive\")) { throw "Dysk $drive nie istnieje." }
$free = (Get-PSDrive $drive.Substring(0, 1)).Free / 1GB
Write-Host ("Folder: {0}  ·  wolne: {1:N0} GB" -f $Target, $free)
if ($free -lt 300) { Write-Warning 'Zalecane co najmniej 300 GB wolnego miejsca (modele ok. 200 GB + rezerwa 100 GB na produkcję).' }
if ((Test-Path $Target) -and (Get-ChildItem $Target -Force | Select-Object -First 1) -and -not (Test-Path "$Target\src\paths.py")) {
    throw "Folder $Target nie jest pusty i nie zawiera VClipMk."
}
$steps = @()
if (-not (Test-Path "$Target\src\paths.py")) {
    if (Test-Path $Source) { $steps += "kopiowanie kodu z $Source (bez modeli, cache, środowisk, projektów, zbiorów testowych, raportów)" }
    else { $steps += "git clone $Source $Target" }
}
$steps += "zapis $Target\config\install_root.txt"
if (-not $SkipSetup) { $steps += "setup.ps1 w $Target (środowisko .venv310 i cache tylko w $Target)" }
$steps | ForEach-Object { Write-Host " - $_" }
if ($DryRun) { Write-Host 'Tryb próbny: nic nie zostało zmienione.'; return }

# git / robocopy write only into $Target; TEMP of this process is redirected there too
New-Item -ItemType Directory -Force -Path "$Target\temp" | Out-Null
$env:TEMP = "$Target\temp"; $env:TMP = "$Target\temp"
if (-not (Test-Path "$Target\src\paths.py")) {
    if (Test-Path $Source) {
        robocopy $Source $Target /E /XD models cache environments engines projects temp logs datasets reports config .venv310 .venv __pycache__ .git /NFL /NDL /NJH /NJS | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy: błąd $LASTEXITCODE" }
    } else {
        $env:GIT_CONFIG_NOSYSTEM = '1'
        git clone $Source $Target
        if ($LASTEXITCODE) { throw 'git clone nie powiódł się.' }
    }
}
New-Item -ItemType Directory -Force -Path "$Target\config" | Out-Null
Set-Content -Path "$Target\config\install_root.txt" -Value $Target -Encoding UTF8 -NoNewline
if (-not $SkipSetup) { & powershell -ExecutionPolicy Bypass -File "$Target\setup.ps1" }
Write-Host "Gotowe. Uruchom $Target\VClipMk.bat. Środowiska dodatkowe: scripts\setup_lyrics_env.ps1, scripts\setup_comfyui.ps1, scripts\setup_postprocess.ps1."
