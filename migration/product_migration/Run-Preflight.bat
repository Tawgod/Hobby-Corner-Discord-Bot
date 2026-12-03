@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python 3.11 or newer is required for the source launcher. Use the packaged Windows test if available.
  pause
  exit /b 1
)
if not exist ".preflight-venv\Scripts\python.exe" (
  echo Creating local preflight environment...
  py -3 -m venv ".preflight-venv" || goto failed
)
".preflight-venv\Scripts\python.exe" -c "import pandas, requests, openpyxl" >nul 2>nul
if errorlevel 1 (
  echo Installing required packages once...
  ".preflight-venv\Scripts\python.exe" -m pip install -r preflight-requirements.txt || goto failed
)
".preflight-venv\Scripts\python.exe" preflight_launcher.py || goto failed
exit /b 0
:failed
echo Preflight could not start. See the error above. No live changes were made.
pause
exit /b 1
