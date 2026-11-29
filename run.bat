@echo off
cd /d "%~dp0"

rem The venv lives in a SHORT path: this project folder path is very long and
rem Windows (260-character limit) would break the torch installation.
set VENV=C:\arxiv-radar-venv
set PY=%VENV%\Scripts\python.exe

rem If the venv exists but is broken (no pip), recreate it from scratch
if exist "%PY%" (
  "%PY%" -m pip --version >nul 2>&1
  if errorlevel 1 (
    echo Virtual environment is broken, recreating it...
    rmdir /s /q "%VENV%"
  )
)
if not exist "%PY%" python -m venv "%VENV%"
"%PY%" -m pip --version >nul 2>&1
if errorlevel 1 "%PY%" -m ensurepip --upgrade

"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Installation failed, check the error above.
  pause
  exit /b 1
)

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
