@echo off
REM Score Ticker launcher for Windows. Double-click to start.
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw score_ticker.py %* & exit /b 0)
where py >nul 2>nul && (py score_ticker.py %* & exit /b 0)
where python >nul 2>nul && (python score_ticker.py %* & exit /b 0)
echo Python 3 was not found. Install it from https://www.python.org/downloads/
echo (tick "Add python.exe to PATH" during setup), then run this again.
pause
