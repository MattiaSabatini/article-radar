@echo off
rem Stops starting Article Radar at sign-in, and stops the one running in the background now.
set STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup
if exist "%STARTUP%\Article Radar server.cmd" del "%STARTUP%\Article Radar server.cmd"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr "127.0.0.1:5000" ^| findstr LISTENING') do taskkill /PID %%p /F >nul
echo Article Radar no longer starts at sign-in, and the background one is stopped.
pause
