@echo off
rem For the phone: keeps Article Radar running in the background from when you sign in to Windows
rem (an icon next to the clock, no window, it does not quit when you close the browser). No administrator
rem rights needed. The same as Settings > Phone. remove_server_autostart.bat undoes it.
cd /d "%~dp0"
set PYW=C:\arxiv-radar-venv\Scripts\pythonw.exe
if not exist "%PYW%" (
  echo Run run.bat once first: it creates the Python environment this needs.
  pause
  exit /b 1
)
set STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup
> "%STARTUP%\Article Radar server.cmd" (
  echo @echo off
  echo cd /d "%~dp0"
  echo start "" "%PYW%" app.py --server
)
start "" "%PYW%" app.py --server
echo Article Radar now starts by itself when you sign in, and it is running now in the background.
echo Open it on this PC with run.bat as usual; on the phone see README, "On the phone".
pause
