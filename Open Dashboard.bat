@echo off
title Australian Investment Property Analyser
cd /d "%~dp0"

echo ============================================================
echo   Australian Investment Property Analyser
echo ============================================================
echo.
echo  Starting the dashboard server...
echo  Your browser will open automatically. If it does not,
echo  copy the "Dashboard:" link printed below into Chrome/Edge.
echo.
echo  Keep this window OPEN while you use the dashboard.
echo  To stop: close this window or press Ctrl+C.
echo ============================================================
echo.

REM Find a working Python. We RUN each candidate rather than relying on
REM "where" + %errorlevel% inside if-blocks (batch expands %errorlevel% at
REM parse time inside parentheses, which broke the previous version), and
REM running it also skips the fake Microsoft Store python.exe stub.
set "PYEXE="
py --version >nul 2>nul
if not errorlevel 1 set "PYEXE=py"
if not defined PYEXE (
    python --version >nul 2>nul
    if not errorlevel 1 set "PYEXE=python"
)
if not defined PYEXE (
    echo [ERROR] Python was not found on this computer.
    echo Install Python 3.10+ from https://www.python.org/downloads/
    echo and tick "Add Python to PATH" during install, then run this again.
    echo.
    pause
    exit /b 1
)
echo Using Python: %PYEXE%

REM Ensure dependencies are installed (quiet; only installs if missing)
echo Checking dependencies (first run may take a minute)...
%PYEXE% -m pip install --quiet --disable-pip-version-check -r requirements.txt

REM Launch the app (it picks a free port and opens the browser itself)
%PYEXE% app.py

echo.
echo Server stopped. If it stopped immediately, read any error above.
pause
