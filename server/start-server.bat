@echo off
title Convertly download server
cd /d "%~dp0"
where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
if not exist ".venv\Scripts\python.exe" (
  echo Creating Python environment ^(first start only^)...
  %PY% -m venv .venv || goto nopython
)
echo Installing / updating yt-dlp and friends...
".venv\Scripts\python.exe" -m pip install -q --upgrade pip
".venv\Scripts\python.exe" -m pip install -q -U -r requirements.txt || goto failed
echo.
echo Leave this window open while you use Convertly. Close it to stop the server.
echo.
".venv\Scripts\python.exe" app.py
pause
exit /b

:nopython
echo.
echo Python 3 was not found. Install it from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during setup, then run this file again.
pause
exit /b 1

:failed
echo.
echo Installing the requirements failed. Check your internet connection and try again.
pause
exit /b 1
