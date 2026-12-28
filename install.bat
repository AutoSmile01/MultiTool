@echo off
setlocal
cd /d "%~dp0"

echo === MultiTool Setup ===
echo.

set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%LOCALAPPDATA%\uv;%PATH%"

where uv >nul 2>nul
if %errorlevel% neq 0 (
    echo Installing uv package manager...
    powershell -NoProfile -ExecutionPolicy ByPass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::Tls12; irm https://astral.sh/uv/install.ps1 | iex"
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
if exist "uv.lock" (
    uv sync --frozen --python 3.12
) else (
    uv sync --python 3.12
)
if %errorlevel% neq 0 (
    echo.
    echo Error: uv sync failed. Check internet connection and try again.
    pause
    exit /b 1
)

if exist "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" (
    echo Building MultiTool.exe...
    C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /codepage:65001 /target:winexe /optimize /r:System.Windows.Forms.dll /win32icon:app\assets\icon.ico /out:MultiTool.exe app\assets\launcher.cs
    if %errorlevel% neq 0 (
        echo Warning: failed to build MultiTool.exe. You can still launch via run.bat.
    )
) else (
    echo Warning: .NET csc.exe not found. Launch via run.bat or prebuilt MultiTool.exe.
)

echo.
echo Done! Launch MultiTool.exe or run.bat.
pause