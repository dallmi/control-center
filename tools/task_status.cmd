@echo off
rem Show every CC-* task in Windows Task Scheduler: last run, its result code,
rem next run and state. Read-only - nothing is changed.
rem Usage: double-click, or run "task_status.cmd" in a command prompt.
rem Result codes: 0x0 = finished OK, 0x41301 = running now,
rem 0x41303 = has not run yet, anything else = the run failed.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ScheduledTask -TaskName 'CC-*' | Sort-Object TaskName | ForEach-Object { $i = $_ | Get-ScheduledTaskInfo; '{0,-26} last {1:dd.MM. HH:mm}  result 0x{2:X}  next {3:dd.MM. HH:mm}  {4}' -f $_.TaskName, $i.LastRunTime, $i.LastTaskResult, $i.NextRunTime, $_.State }"
echo.
pause
