#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root"
if [[ -x "$root/venv/bin/python" ]]; then
  exec "$root/venv/bin/python" "$root/launcher.py"
fi
if [[ -x "$root/CodeChat" ]]; then
  exec "$root/CodeChat"
fi
echo "CodeChat venv Python or packaged binary was not found" >&2
exit 1
