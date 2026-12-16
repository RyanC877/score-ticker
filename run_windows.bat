@echo off
REM Score Ticker launcher for Windows. Double-click to start.
setlocal
title Score Ticker
cd /d "%~dp0"

if not exist "score_ticker.py" (
  echo score_ticker.py was not found next to this launcher.
  echo If you opened the .zip directly, extract it first ^(right-click it, Extract All^),
  echo then run run_windows.bat from the extracted folder.
  pause
  exit /b 1
)

REM Find a working Python 3. "py" is the python.org launcher; plain "python" may be
REM the Microsoft Store placeholder, which is skipped because it cannot run code.
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY (python -c "import sys" >nul 2>nul && set "PY=python")
if not defined PY (
  echo Python 3 was not found.
  echo Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^),
  echo then run this again.
  pause
  exit /b 1
)

REM Check the version and tkinter here, where any error is visible.
%PY% -c "import sys; assert sys.version_info >= (3, 8), 'needs Python 3.8 or newer, found ' + sys.version.split()[0]; import tkinter"
if errorlevel 1 (
  echo.
  echo This Python can't run Score Ticker ^(it needs Python 3.8+ with tkinter^). The error is above.
  echo Reinstalling Python from python.org with "tcl/tk and IDLE" ticked fixes a missing tkinter.
  pause
  exit /b 1
)

REM Start the ticker without a console window and report whether it came up.
%PY% score_ticker.py --detach %*
if errorlevel 1 (
  echo.
  pause
  exit /b 1
)
timeout /t 4 >nul
