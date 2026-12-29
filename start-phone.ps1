$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot "venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "CodeChat venv not found at $python"
}
& $python -c "import faster_whisper, kokoro_onnx, soundfile, onnxruntime"
if ($LASTEXITCODE -ne 0) {
    throw "Phone voice packages are missing from the local venv. Install requirements-phone.txt once while online, then run offline."
}
& $python -u (Join-Path $PSScriptRoot "phone_app.py")
