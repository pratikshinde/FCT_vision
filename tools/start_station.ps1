# One command for a test session:  .\tools\start_station.ps1
# Finds the ESP32 station, aligns the camera if the board moved, checks the station password and
# starts the app. The app then recognises the board and starts the sensor test by itself.
param([ipaddress]$Ip)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)
$python = '.\.venv\Scripts\python.exe'

if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host 'The app is already running. Press Ctrl+C in its window, then run this again.' -ForegroundColor Red
    return
}

function Test-Station([string]$address) {
    $info = curl.exe -s -m 4 "http://$address/info"
    return "$info" -like '*"firmware"*'
}

# ---- 1. find the station -------------------------------------------------------------------
$cache = 'recordings\station_ip.txt'
$station = $null
if ($Ip) { $station = "$Ip" }
elseif ((Test-Path $cache) -and (Test-Station (Get-Content $cache -TotalCount 1))) { $station = Get-Content $cache -TotalCount 1 }
else {
    Write-Host 'Station: searching your network...'
    $prefixes = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } |
        ForEach-Object { $_.IPv4Address.IPAddress -replace '\.\d+$', '' }
    foreach ($prefix in $prefixes) {
        $tries = 1..254 | ForEach-Object {
            $client = New-Object System.Net.Sockets.TcpClient
            [pscustomobject]@{ ip = "$prefix.$_"; client = $client; task = $client.ConnectAsync("$prefix.$_", 3333) }
        }
        Start-Sleep -Seconds 5
        $open = @($tries | Where-Object { $_.client.Connected } | ForEach-Object { $_.ip })
        $tries | ForEach-Object { $_.client.Close() }
        $station = $open | Where-Object { Test-Station $_ } | Select-Object -First 1
        if ($station) { break }
    }
}
if (-not $station -or -not (Test-Station $station)) {
    Write-Host 'Station not found. Is the ESP32 powered and on the same Wi-Fi as this laptop?' -ForegroundColor Red
    return
}
New-Item -ItemType Directory -Force recordings | Out-Null
Set-Content -Path $cache -Value $station -Encoding ascii
Write-Host "Station: $station"

# ---- 2. camera -----------------------------------------------------------------------------
& $python tools\preflight.py variants/wlc_live
if ($LASTEXITCODE -ne 0) { return }

# ---- 3. password (checked with an empty update request, which changes nothing) -------------
$password = $null
foreach ($attempt in 1..3) {
    $secure = Read-Host 'Station password' -AsSecureString
    $typed = (New-Object System.Net.NetworkCredential('', $secure)).Password.Trim()
    $code = curl.exe -s -m 8 -o NUL -w '%{http_code}' -X POST -H "X-OTA-Password: $typed" -H 'Content-Length: 0' "http://$station/update"
    if ($code -eq '400') { $password = $typed; break }
    Write-Host 'That password was not accepted.' -ForegroundColor Red
}
if (-not $password) { return }

# ---- 4. the app ----------------------------------------------------------------------------
$env:FCT_STATION_PASSWORD = $password
try {
    & $python -m vision app --variant-dir variants/wlc_live --pcb "socket://${station}:3333"
} finally {
    Remove-Item Env:FCT_STATION_PASSWORD -ErrorAction SilentlyContinue
}
