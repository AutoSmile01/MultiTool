@echo off
setlocal
cd /d "%~dp0"

echo === MultiTool Setup ===
echo.

set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%LOCALAPPDATA%\uv;%PATH%"

where uv >nul 2>nul
if %errorlevel% neq 0 (
    echo Installing uv package manager...
    powershell -NoProfile -ExecutionPolicy ByPass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; irm https://astral.sh/uv/install.ps1 | iex"
)

where uv >nul 2>nul
if %errorlevel% neq 0 (
    echo.
    echo Error: failed to install uv. Check internet connection and try again.
    pause
    exit /b 1
)

echo Installing Python 3.12 and dependencies...
set "UV_LINK_MODE=copy"
uv sync --python 3.12
if %errorlevel% neq 0 (
    echo.
    echo Error: uv sync failed. Check internet connection and try again.
    pause
    exit /b 1
)

if exist "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" (
    echo Building MultiTool.exe...
    C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /target:winexe /optimize /r:System.Windows.Forms.dll /win32icon:app\assets\icon.ico /out:MultiTool.exe app\assets\launcher.cs
)

echo.
echo Done! Launch MultiTool.exe or run.bat.
pause
