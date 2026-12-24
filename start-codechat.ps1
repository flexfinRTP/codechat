$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$pythonw = Join-Path $root "venv\Scripts\pythonw.exe"
$python = Join-Path $root "venv\Scripts\python.exe"
$launcher = Join-Path $root "launcher.py"
if (Test-Path $pythonw) {
    Start-Process -FilePath $pythonw -ArgumentList "`"$launcher`"" -WorkingDirectory $root
    exit 0
}
& $python $launcher
exit $LASTEXITCODE
