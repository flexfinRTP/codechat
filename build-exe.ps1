# Build the portable CodeChat.exe (no installer) for Windows.
# Run from the repo root:  powershell -ExecutionPolicy Bypass -File build-exe.ps1
# Local-only freeze:      powershell -ExecutionPolicy Bypass -File build-exe.ps1 -LocalOnly
param(
    [switch]$LocalOnly,
    [string]$DistPath = "",
    [string]$WorkPath = "",
    [switch]$SkipCopy
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$python = Join-Path $root "venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

& $python -m pip install -r requirements.txt pyinstaller pywebview | Out-Null
if (-not $LocalOnly) {
    & $python -m pip install -r requirements-connected.txt | Out-Null
}

$marker = Join-Path $root "local_only.marker"
$createdMarker = $false
if ($LocalOnly) {
    $env:CODECHAT_LOCAL_ONLY = "1"
    if (-not (Test-Path $marker)) {
        Set-Content -Path $marker -Value "local_only" -Encoding ascii
        $createdMarker = $true
    }
} else {
    Remove-Item Env:CODECHAT_LOCAL_ONLY -ErrorAction SilentlyContinue
}

$pyiArgs = @("-m", "PyInstaller", "--noconfirm", "--clean", "CodeChat.spec")
if ($DistPath) { $pyiArgs += @("--distpath", $DistPath) }
if ($WorkPath) { $pyiArgs += @("--workpath", $WorkPath) }

try {
    & $python @pyiArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    if ($createdMarker) { Remove-Item $marker -Force -ErrorAction SilentlyContinue }
}

$built = if ($DistPath) { Join-Path $DistPath "CodeChat.exe" } else { Join-Path $root "dist\CodeChat.exe" }
if (-not $SkipCopy -and -not $DistPath) {
    Copy-Item $built (Join-Path $root "CodeChat.exe") -Force
}

Write-Host ""
Write-Host "Built CodeChat.exe -> $built"
if ($LocalOnly) {
    Write-Host "Local-only build: first run writes install.json with local_only true."
}
Write-Host "Copy CodeChat.exe to any folder and double-click it. It opens its own Windows program window."
Write-Host "No installer is required. Chat history and uploads are stored next to the exe."
