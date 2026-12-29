Most people can skip this page. Double-click CodeChat.exe to start.
For a first chat, open docs/START_HERE.md.
The rest of this file is a copy-paste list for install, start, stop, status, tests, and builds.
Keep a terminal open when you run these commands.
Everyday start steps live in START_HERE. This list is for power users.

# First-time CodeChat install
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe install.py --connected
.\venv\Scripts\python.exe install.py --local-only
powershell -ExecutionPolicy Bypass -File .\install.ps1 -LocalOnly

# Offline bundle (current platform wheels + optional model files)
.\venv\Scripts\python.exe build_offline_bundle.py --output .\offline-bundle --local-only --model .\llm\models\model.gguf --mmproj .\llm\models\mmproj.gguf --llama-dir .\llm\llama.cpp
.\venv\Scripts\python.exe install.py --from-bundle .\offline-bundle --offline --wheelhouse .\offline-bundle\wheelhouse --local-only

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

# Start CodeChat, llama-server, and the program window
.\start-codechat.bat
.\CodeChat.exe
# Double-click CodeChat.exe to open the CodeChat program window
powershell -ExecutionPolicy Bypass -File .\start-codechat.ps1
bash ./start-codechat.sh

# Build the portable Windows exe (no installer)
powershell -ExecutionPolicy Bypass -File .\build-exe.ps1
powershell -ExecutionPolicy Bypass -File .\build-exe.ps1 -LocalOnly

# Build the portable macOS app or Linux program
bash ./build-exe.sh

# GitHub packages for all three platforms are built by the Build CodeChat workflow

# Recreate the desktop shortcut
powershell -ExecutionPolicy Bypass -File .\install-shortcut.ps1
bash ./install-shortcut.sh

# Start the CodeChat program window
.\venv\Scripts\python.exe codechat_app.py

# Server-only debug start
$env:CODECHAT_SERVER_ONLY = "1"
.\venv\Scripts\python.exe app.py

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
.\venv\Scripts\python.exe -m unittest discover -s tests -q
.\venv\Scripts\python.exe -m unittest tests.test_install -q

# Run evals
.\venv\Scripts\python.exe evals\harness_eval.py
.\venv\Scripts\python.exe evals\offline_eval.py
node evals\media_output_eval.js
