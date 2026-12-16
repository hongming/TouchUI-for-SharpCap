@echo off
setlocal
cd /d "%~dp0.."
if exist "runtime\python\pythonw.exe" (
  start "" "runtime\python\pythonw.exe" scripts\windows_launcher.py --start-all %*
) else (
  start "" pythonw scripts\windows_launcher.py --start-all %*
)
