#!/usr/bin/env bash
# Create a desktop launcher that opens the CodeChat program window.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
desktop_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$desktop_dir"
icon="$root/static/codechat-icon.png"
target="$desktop_dir/codechat.desktop"
exec_path="$root/start-codechat.sh"
if [[ -x "$root/CodeChat" ]]; then
  exec_path="$root/CodeChat"
elif [[ -d "$root/CodeChat.app" ]]; then
  exec_path="open \"$root/CodeChat.app\""
fi
cat > "$target" <<EOF
[Desktop Entry]
Type=Application
Name=CodeChat
Comment=Local coding helper with a native program window
Exec=$exec_path
Icon=$icon
Path=$root
Terminal=false
Categories=Development;Utility;
StartupNotify=true
EOF
chmod +x "$target" "$root/start-codechat.sh" 2>/dev/null || true
echo "$target"
