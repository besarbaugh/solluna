param([switch]$Apply)
$ErrorActionPreference = 'Stop'
$name = 'SolLuna Supervisor'
$python = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe' | Resolve-Path
$action = "`"$python`" -m solluna cycle --all --once"
if (-not $Apply) { Write-Output "PREVIEW: $name`nACTION: $action`nTRIGGERS: AtLogOn, hourly`nSETTINGS: IgnoreNew, retries=3x5m, limit=5h30"; exit 0 }
schtasks.exe /Create /TN $name /TR $action /SC HOURLY /F | Out-Host
