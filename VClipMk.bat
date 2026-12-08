@echo off
setlocal
cd /d "%~dp0"
rem P3.0 / P7 17: VClipMk runs only from its install folder (default J:\VClipMk, never the system drive)
rem and keeps all its data there. The folder check is done by src.pathcheck --check below.
if /I "%~d0"=="%SystemDrive%" (
  echo VClipMk nie moze dzialac z dysku systemowego %SystemDrive%.
  pause
  exit /b 1
)
if not exist ".venv310\Scripts\pythonw.exe" (
  echo Srodowisko nie jest zainstalowane. Uruchom setup.ps1 w PowerShell.
  pause
  exit /b 1
)
rem Cache / temp / model variables for this process tree only (single source: src\paths.py).
for /f "usebackq tokens=1,* delims==" %%a in (`".venv310\Scripts\python.exe" -m src.pathcheck --print-env`) do set "%%a=%%b"
".venv310\Scripts\python.exe" -m src.pathcheck --check
if errorlevel 1 (
  echo Kontrola lokalizacji zapisu nie powiodla sie - VClipMk nie zostanie uruchomiony.
  pause
  exit /b 1
)
rem P7 17: GPU / driver / VRAM / RAM / disk / environments / models / FFmpeg / NVENC (warnings do not block)
".venv310\Scripts\python.exe" -m src.launcher_check --quiet
if errorlevel 2 (
  echo Krytyczny problem konfiguracji - szczegoly w logs\system_check.txt
  pause
  exit /b 1
)
".venv310\Scripts\pythonw.exe" main.py
