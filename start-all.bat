@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-running.ps1"
timeout /t 1 /nobreak >nul
start "MCAI Service" /D "%~dp0service" cmd /k "python -m mcai_companion"
timeout /t 2 /nobreak >nul
start "MCAI Console" /D "%~dp0service" cmd /k "python -m mcai_companion.console"
