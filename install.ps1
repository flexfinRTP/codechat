# Install CodeChat from this folder.
# Examples:
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -LocalOnly
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -Connected
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -LocalOnly -Offline -Wheelhouse .\wheelhouse
param(
    [switch]$LocalOnly,
    [switch]$Connected,
    [switch]$Offline,
    [string]$Wheelhouse = "",
    [string]$FromBundle = "",
    [string]$Prefix = "",
    [string]$Model = "",
    [string]$Mmproj = "",
    [string]$ModelId = "ornith-uncensored",
    [string]$LlamaDir = "",
    [switch]$NonInteractive
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$python = Join-Path $root "venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

$argsList = @((Join-Path $root "install.py"))
if ($LocalOnly) { $argsList += "--local-only" }
if ($Connected) { $argsList += "--connected" }
if ($Offline) { $argsList += "--offline" }
if ($Wheelhouse) { $argsList += @("--wheelhouse", $Wheelhouse) }
if ($FromBundle) { $argsList += @("--from-bundle", $FromBundle) }
if ($Prefix) { $argsList += @("--prefix", $Prefix) }
if ($Model) { $argsList += @("--model", $Model) }
if ($Mmproj) { $argsList += @("--mmproj", $Mmproj) }
if ($ModelId) { $argsList += @("--model-id", $ModelId) }
if ($LlamaDir) { $argsList += @("--llama-dir", $LlamaDir) }
if ($NonInteractive) { $argsList += "--non-interactive" }

& $python @argsList
exit $LASTEXITCODE
