@echo off
rem Removes the daily task created by install_daily_task.bat or by the settings page.
cd /d "%~dp0"
set PY=C:\arxiv-radar-venv\Scripts\python.exe
if not exist "%PY%" (
  echo The Python environment was not found, nothing to do.
  pause
  exit /b 1
)
"%PY%" task_cli.py remove
pause
