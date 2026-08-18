[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    Write-Host "Python 3.11+ was not found. Install Python and enable Add Python to PATH." -ForegroundColor Red
    exit 1
}

$versionText = & $python.Source -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ([version]$versionText -lt [version]"3.11") {
    Write-Host "Python $versionText is too old. Python 3.11+ is required." -ForegroundColor Red
    exit 1
}

$envExample = Join-Path $projectRoot ".env.example"
$envFile = Join-Path $projectRoot ".env"
if (-not (Test-Path -LiteralPath $envFile)) {
    Copy-Item -LiteralPath $envExample -Destination $envFile
    Write-Host "Created .env. Offline mock mode works without an API key." -ForegroundColor Green
}

$dataDir = Join-Path $projectRoot "data"
New-Item -ItemType Directory -Path $dataDir -Force | Out-Null

Push-Location (Join-Path $projectRoot "service")
try {
    & $python.Source -B -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw "Self-check failed" }
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "Setup complete. Run start-all.bat and type in the console." -ForegroundColor Cyan
