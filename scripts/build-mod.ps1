[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$modDir = Join-Path $projectRoot "mod"
$gradleVersion = "8.14.3"
$gradleSha256 = "bd71102213493060956ec229d946beee57158dbd89d0e62b91bca0fa2c5f3531"
$bootstrapDir = Join-Path $modDir ".gradle-bootstrap"
$gradleHome = Join-Path $bootstrapDir "gradle-$gradleVersion"
$gradleExecutable = Join-Path $gradleHome "bin\gradle.bat"
$workspaceGradleHome = Join-Path $modDir ".gradle-user"
$workspaceTemp = Join-Path $modDir ".runtime-temp"
New-Item -ItemType Directory -Path $workspaceGradleHome, $workspaceTemp -Force | Out-Null
$env:GRADLE_USER_HOME = $workspaceGradleHome
$env:TEMP = $workspaceTemp
$env:TMP = $workspaceTemp
$env:GRADLE_OPTS = "-Djava.io.tmpdir=$workspaceTemp"

$pclJavaHomes = @()
$pclConfig = Join-Path $env:APPDATA "PCL\config.json"
if (Test-Path -LiteralPath $pclConfig) {
    try {
        $pcl = Get-Content -Raw -Encoding UTF8 -LiteralPath $pclConfig | ConvertFrom-Json
        $pclJavaHomes = @($pcl.JavaList | Where-Object { $_.Version.Major -eq 21 } | ForEach-Object {
            Split-Path -Parent $_.Folder.TrimEnd("\")
        })
    } catch {
        Write-Host "PCL Java configuration could not be parsed; trying common paths." -ForegroundColor Yellow
    }
}
$candidates = @(
    $env:JAVA_HOME
) + $pclJavaHomes + @(
    (Join-Path $env:USERPROFILE ".jdks\ms-21.0.7"),
    "C:\Program Files\Microsoft\jdk-21"
)
$candidates = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath (Join-Path $_ "bin\java.exe")) } | Select-Object -Unique

$javaHome = $null
foreach ($candidate in $candidates) {
    $javaExecutable = Join-Path $candidate "bin\java.exe"
    $productVersion = (Get-Item -LiteralPath $javaExecutable).VersionInfo.ProductVersion
    if ($productVersion -match "^21\.") {
        $javaHome = $candidate
        break
    }
}

if (-not $javaHome) {
    Write-Host "Java 21 JDK was not found. Install Microsoft OpenJDK 21 and try again." -ForegroundColor Red
    exit 1
}

$env:JAVA_HOME = $javaHome
$env:Path = (Join-Path $javaHome "bin") + ";" + $env:Path
Write-Host "Using Java: $javaHome" -ForegroundColor Cyan

if (-not (Test-Path -LiteralPath $gradleExecutable)) {
    New-Item -ItemType Directory -Path $bootstrapDir -Force | Out-Null
    $archive = Join-Path $bootstrapDir "gradle-$gradleVersion-bin.zip"
    if (-not (Test-Path -LiteralPath $archive)) {
        Write-Host "Downloading Gradle $gradleVersion with Windows TLS..." -ForegroundColor Cyan
        Invoke-WebRequest -UseBasicParsing `
            -Uri "https://services.gradle.org/distributions/gradle-$gradleVersion-bin.zip" `
            -OutFile $archive
    }
    $actualHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -ne $gradleSha256) {
        throw "Gradle archive checksum mismatch. Delete $archive and try again."
    }
    Write-Host "Extracting Gradle..." -ForegroundColor Cyan
    Expand-Archive -LiteralPath $archive -DestinationPath $bootstrapDir -Force
}

Push-Location $modDir
try {
    & $gradleExecutable clean build --stacktrace
    if ($LASTEXITCODE -ne 0) { throw "Mod build failed" }
} finally {
    Pop-Location
}

$jar = Get-ChildItem -LiteralPath (Join-Path $modDir "build\libs") -Filter "mcai-companion-*.jar" |
    Where-Object { $_.Name -notmatch "sources" } |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
Write-Host "Build succeeded: $($jar.FullName)" -ForegroundColor Green
