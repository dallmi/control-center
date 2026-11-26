@echo off
REM Control Center scheduling probe (throwaway spike). See README.md.
REM   probe.cmd -BrightcoveDir "H:\...\brightcove_ori"   test task in 2 min, locks the session itself
REM   probe.cmd -Mode report     print the verdict
REM   probe.cmd -Mode night      end of day: a task every 30 min until 09:00, then close the window
REM   probe.cmd -Mode cleanup    remove everything the probe created
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0probe.ps1" %*
echo.
pause
