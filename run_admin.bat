@echo off
title colors - Audio Visualizer ^& Strobe System (Administrator)
cd /d "%~dp0"

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator permissions for Lenovo Legion main case WMI LED control...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

python main.py
if errorlevel 1 (
    echo.
    echo An error occurred. Make sure dependencies are installed:
    echo python -m pip install numpy pygame soundcard comtypes
    pause
)
