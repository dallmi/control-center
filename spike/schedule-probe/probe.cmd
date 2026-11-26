@echo off
REM Control Center scheduling probe (throwaway spike). See README.md.
REM   probe.cmd                  register a test task 2 min from now, then lock the screen
REM   probe.cmd -Mode wake       register a wake task for 06:30 tomorrow, then sleep the PC
REM   probe.cmd -Mode report     print the verdict
REM   probe.cmd -Mode cleanup    remove everything the probe created
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0probe.ps1" %*
echo.
pause
