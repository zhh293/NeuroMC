@echo off
chcp 65001 >nul
cd /d "%~dp0service"
python -m mcai_companion.console
if errorlevel 1 pause

