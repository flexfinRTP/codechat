#!/usr/bin/env bash
# Install CodeChat from this folder.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root"

python="${root}/venv/bin/python"
if [[ ! -x "$python" ]]; then
  python="python3"
fi

args=("$root/install.py")
while [[ $# -gt 0 ]]; do
  case "$1" in
    --local-only|--connected|--offline|--non-interactive)
      args+=("$1")
      shift
      ;;
    --wheelhouse|--from-bundle|--prefix|--model|--mmproj|--model-id|--llama-dir|--python|--source)
      args+=("$1" "$2")
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

exec "$python" "${args[@]}"
