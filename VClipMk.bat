@echo off
cd /d "%~dp0"
if not exist ".venv310\Scripts\pythonw.exe" (
  echo Srodowisko nie jest zainstalowane. Uruchom setup.ps1 w PowerShell.
  pause
  exit /b 1
)
".venv310\Scripts\pythonw.exe" main.py
