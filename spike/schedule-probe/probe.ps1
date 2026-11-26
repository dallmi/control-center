<#
Control Center - scheduling probe (throwaway spike).

Answers four questions on the work machine, without admin rights:
  1. May this user create scheduled tasks at all?
  2. Does a task run while the screen is locked?
  3. May a task wake the machine from sleep?
  4. From inside a task: is Python found, is OneDrive reachable,
     does the Brightcove API answer through the proxy?

Usage (or double-click probe.cmd, which runs "start"):
  probe.cmd                          # register a task 2 min from now, then lock the screen
  probe.cmd -Mode wake               # register a wake task for 06:30 tomorrow, then SLEEP the PC
  probe.cmd -Mode report             # print the verdict and write report.txt
  probe.cmd -Mode cleanup            # remove all probe tasks and the probe folder

Optional:
  -BrightcoveDir "C:\...\Brightcove"   folder that holds secrets.json; enables the
                                       proxy test with the real pipeline proxy settings
  -Python "C:\...\python.exe"          interpreter to test (default: CPLAN_PYTHON, then py, then python)
  -DelayMinutes 2                      start mode: minutes until the task fires
  -WakeAt 06:30                        wake mode: time tomorrow

Nothing secret is printed or stored: the proxy test records only an HTTP status code.
#>
param(
    [ValidateSet('start', 'wake', 'report', 'cleanup', 'worker')]
    [string]$Mode = 'start',
    [int]$DelayMinutes = 2,
    [string]$WakeAt = '06:30',
    [string]$BrightcoveDir = '',
    [string]$Python = '',
    [string]$Label = ''
)

# Continue, not Stop: under Stop, Windows PowerShell 5.1 turns any stderr line of a
# native command (schtasks, powercfg) into a terminating error. Cmdlets that must
# throw get -ErrorAction Stop explicitly.
$ErrorActionPreference = 'Continue'
$Home_ = Join-Path $env:LOCALAPPDATA 'ControlCenterProbe'
$Worker = Join-Path $Home_ 'probe.ps1'
$ConfigFile = Join-Path $Home_ 'config.json'
$RegisterFile = Join-Path $Home_ 'register.json'
$TaskPrefix = 'CC-Probe-'
$ApiUrl = 'https://cms.api.brightcove.com/v1/accounts'

function Write-Json($obj, $path) {
    $obj | ConvertTo-Json -Depth 6 | Set-Content -Path $path -Encoding UTF8
}

function Read-Json($path) {
    if (Test-Path $path) { return (Get-Content -Raw -Path $path | ConvertFrom-Json) }
    return $null
}

function Ensure-Home {
    if (-not (Test-Path $Home_)) { New-Item -ItemType Directory -Path $Home_ | Out-Null }
    # The task runs a copy, so it does not depend on where this file was saved.
    if ($PSCommandPath -ne $Worker) { Copy-Item -Path $PSCommandPath -Destination $Worker -Force }
    $cfg = Read-Json $ConfigFile
    if (-not $cfg) { $cfg = [pscustomobject]@{ BrightcoveDir = ''; Python = '' } }
    if ($BrightcoveDir) { $cfg.BrightcoveDir = $BrightcoveDir }
    if ($Python) { $cfg.Python = $Python }
    Write-Json $cfg $ConfigFile
}

function Add-Registration($entry) {
    $list = @()
    $old = Read-Json $RegisterFile
    if ($old) { $list = @($old) }
    $list += $entry
    Write-Json $list $RegisterFile
}

# ---------------------------------------------------------------- registering

