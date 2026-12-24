#!/usr/bin/env bash
# Build the portable CodeChat desktop app for macOS or Linux.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root"

python="${root}/venv/bin/python"
if [[ ! -x "$python" ]]; then
  python="python3"
fi

"$python" -m pip install -r requirements.txt pyinstaller >/dev/null
if [[ "$(uname -s)" == "Linux" ]]; then
  "$python" -m pip install PyQt6 PyQt6-WebEngine >/dev/null
fi
if [[ "$(uname -s)" == "Darwin" ]]; then
  "$python" -m pip install pillow >/dev/null
fi
"$python" -m PyInstaller --noconfirm --clean CodeChat.spec

mkdir -p dist/package
if [[ "$(uname -s)" == "Darwin" ]]; then
  rm -rf "$root/CodeChat.app"
  cp -R dist/CodeChat.app "$root/CodeChat.app"
  rm -f dist/package/CodeChat-macos.zip
  ditto -c -k --keepParent dist/CodeChat.app dist/package/CodeChat-macos.zip
  echo "Built $root/CodeChat.app"
  echo "Portable zip: $root/dist/package/CodeChat-macos.zip"
else
  cp -f dist/CodeChat "$root/CodeChat"
  chmod +x "$root/CodeChat"
  rm -f dist/package/CodeChat-linux.zip
  (cd dist && zip -q package/CodeChat-linux.zip CodeChat)
  echo "Built $root/CodeChat"
  echo "Portable zip: $root/dist/package/CodeChat-linux.zip"
fi
echo "Open the app to get a CodeChat program window. No installer is required."
