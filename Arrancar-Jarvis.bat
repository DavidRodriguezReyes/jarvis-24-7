@echo off
start "" /min node "%~dp0jarvis-server.js"
start "" powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%USERPROFILE%\jarvis.ps1"
