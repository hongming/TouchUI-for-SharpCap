@echo off
setlocal
cd /d C:\SharpCap-Bridge
python scripts\windows_launcher.py %*
if errorlevel 1 pause
