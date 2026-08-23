[CmdletBinding()]
param(
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'
$TaskName = 'SolLuna Recovery'
$RepositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$PythonPath = Join-Path $RepositoryRoot '.venv\Scripts\python.exe'
$Arguments = '-m solluna recover --all --once'

if (-not $Apply) {
    Write-Output 'PREVIEW ONLY: install scheduled task.'
    Write-Output "Task: $TaskName"
    Write-Output "Action: $PythonPath $Arguments"
    Write-Output 'Triggers: At logon and hourly'
    Write-Output 'Identity: Current user, limited token'
    Write-Output 'Settings: IgnoreNew; StartWhenAvailable; 3 retries at 5-minute intervals; execution limit 5 hours 30 minutes'
    Write-Output 'No scheduled task was changed. Re-run with -Apply to install.'
    exit 0
}

if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw "Installed SolLuna interpreter not found: $PythonPath"
}

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$Action = New-ScheduledTaskAction `
    -Execute $PythonPath `
    -Argument $Arguments `
    -WorkingDirectory $RepositoryRoot
$Triggers = @(
    (New-ScheduledTaskTrigger -AtLogOn -User $CurrentUser),
    (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours 1))
)
$Principal = New-ScheduledTaskPrincipal `
    -UserId $CurrentUser `
    -LogonType Interactive `
    -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 5) `
    -ExecutionTimeLimit (New-TimeSpan -Hours 5 -Minutes 30)
$Task = New-ScheduledTask `
    -Action $Action `
    -Trigger $Triggers `
    -Principal $Principal `
    -Settings $Settings `
    -Description 'Recovers interrupted SolLuna projects; paused and complete projects make no model call.'

Register-ScheduledTask -TaskName $TaskName -InputObject $Task -Force | Out-Null
Write-Output "Installed scheduled task '$TaskName'."
