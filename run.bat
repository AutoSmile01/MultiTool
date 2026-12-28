@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Environment .venv not found. Run install.bat first.
    pause
    exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" -m app.main %*