@echo off
setlocal
title Build Wavelength.exe
cd /d "%~dp0"

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 (
    echo Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" in the installer.
    goto fail
)

if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 goto fail
)

echo Installing packages and PyInstaller...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt pyinstaller
if errorlevel 1 goto fail

echo Building dist\Wavelength.exe ...
rem --console keeps the window: it shows the address and QR code to scan.
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --console --name Wavelength --icon assets\wavelength.ico --add-data "web;web" --hidden-import app.adapters.windows.wasapi --hidden-import app.adapters.windows.app_loopback --hidden-import app.adapters.windows.speaker --hidden-import app.adapters.windows.audio_sessions --hidden-import pycaw.pycaw wavelength.py
if errorlevel 1 goto fail

echo.
echo   Done: dist\Wavelength.exe
echo.
rem CI (GitHub Actions sets CI=true) has nobody to press a key.
if not defined CI pause
exit /b 0

:fail
echo.
echo   The build failed. See the messages above.
echo.
if not defined CI pause
exit /b 1
