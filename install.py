"""Install CodeChat into a local venv and write install.json.

Local-only installs stay local-only on rerun. Connected packages are installed
only when the chosen profile is not local-only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence

from policy import PolicyError, load_install_profile, write_install_profile

MANIFEST_NAME = "manifest.json"
SOURCE_DIRNAME = "src"
WHEELHOUSE_DIRNAME = "wheelhouse"
LLM_DIRNAME = "llm"
LOCAL_ONLY_MARKER = "local_only.marker"

SOURCE_SKIP_NAMES = {
    ".git",
    ".venv",
    "venv",
    "env",
    "ENV",
    "__pycache__",
    "dist",
    "build",
    "uploads",
    ".idea",
    ".vscode",
    "wheelhouse",
    "CodeChat.exe",
    "CodeChat",
    "CodeChat.app",
    "conversations.db",
    "install.json",
    LOCAL_ONLY_MARKER,
    ".env",
    "mcp.json",
    "mcp_approvals.json",
    "permissions.json",
    "models.json",
    "webview-private",
    "codechat-window.lock",
    "build.err",
}
SOURCE_SKIP_SUFFIXES = {".pyc", ".pyo", ".db", ".log", ".gguf"}
SOURCE_SKIP_PREFIXES = ("ffcache",)

Runner = Callable[[Sequence[str], Optional[Path]], None]


class InstallError(Exception):
    """Raised when install, bundle, or hash verification fails."""


def repo_root() -> Path:
    return Path(__file__).resolve().parent


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def default_runner(command: Sequence[str], cwd: Optional[Path] = None) -> None:
    completed = subprocess.run(list(command), cwd=str(cwd) if cwd else None, check=False)
    if completed.returncode != 0:
        raise InstallError(f"Command failed ({completed.returncode}): {' '.join(command)}")


def pip_install_command(
    python: Path,
    requirements: Path,
    *,
    offline: bool = False,
    wheelhouse: Optional[Path] = None,
) -> List[str]:
    command = [str(python), "-m", "pip", "install"]
    if offline:
        if wheelhouse is None:
            raise InstallError("--offline requires --wheelhouse DIR")
        command.extend(["--no-index", "--find-links", str(wheelhouse)])
    command.extend(["-r", str(requirements)])
    return command


def resolve_local_only(
    requested: Optional[bool],
    data_dir: Path,
    *,
    interactive: bool,
    prompt: Optional[Callable[[str], str]] = None,
) -> bool:
    current = load_install_profile(data_dir)
    profile_exists = Path(current.path).is_file()
    if requested is None:
        if profile_exists:
            return current.local_only
        if not interactive:
            requested = False
        else:
            reader = prompt or input
            print("CodeChat install type:")
            print("  1) Private (default) — local model and tools. Network stays off until you turn it on for a chat.")
            print("  2) Local-only — private chats only. Network cannot be turned on.")
            while True:
                choice = str(reader("Enter 1 or 2 [1]: ")).strip()
                if choice in {"", "1", "private", "connected"}:
                    requested = False
                    break
                if choice in {"2", "local-only", "local_only", "local"}:
                    requested = True
                    break
                print("Please enter 1 or 2.")
    if current.local_only and requested is False:
        raise InstallError(
            "This install is local-only; rerunning cannot switch it to connected"
        )
    return bool(requested)


def verify_manifest(bundle_dir: Path) -> dict:
    manifest_path = bundle_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise InstallError(f"Bundle manifest not found: {manifest_path}")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallError(f"Bundle manifest is unreadable: {exc}") from exc
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, list) or not files:
        raise InstallError("Bundle manifest has no files list")
    for entry in files:
        if not isinstance(entry, dict):
            raise InstallError("Bundle manifest contains an invalid file entry")
        relative = str(entry.get("path") or "").replace("\\", "/").strip()
        expected = str(entry.get("sha256") or "").strip().lower()
        if not relative or not expected:
            raise InstallError("Bundle manifest entry is missing path or sha256")
        target = (bundle_dir / relative).resolve()
        try:
            target.relative_to(bundle_dir.resolve())
        except ValueError as exc:
            raise InstallError(f"Manifest path escapes the bundle: {relative}") from exc
        if not target.is_file():
            raise InstallError(f"Bundle file missing: {relative}")
        actual = sha256_file(target)
        if actual != expected:
            raise InstallError(f"Hash mismatch for {relative}")
        size = entry.get("size")
        if isinstance(size, int) and target.stat().st_size != size:
            raise InstallError(f"Size mismatch for {relative}")
    return payload


def _should_skip(path: Path, root: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return True
    for part in relative.parts:
        if part in SOURCE_SKIP_NAMES:
            return True
        if part.startswith(SOURCE_SKIP_PREFIXES):
            return True
        if part.endswith(".env"):
            return True
    if path.is_file() and path.suffix.lower() in SOURCE_SKIP_SUFFIXES:
        return True
    return False


def copy_source_tree(source: Path, dest: Path) -> None:
    source = source.resolve()
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    for item in source.rglob("*"):
        if _should_skip(item, source):
            continue
        relative = item.relative_to(source)
        target = dest / relative
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def copy_tree(source: Path, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest)


def write_models_catalog(data_dir: Path, records: Iterable[dict]) -> Path:
    path = data_dir / "models.json"
    existing: List[dict] = []
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            rows = payload.get("models") if isinstance(payload, dict) else payload
            if isinstance(rows, list):
                existing = [row for row in rows if isinstance(row, dict)]
        except (OSError, json.JSONDecodeError):
            existing = []
    by_id = {str(row.get("id")): row for row in existing if row.get("id")}
    for record in records:
        model_id = str(record.get("id") or "").strip()
        if model_id:
            by_id[model_id] = record
    path.write_text(json.dumps({"models": list(by_id.values())}, indent=2) + "\n", encoding="utf-8")
    return path


def place_model_files(
    dest: Path,
    model: Optional[Path],
    mmproj: Optional[Path],
    *,
    model_id: str = "ornith-uncensored",
    label: Optional[str] = None,
) -> Optional[dict]:
    if model is None:
        return None
    model = model.expanduser().resolve()
    if not model.is_file() or model.suffix.lower() != ".gguf":
        raise InstallError(f"Model GGUF not found: {model}")
    proj_path = None
    if mmproj is not None:
        proj_path = mmproj.expanduser().resolve()
        if not proj_path.is_file() or proj_path.suffix.lower() != ".gguf":
            raise InstallError(f"Vision projector GGUF not found: {proj_path}")
    llm_root = dest / LLM_DIRNAME
    builtin_layout = {
        "ornith-uncensored": (
            llm_root / "models" / "ornith-1.5-9b-uncensored" / "Ornith-1.5-9B-Uncensored-Q4_K_M.gguf",
            llm_root / "models" / "ornith-1.5-9b-uncensored" / "mmproj-Ornith-1.5-9B-BF16.gguf",
        ),
        "unbound-v2": (
            llm_root / "models" / "unbound-iq4xs" / "IQ4_XS" / "Qwen4-35B-A3B-Unbound-IQ4_XS-00001-of-00002.gguf",
            llm_root / "models" / "unbound-iq4xs" / "mmproj-Q8_0.gguf",
        ),
    }
    if model_id in builtin_layout:
        target_model, target_proj = builtin_layout[model_id]
        target_model.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(model, target_model)
        if proj_path is not None:
            shutil.copy2(proj_path, target_proj)
        return {
            "id": model_id,
            "path": str(target_model),
            "mmproj": str(target_proj) if proj_path is not None else None,
        }
    folder = llm_root / "models" / model_id
    folder.mkdir(parents=True, exist_ok=True)
    target_model = folder / model.name
    shutil.copy2(model, target_model)
    target_proj = None
    if proj_path is not None:
        target_proj = folder / proj_path.name
        shutil.copy2(proj_path, target_proj)
    record = {
        "id": model_id,
        "label": label or model.stem,
        "path": str(target_model),
        "mmproj": str(target_proj) if target_proj is not None else None,
    }
    write_models_catalog(dest, [record])
    return record


def place_llama_server(dest: Path, llama_dir: Path) -> Path:
    llama_dir = llama_dir.expanduser().resolve()
    if not llama_dir.is_dir():
        raise InstallError(f"llama-server folder not found: {llama_dir}")
    target = dest / LLM_DIRNAME / "llama.cpp"
    copy_tree(llama_dir, target)
    server_name = "llama-server.exe" if os.name == "nt" else "llama-server"
    server = target / server_name
    if not server.is_file():
        nested = list(target.rglob(server_name))
        if not nested:
            raise InstallError(f"{server_name} was not found in {llama_dir}")
    return target


def write_llm_root_env(dest: Path) -> None:
    llm_root = dest / LLM_DIRNAME
    if not llm_root.is_dir():
        return
    env_path = dest / ".env"
    line = f"LLM_ROOT={llm_root}"
    existing = ""
    if env_path.is_file():
        existing = env_path.read_text(encoding="utf-8")
        lines = []
        replaced = False
        for raw in existing.splitlines():
            if raw.startswith("LLM_ROOT="):
                lines.append(line)
                replaced = True
            else:
                lines.append(raw)
        if not replaced:
            lines.append(line)
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
    env_path.write_text(line + "\n", encoding="utf-8")


def create_venv(python: Path, venv_dir: Path, runner: Runner) -> Path:
    interpreter = venv_python(venv_dir)
    if not interpreter.is_file():
        runner([str(python), "-m", "venv", str(venv_dir)], venv_dir.parent)
    if not interpreter.is_file():
        raise InstallError(f"venv Python was not created: {interpreter}")
    return interpreter


def install_requirements(
    python: Path,
    root: Path,
    *,
    local_only: bool,
    offline: bool,
    wheelhouse: Optional[Path],
    runner: Runner,
) -> None:
    req = root / "requirements.txt"
    if not req.is_file():
        raise InstallError(f"requirements.txt not found: {req}")
    runner(pip_install_command(python, req, offline=offline, wheelhouse=wheelhouse), root)
    linux_req = root / "requirements-linux.txt"
    if sys.platform.startswith("linux") and linux_req.is_file():
        runner(
            pip_install_command(python, linux_req, offline=offline, wheelhouse=wheelhouse),
            root,
        )
    connected = root / "requirements-connected.txt"
    if not local_only:
        if not connected.is_file():
            raise InstallError(f"requirements-connected.txt not found: {connected}")
        runner(
            pip_install_command(python, connected, offline=offline, wheelhouse=wheelhouse),
            root,
        )


def apply_bundle(bundle_dir: Path, dest: Path) -> dict:
    bundle_dir = bundle_dir.expanduser().resolve()
    payload = verify_manifest(bundle_dir)
    source = bundle_dir / SOURCE_DIRNAME
    if source.is_dir() and source.resolve() != dest.resolve():
        copy_source_tree(source, dest)
    llm_src = bundle_dir / LLM_DIRNAME
    if llm_src.is_dir():
        copy_tree(llm_src, dest / LLM_DIRNAME)
        write_llm_root_env(dest)
    catalog = bundle_dir / "models.json"
    if catalog.is_file():
        shutil.copy2(catalog, dest / "models.json")
    return payload


def run_install(
    *,
    dest: Path,
    source: Path,
    local_only: Optional[bool],
    offline: bool,
    wheelhouse: Optional[Path],
    from_bundle: Optional[Path],
    model: Optional[Path],
    mmproj: Optional[Path],
    model_id: str,
    llama_dir: Optional[Path],
    python: Path,
    interactive: bool,
    runner: Optional[Runner] = None,
    prompt: Optional[Callable[[str], str]] = None,
    skip_venv: bool = False,
) -> dict:
    runner = runner or default_runner
    dest = dest.expanduser().resolve()
    source = source.expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)

    bundle_dir = from_bundle.expanduser().resolve() if from_bundle else None
    if bundle_dir is None and (source / MANIFEST_NAME).is_file() and (source / WHEELHOUSE_DIRNAME).is_dir():
        bundle_dir = source
    if bundle_dir is not None:
        apply_bundle(bundle_dir, dest)
        if wheelhouse is None:
            candidate = bundle_dir / WHEELHOUSE_DIRNAME
            if candidate.is_dir():
                wheelhouse = candidate
                offline = True
        source = dest if (dest / "requirements.txt").is_file() else (bundle_dir / SOURCE_DIRNAME)

    if source.resolve() != dest.resolve() and (source / "requirements.txt").is_file():
        if not (dest / "requirements.txt").is_file():
            copy_source_tree(source, dest)

    chosen = resolve_local_only(
        local_only,
        dest,
        interactive=interactive,
        prompt=prompt,
    )
    if llama_dir is not None:
        place_llama_server(dest, llama_dir)
        write_llm_root_env(dest)
    if model is not None:
        place_model_files(dest, model, mmproj, model_id=model_id)
        write_llm_root_env(dest)
    elif (dest / LLM_DIRNAME).is_dir():
        write_llm_root_env(dest)

    if not skip_venv:
        interpreter = create_venv(python, dest / "venv", runner)
        install_requirements(
            interpreter,
            dest if (dest / "requirements.txt").is_file() else source,
            local_only=chosen,
            offline=offline,
            wheelhouse=wheelhouse,
            runner=runner,
        )

    try:
        profile = write_install_profile(chosen, dest)
    except PolicyError as exc:
        raise InstallError(str(exc)) from exc
    if chosen:
        (dest / LOCAL_ONLY_MARKER).write_text("local_only\n", encoding="utf-8")
    return {
        "dest": str(dest),
        "local_only": profile.local_only,
        "install_json": profile.path,
        "offline": offline,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Install CodeChat and write install.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local-only", action="store_true", help="Private-only install; skip connected packages")
    mode.add_argument("--connected", action="store_true", help="Install connected packages; Private remains the chat default")
    parser.add_argument("--offline", action="store_true", help="Install from a wheelhouse with pip --no-index")
    parser.add_argument("--wheelhouse", type=Path, help="Directory of wheels for --offline")
    parser.add_argument("--from-bundle", type=Path, help="Offline bundle directory with manifest.json")
    parser.add_argument("--prefix", type=Path, help="Install destination (default: this folder)")
    parser.add_argument("--source", type=Path, help="Source tree to copy from (default: this folder)")
    parser.add_argument("--python", type=Path, default=Path(sys.executable), help="Python used to create the venv")
    parser.add_argument("--model", type=Path, help="GGUF file to copy into the local model folder")
    parser.add_argument("--mmproj", type=Path, help="Optional vision projector GGUF")
    parser.add_argument("--model-id", default="ornith-uncensored", help="Catalog id for --model")
    parser.add_argument("--llama-dir", type=Path, help="Folder that contains llama-server")
    parser.add_argument("--non-interactive", action="store_true", help="Use the private default if install type is not specified")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    requested: Optional[bool]
    if args.local_only:
        requested = True
    elif args.connected:
        requested = False
    else:
        requested = None
    dest = (args.prefix or repo_root()).expanduser()
    source = (args.source or repo_root()).expanduser()
    interactive = requested is None and (not args.non_interactive) and sys.stdin.isatty()
    if args.offline and args.wheelhouse is None and args.from_bundle is None:
        parser.error("--offline requires --wheelhouse DIR or --from-bundle DIR")
    try:
        result = run_install(
            dest=dest,
            source=source,
            local_only=requested,
            offline=bool(args.offline or args.from_bundle),
            wheelhouse=args.wheelhouse,
            from_bundle=args.from_bundle,
            model=args.model,
            mmproj=args.mmproj,
            model_id=args.model_id,
            llama_dir=args.llama_dir,
            python=args.python,
            interactive=interactive,
            prompt=None,
        )
    except (InstallError, PolicyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    kind = "local-only" if result["local_only"] else "connected"
    print(f"Installed CodeChat ({kind}) into {result['dest']}")
    print(f"Wrote {result['install_json']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
