@echo off
title RentGuard — Tools & Equipment Rental Server
echo Checking Python installation...
where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [ERROR] Python is not installed or not on PATH.
    echo Install Python 3 from https://www.python.org/downloads/ or run:
    echo   winget install Python.Python.3.12
    pause
    exit /b 1
)
python --version
echo Starting RentGuard server...
python "%~dp0backend\server.py"
pause
