# Build the portable CodeChat.exe (no installer) for Windows.
# Run from the repo root:  powershell -ExecutionPolicy Bypass -File build-exe.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$python = Join-Path $root "venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

& $python -m pip install pyinstaller pywebview | Out-Null
& $python -m PyInstaller --noconfirm --clean CodeChat.spec
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Copy-Item "dist\CodeChat.exe" "CodeChat.exe" -Force
Write-Host ""
Write-Host "Built CodeChat.exe -> $root\CodeChat.exe"
Write-Host "Copy CodeChat.exe to any folder and double-click it. It opens its own Windows program window."
Write-Host "No installer is required. Chat history and uploads are stored next to the exe."
