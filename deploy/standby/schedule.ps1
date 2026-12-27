$ErrorActionPreference='Stop'
$root=Join-Path $env:LOCALAPPDATA 'BankrotAI\Standby'
New-Item $root -ItemType Directory -Force | Out-Null
Copy-Item -Path "$PSScriptRoot\sync.py","$PSScriptRoot\snapshot.py","$PSScriptRoot\activate.sh" -Destination $root
$python=(Get-Command python.exe).Source
$action=New-ScheduledTaskAction -Execute $python -Argument '-u sync.py' -WorkingDirectory $root
$when=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours 2)
$opts=New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 50) -MultipleInstances IgnoreNew -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'BankrotAI-StandbySnapshot' -Action $action -Trigger $when -Settings $opts -Description 'Refresh read-only REG.RU snapshot from the active BankrotAI API' -Force
