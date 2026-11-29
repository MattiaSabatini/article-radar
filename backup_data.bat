@echo off
rem Copies your seeds, votes and journal list from data\ into databackup\ (these are the files
rem you would need to get back to where you were). Keep that folder somewhere safe and private.
cd /d "%~dp0"
if not exist databackup mkdir databackup
for %%f in (seeds.csv feedback.csv journals.csv) do (
  if exist "data\%%f" copy /y "data\%%f" "databackup\%%f" >nul && echo saved %%f
)
echo.
echo Done. Copy the databackup folder to a cloud drive or a USB stick (see databackup\README.md).
pause