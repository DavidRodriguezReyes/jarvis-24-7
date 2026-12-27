@echo off
set "JF=%~dp0jarvis"
powershell -NoProfile -STA -ExecutionPolicy Bypass -Command "iex (Get-Content -LiteralPath $env:JF -Raw -Encoding UTF8)"
pause
