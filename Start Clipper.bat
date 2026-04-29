@echo off
setlocal
cd /d "%~dp0"
start "Clipper Server" powershell -NoExit -ExecutionPolicy Bypass -File "%~dp0scripts\start-app.ps1"
timeout /t 3 /nobreak >nul
start "" "http://127.0.0.1:8000"
