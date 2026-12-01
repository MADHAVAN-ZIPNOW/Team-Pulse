# Makes the Automation worker start by itself every time you sign in to Windows, and starts it now. Run once:
#   powershell -ExecutionPolicy Bypass -File worker\install_worker.ps1
# To remove it:  Unregister-ScheduledTask -TaskName "TeamPulse Automation Worker" -Confirm:$false
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command python -ErrorAction Stop).Source
$log = Join-Path $here "worker.log"
$cmd = "Set-Location '$here'; & '$py' -u worker.py *>> '$log'"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -Command `"$cmd`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
Register-ScheduledTask -TaskName "TeamPulse Automation Worker" -Action $action -Trigger $trigger -Settings $settings -Description "Runs the Team Pulse Automation worker (Claude builds PBIs, repos and PRs)." -Force | Out-Null
Start-ScheduledTask -TaskName "TeamPulse Automation Worker"
Write-Host "Worker installed. It starts by itself at every sign-in. Log: $log"