function Register-Probe([string]$name, [datetime]$at, [bool]$wake) {
    $ps = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arg = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Worker`" -Mode worker -Label $name"
    $entry = [ordered]@{
        name = $name; scheduled_for = $at.ToString('s'); wake = $wake
        method = $null; ok = $false; errors = @()
    }
    try {
        $action = New-ScheduledTaskAction -Execute $ps -Argument $arg -ErrorAction Stop
        $trigger = New-ScheduledTaskTrigger -Once -At $at -ErrorAction Stop
        $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
        $settings.WakeToRun = $wake
        $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
            -LogonType Interactive -RunLevel Limited -ErrorAction Stop
        Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger `
            -Settings $settings -Principal $principal -Force -ErrorAction Stop | Out-Null
        $entry.method = 'Register-ScheduledTask'
        $entry.ok = $true
    } catch {
        $entry.errors += "Register-ScheduledTask: $($_.Exception.Message)"
        if (-not $wake) {
            # Fallback: plain schtasks, today only, no wake support. The action is a
            # one-line .cmd, because Windows PowerShell 5.1 mangles quotes nested
            # inside a native-command argument.
            $runner = Join-Path $Home_ "run-$name.cmd"
            "@powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"%~dp0probe.ps1`" -Mode worker -Label $name" |
                Set-Content -Path $runner -Encoding ASCII
            $st = $at.ToString('HH:mm')
            $out = & schtasks.exe /Create /TN $name /TR $runner /SC ONCE /ST $st /IT /F 2>&1
            if ($LASTEXITCODE -eq 0) {
                $entry.method = 'schtasks'
                $entry.ok = $true
            } else {
                $entry.errors += "schtasks: $($out -join ' ')"
            }
        }
    }
    Add-Registration ([pscustomobject]$entry)
    return [pscustomobject]$entry
}

# ---------------------------------------------------------------- the checks

function Resolve-Python($cfg) {
    $candidates = @()
    if ($cfg -and $cfg.Python) { $candidates += $cfg.Python }
    if ($env:CPLAN_PYTHON) { $candidates += $env:CPLAN_PYTHON }
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    foreach ($n in @('py', 'python')) {
        $cmd = Get-Command $n -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    return $null
}

function Test-Python($py) {
    if (-not $py) { return [ordered]@{ found = $false } }
    try {
        $v = & $py --version 2>&1
        return [ordered]@{ found = $true; version = ($v -join ' ').Trim() }
    } catch {
        return [ordered]@{ found = $true; error = $_.Exception.Message }
    }
}

function Test-OneDrive {
    $r = [ordered]@{
        env_set = [bool]$env:OneDrive
        client_running = [bool](Get-Process -Name OneDrive -ErrorAction SilentlyContinue)
        cplan_input_found = $false; csv_local = 0; csv_cloud_only = 0
    }
    $roots = @($env:OneDriveCommercial, $env:OneDrive) | Where-Object { $_ }
    foreach ($root in $roots) {
        $dir = Join-Path $root 'Projekte\CPLAN\Input'
        if (Test-Path $dir) {
            $r.cplan_input_found = $true
            foreach ($f in Get-ChildItem -Path $dir -Filter *.csv -File -ErrorAction SilentlyContinue) {
                # 0x400000 RECALL_ON_DATA_ACCESS / 0x1000 OFFLINE = cloud-only placeholder
                $a = [int]$f.Attributes
                if (($a -band 0x400000) -or ($a -band 0x1000)) { $r.csv_cloud_only++ } else { $r.csv_local++ }
            }
            break
        }
    }
    return $r
}

function Test-SystemProxy {
    # Any HTTP answer (401 without a token) proves the API was reached.
    try {
        $proxy = [System.Net.WebRequest]::GetSystemWebProxy()
        $proxy.Credentials = [System.Net.CredentialCache]::DefaultNetworkCredentials
        [System.Net.WebRequest]::DefaultWebProxy = $proxy
        $resp = Invoke-WebRequest -Uri $ApiUrl -UseBasicParsing -UseDefaultCredentials -TimeoutSec 20 -ErrorAction Stop
        return [ordered]@{ reached = $true; status = [int]$resp.StatusCode }
    } catch [System.Net.WebException] {
        $resp = $_.Exception.Response
        if ($resp) { return [ordered]@{ reached = $true; status = [int]$resp.StatusCode } }
        return [ordered]@{ reached = $false; error = $_.Exception.Status.ToString() }
    } catch {
        # PowerShell 7 raises HttpResponseException instead of WebException.
        $resp = $_.Exception.Response
        if ($resp -and $resp.StatusCode) { return [ordered]@{ reached = $true; status = [int]$resp.StatusCode } }
        return [ordered]@{ reached = $false; error = $_.Exception.GetType().Name }
    }
}

function Test-PipelineProxy($py, $cfg) {
    if (-not $cfg -or -not $cfg.BrightcoveDir) { return [ordered]@{ skipped = 'no -BrightcoveDir given' } }
    if (-not $py) { return [ordered]@{ skipped = 'no python' } }
    $secrets = Join-Path $cfg.BrightcoveDir 'secrets.json'
    if (-not (Test-Path $secrets)) { return [ordered]@{ skipped = 'secrets.json not found in -BrightcoveDir' } }
    $script = Join-Path $Home_ 'proxy_check.py'
    @'
import json, sys
try:
    import requests
except ImportError:
    print("NO_REQUESTS"); sys.exit(0)
with open(sys.argv[1], encoding="utf-8") as f:
    proxies = json.load(f).get("proxies") or None
try:
    r = requests.get(sys.argv[2], proxies=proxies, timeout=20)
    print("STATUS %d" % r.status_code)
except Exception as e:
    print("ERROR %s" % type(e).__name__)
'@ | Set-Content -Path $script -Encoding ASCII
    $out = (& $py -I $script $secrets $ApiUrl 2>&1) -join ' '
    if ($out -match 'STATUS (\d+)') { return [ordered]@{ reached = $true; status = [int]$Matches[1] } }
    return [ordered]@{ reached = $false; detail = $out.Trim() }
}

function Run-Checks([string]$label) {
    $cfg = Read-Json $ConfigFile
    $reg = @(Read-Json $RegisterFile) | Where-Object { $_ -and $_.name -eq $label } | Select-Object -Last 1
    $py = Resolve-Python $cfg
    $result = [ordered]@{
        label = $label
        ran_at = (Get-Date).ToString('s')
        scheduled_for = $(if ($reg) { $reg.scheduled_for } else { $null })
        screen_locked = [bool](Get-Process -Name LogonUI -ErrorAction SilentlyContinue)
        python = Test-Python $py
        onedrive = Test-OneDrive
        system_proxy = Test-SystemProxy
        pipeline_proxy = Test-PipelineProxy $py $cfg
        last_wake = $null
    }
    try { $result.last_wake = ((& powercfg.exe /lastwake 2>&1) -join ' ').Trim() } catch { }
    Write-Json $result (Join-Path $Home_ "result-$label.json")
    return $result
}

# ---------------------------------------------------------------- report

function Verdict([string]$q, [string]$state, [string]$note) {
    $line = '{0,-6} {1}' -f $state, $q
    if ($note) { $line += "`r`n       $note" }
    return $line
}

function Make-Report {
    $lines = @()
    $lines += "Control Center scheduling probe - $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    $lines += "PowerShell $($PSVersionTable.PSVersion)  |  Windows $([Environment]::OSVersion.Version)"
    $lines += ''
    $regs = @(Read-Json $RegisterFile) | Where-Object { $_ }

    # 1. may create tasks
    $okReg = @($regs | Where-Object { $_.ok })
    if ($okReg.Count -gt 0) {
        $lines += Verdict '1. Create scheduled tasks without admin' 'PASS' ("via " + (($okReg | ForEach-Object { $_.method } | Sort-Object -Unique) -join ', '))
    } elseif ($regs.Count -gt 0) {
        $lines += Verdict '1. Create scheduled tasks without admin' 'FAIL' (($regs | ForEach-Object { $_.errors }) -join ' | ')
    } else {
        $lines += Verdict '1. Create scheduled tasks without admin' 'OPEN' 'run "probe.cmd" first'
    }

    # 2. runs while locked
    $now = @($regs | Where-Object { -not $_.wake -and $_.ok }) | Select-Object -Last 1
    if ($now) {
        $r = Read-Json (Join-Path $Home_ "result-$($now.name).json")
        if (-not $r) { $lines += Verdict '2. Task runs while screen is locked' 'FAIL' 'task was registered but never ran' }
        elseif ($r.screen_locked) { $lines += Verdict '2. Task runs while screen is locked' 'PASS' "ran $($r.ran_at), screen locked" }
        else { $lines += Verdict '2. Task runs while screen is locked' 'OPEN' 'task ran, but the screen was not locked - repeat and press Win+L' }
    } else {
        $lines += Verdict '2. Task runs while screen is locked' 'OPEN' 'no start-mode task registered'
    }

    # 3. wakes from sleep
    $wk = @($regs | Where-Object { $_.wake }) | Select-Object -Last 1
    if (-not $wk) {
        $lines += Verdict '3. Task wakes the PC from sleep' 'OPEN' 'run "probe.cmd -Mode wake" at the end of the day'
    } elseif (-not $wk.ok) {
        $lines += Verdict '3. Task wakes the PC from sleep' 'FAIL' (($wk.errors) -join ' | ')
    } else {
        $r = Read-Json (Join-Path $Home_ "result-$($wk.name).json")
        if (-not $r) {
            $lines += Verdict '3. Task wakes the PC from sleep' 'OPEN' "not run yet (due $($wk.scheduled_for))"
        } else {
            $late = ([datetime]$r.ran_at - [datetime]$wk.scheduled_for).TotalMinutes
            if ($late -le 5) { $lines += Verdict '3. Task wakes the PC from sleep' 'PASS' "ran $($r.ran_at), on time" }
            else { $lines += Verdict '3. Task wakes the PC from sleep' 'FAIL' ("ran {0:N0} min late ({1}) - caught up after wake/login, did not wake the PC" -f $late, $r.ran_at) }
            $lines += "       powercfg /lastwake: $($r.last_wake)"
        }
    }

    # 4. environment inside a task vs. interactive
    $lines += ''
    $lines += '4. Environment (interactive = double-clicked, task = run by the scheduler)'
    $files = Get-ChildItem -Path $Home_ -Filter 'result-*.json' -ErrorAction SilentlyContinue | Sort-Object Name
    foreach ($f in $files) {
        $r = Read-Json $f.FullName
        $py = if ($r.python.found) { $r.python.version } else { 'NOT FOUND' }
        $od = "client={0} cplan_input={1} csv local/cloud-only={2}/{3}" -f $r.onedrive.client_running, $r.onedrive.cplan_input_found, $r.onedrive.csv_local, $r.onedrive.csv_cloud_only
        $sp = if ($r.system_proxy.reached) { "reached (HTTP $($r.system_proxy.status))" } else { "NOT reached ($($r.system_proxy.error))" }
        $pp = if ($r.pipeline_proxy.skipped) { "skipped ($($r.pipeline_proxy.skipped))" } elseif ($r.pipeline_proxy.reached) { "reached (HTTP $($r.pipeline_proxy.status))" } else { "NOT reached ($($r.pipeline_proxy.detail))" }
        $lines += "   [$($r.label)] at $($r.ran_at)"
        $lines += "       python:          $py"
        $lines += "       onedrive:        $od"
        $lines += "       api, sys proxy:  $sp"
        $lines += "       api, pipeline:   $pp"
    }
    if (-not $files) { $lines += '   no results yet' }

    $text = $lines -join "`r`n"
    $out = Join-Path $Home_ 'report.txt'
    Set-Content -Path $out -Value $text -Encoding UTF8
    Write-Host $text
    Write-Host ''
    Write-Host "Saved to $out - paste its content back into the chat." -ForegroundColor Cyan
}

# ---------------------------------------------------------------- main

switch ($Mode) {
    'worker' {
        Run-Checks $Label | Out-Null
    }
    'start' {
        Ensure-Home
        Write-Host 'Baseline check (interactive)...' -ForegroundColor Cyan
        Run-Checks 'interactive' | Out-Null
        $at = (Get-Date).AddMinutes($DelayMinutes)
        $at = $at.AddSeconds(-$at.Second)
        $name = $TaskPrefix + 'locked-' + $at.ToString('HHmm')
        $e = Register-Probe $name $at $false
        if (-not $e.ok) {
            Write-Host 'Could not create a scheduled task:' -ForegroundColor Red
            $e.errors | ForEach-Object { Write-Host "  $_" }
            Make-Report
            break
        }
        Write-Host ''
        Write-Host ("Task '{0}' fires at {1:HH:mm} (via {2})." -f $name, $at, $e.method) -ForegroundColor Green
        Write-Host ("NOW: press Win+L to lock the screen. Unlock after {0} minutes." -f ($DelayMinutes + 2)) -ForegroundColor Yellow
        Write-Host 'Then run:  probe.cmd -Mode report'
    }
    'wake' {
        Ensure-Home
        $t = [datetime]::ParseExact($WakeAt, 'HH:mm', $null)
        $at = (Get-Date).Date.AddDays(1).Add($t.TimeOfDay)
        $name = $TaskPrefix + 'wake-' + $at.ToString('MMdd-HHmm')
        $e = Register-Probe $name $at $true
        if (-not $e.ok) {
            Write-Host 'Could not create the wake task:' -ForegroundColor Red
            $e.errors | ForEach-Object { Write-Host "  $_" }
            break
        }
        Write-Host ("Wake task '{0}' set for {1:ddd HH:mm}." -f $name, $at) -ForegroundColor Green
        try {
            $q = (& powercfg.exe /query SCHEME_CURRENT SUB_SLEEP RTCWAKE 2>&1) -join ' '
            if ($q -match 'Current AC Power Setting Index:\s*0x0*(\w+)') { Write-Host "Wake timers (AC) index: $($Matches[1])  (0 = disabled, 1 = enabled, 2 = important only)" }
        } catch { }
        Write-Host 'NOW: put the PC to SLEEP (Start > Power > Sleep). Do not shut down, do not sign out.' -ForegroundColor Yellow
        Write-Host 'Tomorrow after logging in, run:  probe.cmd -Mode report'
    }
    'report' {
        if (-not (Test-Path $Home_)) { Write-Host 'Nothing to report - run probe.cmd first.'; break }
        Make-Report
    }
    'cleanup' {
        $regs = @(Read-Json $RegisterFile) | Where-Object { $_ }
        foreach ($r in $regs) {
            & schtasks.exe /Delete /TN $r.name /F 2>&1 | Out-Null
        }
        if (Test-Path $Home_) { Remove-Item -Path $Home_ -Recurse -Force }
        Write-Host "Removed $($regs.Count) probe task(s) and $Home_."
    }
}
