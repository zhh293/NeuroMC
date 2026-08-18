[CmdletBinding()]
param(
    [string]$MinecraftRoot = (Join-Path $env:APPDATA ".minecraft"),
    [string]$InstanceName = ""
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$libs = Join-Path $projectRoot "mod\build\libs"
$jar = Get-ChildItem -LiteralPath $libs -Filter "mcai-companion-*.jar" -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -notmatch "sources" } |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
if (-not $jar) {
    Write-Host "No built mod JAR was found. Run build-mod.bat first." -ForegroundColor Red
    exit 1
}

if (-not $InstanceName) {
    $pclIni = Join-Path $MinecraftRoot "PCL.ini"
    if (Test-Path -LiteralPath $pclIni) {
        $versionLine = Get-Content -LiteralPath $pclIni | Where-Object { $_ -like "Version:*" } | Select-Object -First 1
        if ($versionLine) {
            $InstanceName = $versionLine.Substring("Version:".Length).Trim()
        }
    }
}
if (-not $InstanceName) {
    $InstanceName = Read-Host "PCL instance folder name"
}

$instance = Join-Path (Join-Path $MinecraftRoot "versions") $InstanceName
$mods = Join-Path $instance "mods"
if (-not (Test-Path -LiteralPath $mods)) {
    Write-Host "Mods directory was not found: $mods" -ForegroundColor Red
    Write-Host "Choose the Fabric 1.21.1 instance, or pass -InstanceName explicitly." -ForegroundColor Yellow
    exit 1
}

$target = Join-Path $mods $jar.Name
if (Test-Path -LiteralPath $target) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $backup = "$target.$stamp.bak"
    Copy-Item -LiteralPath $target -Destination $backup
    Write-Host "Backed up existing mod to: $backup" -ForegroundColor Yellow
}
Copy-Item -LiteralPath $jar.FullName -Destination $target -Force
Write-Host "Installed: $target" -ForegroundColor Green
Write-Host "No game settings were changed. Start the sidecar with start-all.bat before entering a world." -ForegroundColor Cyan

