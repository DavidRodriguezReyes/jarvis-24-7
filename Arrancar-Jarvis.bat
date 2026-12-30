@echo off
start "" /min node "%~dp0jarvis-server.js"
start "" powershell -NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0jarvis-desktop.ps1"
