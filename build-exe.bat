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

rem Code-signing: stops "Windows protected your PC". Runs only when a certificate is set up:
rem   WAVELENGTH_SIGN_PFX       path to the code-signing certificate (.pfx)
rem   WAVELENGTH_SIGN_PASSWORD  its password
rem Without them the exe is built unsigned, as before.
if not defined WAVELENGTH_SIGN_PFX (
    echo Not signing: WAVELENGTH_SIGN_PFX is not set, so Windows will warn the first time it runs.
    goto signed
)
set "SIGNTOOL="
for /f "delims=" %%S in ('where signtool 2^>nul') do if not defined SIGNTOOL set "SIGNTOOL=%%S"
if not defined SIGNTOOL for /f "delims=" %%S in ('dir /b /s "%ProgramFiles(x86)%\Windows Kits\10\bin\*\x64\signtool.exe" 2^>nul') do set "SIGNTOOL=%%S"
if not defined SIGNTOOL (
    echo signtool.exe was not found. Install the Windows SDK, or put signtool on PATH.
    goto fail
)
echo Signing dist\Wavelength.exe ...
"%SIGNTOOL%" sign /f "%WAVELENGTH_SIGN_PFX%" /p "%WAVELENGTH_SIGN_PASSWORD%" /fd sha256 /tr http://timestamp.digicert.com /td sha256 /d "Wavelength" dist\Wavelength.exe
if errorlevel 1 goto fail
"%SIGNTOOL%" verify /pa dist\Wavelength.exe
if errorlevel 1 goto fail
:signed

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
