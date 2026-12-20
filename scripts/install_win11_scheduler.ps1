# Windows 11 Task Scheduler Installer — Python Shadow Runner (08:35 - 15:30 IST Mon-Fri)
# Run manually in an elevated/normal PowerShell when you are ready to start shadow tracking.

param(
    [string]$TaskName = "NSE_Intraday_V24_Shadow_Runner",
    [string]$PythonExe = "C:\Users\USER FAZIL\AppData\Local\Python\pythoncore-3.14-64\python.exe",
    [string]$RepoDir = "C:\Users\USER FAZIL\.gemini\antigravity\scratch\nse-intraday-5x-v20"
)

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "-u `"$RepoDir\scripts\live_runner.py`" --mode shadow" `
    -WorkingDirectory $RepoDir

$Trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 8:35AM
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 7) -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 2)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Description "NSE v24.2 Python Shadow Runner (08:35-15:30 IST Mon-Fri)" -Force
Write-Host "Registered scheduled task: $TaskName"
