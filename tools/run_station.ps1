# Run the app against the station over Wi-Fi:  .\tools\run_station.ps1 192.168.68.112
# Asks for the station password (needed for the sensor test button) and does not store it.
param([Parameter(Mandatory = $true)][ipaddress]$Ip, [switch]$WatchOnly)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)
if (-not $WatchOnly -and -not $env:FCT_STATION_PASSWORD) {
    $secure = Read-Host 'Station password (Enter to only watch)' -AsSecureString
    $env:FCT_STATION_PASSWORD = (New-Object System.Net.NetworkCredential('', $secure)).Password
}
try {
    & .\.venv\Scripts\python.exe -m vision app --variant-dir variants/wlc_live --pcb "socket://${Ip}:3333"
} finally {
    Remove-Item Env:FCT_STATION_PASSWORD -ErrorAction SilentlyContinue
}
