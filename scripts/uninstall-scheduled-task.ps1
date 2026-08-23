param([switch]$Apply)
if (-not $Apply) { Write-Output 'PREVIEW: remove exact task SolLuna Supervisor'; exit 0 }
schtasks.exe /Delete /TN 'SolLuna Supervisor' /F | Out-Host
