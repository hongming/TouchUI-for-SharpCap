@echo off
setlocal
cd /d "%~dp0.."
if exist "runtime\python\python.exe" (
  "runtime\python\python.exe" scripts\windows_launcher.py %*
) else (
  python scripts\windows_launcher.py %*
)
if errorlevel 1 pause
