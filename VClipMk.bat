@echo off
setlocal
cd /d "%~dp0"
rem P3.0 / 1.0.10: VClipMk runs only from its install folder (J:\VClipMk, never the system drive)
rem and starts silently via pythonw.exe (pathcheck + launcher_check run inside VClipMk.pyw without a console).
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
start "" ".venv310\Scripts\pythonw.exe" "VClipMk.pyw"
exit /b 0
