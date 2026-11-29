@echo off
rem Creates the daily task that runs fetch_now.py (even with the app closed).
rem Double-click it, or run:  install_daily_task.bat 08:30
cd /d "%~dp0"
set PY=C:\arxiv-radar-venv\Scripts\python.exe
if not exist "%PY%" (
  echo Run run.bat once first: it creates the Python environment this needs.
  pause
  exit /b 1
)
"%PY%" task_cli.py install %1
pause
