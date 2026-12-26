@echo off
rem Manual CSV export only. See Settings for verified weekly ZIP backups and restore.
cd /d "%~dp0"
set "PY=C:\arxiv-radar-venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" csv_export.py
if errorlevel 1 (
  echo CSV export failed. Check the messages above.
  pause
  exit /b 1
)
echo CSV files exported to databackup\ on this computer.
pause
