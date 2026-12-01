# Makes the Automation worker start by itself every time you sign in to Windows, keeps it alive, and starts it now. Run once:
#   powershell -ExecutionPolicy Bypass -File worker\install_worker.ps1
# To remove it:  Unregister-ScheduledTask -TaskName "TeamPulse Automation Worker" -Confirm:$false
#
# It runs with pythonw.exe: no console window at all, so closing a window or a Ctrl+C can never stop it (that is what stopped it before).
# Windows also tries to start it again every 5 minutes; while it is running that does nothing, and if it ever died it comes back by itself.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = (Get-Command python -ErrorAction Stop).Source
$pyw = Join-Path (Split-Path -Parent $python) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $python }          # no pythonw next to python: fall back to python
$action = New-ScheduledTaskAction -Execute $pyw -Argument "-u worker.py" -WorkingDirectory $here
$atLogOn = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$every5 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "TeamPulse Automation Worker" -Action $action -Trigger @($atLogOn, $every5) -Settings $settings -Description "Runs the Team Pulse Automation worker (Claude builds PBIs, repos and PRs)." -Force | Out-Null
Start-ScheduledTask -TaskName "TeamPulse Automation Worker"
Write-Host "Worker installed. It starts by itself at every sign-in and is restarted if it stops. Log: $(Join-Path $here 'worker.log')"
