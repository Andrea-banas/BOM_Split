@echo off
setlocal
set "BOM_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%BOM_PYTHON%" (
    echo BOM Split: Python was not found in "%BOM_PYTHON%".
    echo Prepare the project's .venv using the README, then try again.
    pause
    exit /b 1
)
"%BOM_PYTHON%" -I -B -X utf8 "%~dp0scripts\windows_launcher.py"
if errorlevel 1 (
    pause
    exit /b 1
)
