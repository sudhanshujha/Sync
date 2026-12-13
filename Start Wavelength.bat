@echo off
setlocal
title Wavelength
cd /d "%~dp0"

rem ---- Find Python 3.10+ (the Microsoft Store "python" stub fails this check too)
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto nopython

rem ---- First run: create a private Python environment next to this file
if not exist ".venv\Scripts\python.exe" (
    echo First run: setting up Wavelength. This takes a minute...
    python -m venv .venv
    if errorlevel 1 goto fail
)

rem ---- Install the required packages (again only when requirements.txt changes)
fc /b requirements.txt ".venv\installed-requirements.txt" >nul 2>nul
if errorlevel 1 (
    echo Installing the packages Wavelength needs...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 goto fail
    copy /y requirements.txt ".venv\installed-requirements.txt" >nul
)

rem ---- Run
".venv\Scripts\python.exe" wavelength.py %*
if errorlevel 1 goto fail
exit /b 0

:nopython
echo.
echo   Python 3.10 or newer is needed, but it was not found.
echo.
echo   1. Download Python from https://www.python.org/downloads/
echo   2. Run the installer and TICK "Add python.exe to PATH" on its first screen.
echo   3. Double-click "Start Wavelength.bat" again.
echo.
echo   If typing python opens the Microsoft Store instead, turn off the "python.exe"
echo   App execution aliases in Settings ^> Apps ^> Advanced app settings.
echo.
pause
exit /b 1

:fail
echo.
echo   Wavelength stopped because of an error. See the messages above.
echo.
pause
exit /b 1
