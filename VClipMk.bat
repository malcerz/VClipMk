@echo off
setlocal
cd /d "%~dp0"
rem P3.0: VClipMk runs only from J:\VClipMk and keeps all its data there (models, caches, temp, logs).
if /I not "%~dp0"=="J:\VClipMk\" (
  echo VClipMk musi byc uruchamiany z J:\VClipMk ^(obecnie: %~dp0^).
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
".venv310\Scripts\pythonw.exe" main.py
