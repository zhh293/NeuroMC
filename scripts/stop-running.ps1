[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$processes = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^python(w)?\.exe$' -and
    $_.CommandLine -match '(?:^|\s)-m\s+mcai_companion(?:\.console)?(?:\s|$)'
}

foreach ($process in $processes) {
    Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
    Write-Host "Stopped old MCAI process $($process.ProcessId)."
}
