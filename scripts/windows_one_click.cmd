@echo off
setlocal
cd /d C:\SharpCap-Bridge
start "" pythonw scripts\windows_launcher.py --start-all %*
