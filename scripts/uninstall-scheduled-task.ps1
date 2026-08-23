[CmdletBinding()]
param(
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'
$TaskName = 'SolLuna Recovery'

if (-not $Apply) {
    Write-Output "PREVIEW ONLY: remove scheduled task '$TaskName'."
    Write-Output 'No scheduled task was changed. Re-run with -Apply to remove that exact task.'
    exit 0
}

$Existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $Existing) {
    Write-Output "Scheduled task '$TaskName' is not installed."
    exit 0
}

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Output "Removed scheduled task '$TaskName'. Runtime state was preserved."
