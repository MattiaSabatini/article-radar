@echo off
setlocal
cd /d "%~dp0" || exit /b 1

rem The venv lives in a SHORT path: this project folder path is very long and
rem Windows (260-character limit) would break the torch installation.
set "VENV=C:\arxiv-radar-venv"
set "PY=%VENV%\Scripts\python.exe"

rem Repair an unusable interpreter in place, keeping installed packages.
if not exist "%PY%" goto create
"%PY%" -c "import sys; sys.exit(sys.prefix == sys.base_prefix)" >nul 2>&1
if not errorlevel 1 goto dependencies

:create
echo Preparing the Python environment in %VENV% ...
python -m venv "%VENV%" || goto failed

:dependencies
"%PY%" env_setup.py || goto failed

rem The app quits by itself when you close its browser window. In that case (exit code 0) this
rem window closes too; if the app stopped with an error, the window stays open so you can read it.
"%PY%" app.py
if errorlevel 1 (
  echo.
  echo The app stopped with an error, see the message above.
  pause
  exit /b 1
)
exit /b 0

:failed
echo.
echo Installation failed. Check the error above.
pause
exit /b 1
