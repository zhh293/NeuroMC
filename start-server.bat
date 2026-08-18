@echo off
chcp 65001 >nul
cd /d "%~dp0service"
python -m mcai_companion
if errorlevel 1 pause

