#!/usr/bin/env bash
# Build the portable CodeChat desktop app for macOS or Linux.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root"

python="${root}/venv/bin/python"
if [[ ! -x "$python" ]]; then
  python="python3"
fi

local_only=0
distpath=""
workpath=""
skip_copy=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --local-only) local_only=1; shift ;;
    --distpath) distpath="$2"; shift 2 ;;
    --workpath) workpath="$2"; shift 2 ;;
    --skip-copy) skip_copy=1; shift ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

"$python" -m pip install -r requirements.txt pyinstaller >/dev/null
if [[ "$local_only" -eq 0 ]]; then
  "$python" -m pip install -r requirements-connected.txt >/dev/null
fi
if [[ "$(uname -s)" == "Linux" ]]; then
  "$python" -m pip install PyQt6 PyQt6-WebEngine >/dev/null
fi
if [[ "$(uname -s)" == "Darwin" ]]; then
  "$python" -m pip install pillow >/dev/null
fi

marker="$root/local_only.marker"
created_marker=0
if [[ "$local_only" -eq 1 ]]; then
  export CODECHAT_LOCAL_ONLY=1
  if [[ ! -f "$marker" ]]; then
    printf 'local_only\n' > "$marker"
    created_marker=1
  fi
else
  unset CODECHAT_LOCAL_ONLY || true
fi

pyi=("$python" -m PyInstaller --noconfirm --clean CodeChat.spec)
if [[ -n "$distpath" ]]; then
  pyi+=(--distpath "$distpath")
fi
if [[ -n "$workpath" ]]; then
  pyi+=(--workpath "$workpath")
fi

cleanup() {
  if [[ "$created_marker" -eq 1 ]]; then
    rm -f "$marker"
  fi
}
trap cleanup EXIT

"${pyi[@]}"

mkdir -p dist/package
if [[ "$(uname -s)" == "Darwin" ]]; then
  built="${distpath:-$root/dist}/CodeChat.app"
  if [[ "$skip_copy" -eq 0 && -z "$distpath" ]]; then
    rm -rf "$root/CodeChat.app"
    cp -R dist/CodeChat.app "$root/CodeChat.app"
    rm -f dist/package/CodeChat-macos.zip
    ditto -c -k --keepParent dist/CodeChat.app dist/package/CodeChat-macos.zip
  fi
  echo "Built $built"
else
  built="${distpath:-$root/dist}/CodeChat"
  if [[ "$skip_copy" -eq 0 && -z "$distpath" ]]; then
    cp -f dist/CodeChat "$root/CodeChat"
    chmod +x "$root/CodeChat"
    rm -f dist/package/CodeChat-linux.zip
    (cd dist && zip -q package/CodeChat-linux.zip CodeChat)
  fi
  echo "Built $built"
fi
echo "Open the app to get a CodeChat program window. No installer is required."
