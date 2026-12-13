[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Pi,
    [Parameter(Mandatory)][ValidatePattern('^rtx-laptop-[a-zA-Z0-9-]+$')][string]$Worker,
    [Parameter(Mandatory)][string]$EnrollmentKeyFile
)

$ErrorActionPreference = 'Stop'
$address = $null
if (-not [System.Net.IPAddress]::TryParse($Pi, [ref]$address) -or
    $address.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork -or
    $Pi -ne $address.ToString()) {
    throw 'Provide a numeric Tailnet IPv4 address.'
}
$octets = $address.GetAddressBytes()
if ($octets[0] -ne 100 -or $octets[1] -lt 64 -or $octets[1] -gt 127) {
    throw 'The Pi address must be within the Tailnet range.'
}
$key = (Get-Content -LiteralPath $EnrollmentKeyFile -Raw).Trim()
if ($key -cnotmatch '^[a-f0-9]{64}$') { throw 'Invalid EDGE enrollment key file.' }
$root = Join-Path $env:LOCALAPPDATA 'GHOST-RTX-Public'
New-Item -Path $root -ItemType Directory -Force | Out-Null
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls.exe $root /inheritance:r /grant:r "*${sid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE) { throw 'Failed to protect the worker directory.' }
foreach ($file in 'worker.py', 'GHOST-RTX.cmd') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $root
}
$venv = Join-Path $root '.venv'
$workerPython = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $workerPython)) {
    & python -m venv $venv
    if ($LASTEXITCODE) { throw 'Could not create the worker Python environment.' }
}
& $workerPython -m pip install 'torch==2.11.0' --index-url https://download.pytorch.org/whl/cu128
if ($LASTEXITCODE) { throw 'Could not install the CUDA PyTorch wheel.' }

@{ url = "http://${Pi}:8767"; worker = $Worker } | ConvertTo-Json |
    Set-Content -LiteralPath (Join-Path $root 'config.json') -Encoding UTF8
Set-Content -LiteralPath (Join-Path $root 'key.txt') -Value $key -Encoding Ascii
if (-not (Test-Path -LiteralPath (Join-Path $root 'mode.txt'))) {
    Set-Content -LiteralPath (Join-Path $root 'mode.txt') -Value pause -Encoding Ascii
}
& $workerPython (Join-Path $root 'worker.py') benchmark
if ($LASTEXITCODE) { throw 'CUDA qualification failed. The worker has not been started.' }
Write-Host "Open $(Join-Path $root 'GHOST-RTX.cmd') to select a power profile and start the worker."
