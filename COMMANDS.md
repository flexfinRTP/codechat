# First-time CodeChat install
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt

# Start the saved local model
powershell -ExecutionPolicy Bypass -File .\start-model.ps1

# Start Ornith
powershell -ExecutionPolicy Bypass -File .\start-model.ps1 -Model ornith-uncensored -Context 16384

# Start Qwen4
powershell -ExecutionPolicy Bypass -File .\start-model.ps1 -Model unbound-v2 -Context 16384

# Start with another context size
powershell -ExecutionPolicy Bypass -File .\start-model.ps1 -Context 8192
powershell -ExecutionPolicy Bypass -File .\start-model.ps1 -Context 32768
powershell -ExecutionPolicy Bypass -File .\start-model.ps1 -Context 65536

# Start CodeChat, llama-server, and the browser
.\start-codechat.bat
.\CodeChat.exe
# Double-click CodeChat.exe to open the CodeChat program window
powershell -ExecutionPolicy Bypass -File .\start-codechat.ps1

# Build the portable Windows exe (no installer)
powershell -ExecutionPolicy Bypass -File .\build-exe.ps1

# Build the portable macOS app or Linux program
bash ./build-exe.sh

# GitHub packages for all three platforms are built by the Build CodeChat workflow

# Recreate the desktop shortcut
powershell -ExecutionPolicy Bypass -File .\install-shortcut.ps1

# Start CodeChat only
.\venv\Scripts\python.exe app.py

# Open CodeChat
Start-Process http://127.0.0.1:5000

# Start OpenCode against the same llama-server
opencode

# Switch the loaded local model, then pick the same ID in Cline
powershell -ExecutionPolicy Bypass -File .\start-model.ps1 -Model ornith-uncensored
powershell -ExecutionPolicy Bypass -File .\start-model.ps1 -Model unbound-v2

# Show listeners
Get-NetTCPConnection -LocalPort 8080,5000 -State Listen | Select-Object LocalAddress, LocalPort, OwningProcess

# Show loaded model
Invoke-RestMethod http://127.0.0.1:8080/v1/models

# Show llama-server props
Invoke-RestMethod http://127.0.0.1:8080/props

# Show CodeChat runtime status
Invoke-RestMethod http://127.0.0.1:5000/runtime/status

# Stop llama-server
Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Force

# Stop CodeChat
Get-NetTCPConnection -LocalPort 5000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }

# Confirm ffmpeg for video input
ffmpeg -version

# Run unit tests
.\venv\Scripts\python.exe -m unittest tests.test_media tests.test_workspace_media tests.test_harness tests.test_runtime tests.test_offline

# Run evals
.\venv\Scripts\python.exe evals\harness_eval.py
.\venv\Scripts\python.exe evals\offline_eval.py
node evals\media_output_eval.js
