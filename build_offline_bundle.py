"""Build an offline CodeChat bundle: source, wheels, optional models, hashed manifest."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import sys
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from install import (
    LLM_DIRNAME,
    MANIFEST_NAME,
    SOURCE_DIRNAME,
    WHEELHOUSE_DIRNAME,
    InstallError,
    copy_source_tree,
    default_runner,
    place_llama_server,
    place_model_files,
    repo_root,
    sha256_file,
)

Runner = Callable[[Sequence[str], Optional[Path]], None]


def pip_download_command(
    python: Path,
    dest: Path,
    requirements: Optional[Path] = None,
    packages: Optional[Sequence[str]] = None,
) -> List[str]:
    command = [str(python), "-m", "pip", "download", "-d", str(dest)]
    if requirements is not None:
        command.extend(["-r", str(requirements)])
    if packages:
        command.extend(list(packages))
    return command


def iter_bundle_files(bundle_dir: Path) -> List[Path]:
    files = []
    for path in sorted(bundle_dir.rglob("*")):
        if path.is_file() and path.name != MANIFEST_NAME:
            files.append(path)
    return files


def write_manifest(bundle_dir: Path, extra: Optional[dict] = None) -> Path:
    records = []
    for path in iter_bundle_files(bundle_dir):
        relative = path.relative_to(bundle_dir).as_posix()
        records.append(
            {
                "path": relative,
                "sha256": sha256_file(path),
                "size": path.stat().st_size,
            }
        )
    payload = {
        "version": 1,
        "platform": sys.platform,
        "machine": platform.machine(),
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "files": records,
    }
    if extra:
        payload.update(extra)
    manifest = bundle_dir / MANIFEST_NAME
    manifest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return manifest


def download_wheels(
    python: Path,
    wheelhouse: Path,
    source: Path,
    *,
    local_only: bool,
    runner: Runner,
) -> None:
    wheelhouse.mkdir(parents=True, exist_ok=True)
    runner(pip_download_command(python, wheelhouse, packages=["pip", "setuptools", "wheel"]), source)
    req = source / "requirements.txt"
    if not req.is_file():
        raise InstallError(f"requirements.txt not found: {req}")
    runner(pip_download_command(python, wheelhouse, requirements=req), source)
    linux_req = source / "requirements-linux.txt"
    if sys.platform.startswith("linux") and linux_req.is_file():
        runner(pip_download_command(python, wheelhouse, requirements=linux_req), source)
    connected = source / "requirements-connected.txt"
    if not local_only:
        if not connected.is_file():
            raise InstallError(f"requirements-connected.txt not found: {connected}")
        runner(pip_download_command(python, wheelhouse, requirements=connected), source)


def build_bundle(
    *,
    output: Path,
    source: Path,
    python: Path,
    local_only: bool,
    model: Optional[Path] = None,
    mmproj: Optional[Path] = None,
    model_id: str = "ornith-uncensored",
    llama_dir: Optional[Path] = None,
    runner: Optional[Runner] = None,
    skip_download: bool = False,
) -> Path:
    runner = runner or default_runner
    source = source.expanduser().resolve()
    output = output.expanduser().resolve()
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)
    src_dest = output / SOURCE_DIRNAME
    copy_source_tree(source, src_dest)
    wheelhouse = output / WHEELHOUSE_DIRNAME
    if not skip_download:
        download_wheels(python, wheelhouse, source, local_only=local_only, runner=runner)
    else:
        wheelhouse.mkdir(parents=True, exist_ok=True)
    llm_stage = output / LLM_DIRNAME
    if llama_dir is not None:
        place_llama_server(output, llama_dir)
    if model is not None:
        place_model_files(output, model, mmproj, model_id=model_id)
    extra = {
        "local_only": bool(local_only),
        "has_llm": llm_stage.is_dir(),
    }
    write_manifest(output, extra)
    readme = output / "README-OFFLINE.txt"
    kind = "local-only" if local_only else "connected"
    readme.write_text(
        "\n".join(
            [
                f"CodeChat offline bundle ({kind})",
                f"Platform: {sys.platform} {platform.machine()}",
                "",
                "Install with networking disabled:",
                "  python src/install.py --from-bundle . --offline --wheelhouse wheelhouse"
                + (" --local-only" if local_only else " --connected"),
                "",
                "The installer verifies every file against manifest.json before copying.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    write_manifest(output, extra)
    return output


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build a CodeChat offline install bundle")
    parser.add_argument("--output", type=Path, required=True, help="Bundle output directory")
    parser.add_argument("--source", type=Path, default=None, help="Source tree (default: repo root)")
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local-only", action="store_true")
    mode.add_argument("--connected", action="store_true")
    parser.add_argument("--model", type=Path, help="GGUF to copy into the bundle")
    parser.add_argument("--mmproj", type=Path, help="Optional vision projector GGUF")
    parser.add_argument("--model-id", default="ornith-uncensored")
    parser.add_argument("--llama-dir", type=Path, help="Folder that contains llama-server")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    local_only = True if args.local_only or not args.connected else False
    if not args.local_only and not args.connected:
        local_only = True
    try:
        bundle = build_bundle(
            output=args.output,
            source=args.source or repo_root(),
            python=args.python,
            local_only=local_only,
            model=args.model,
            mmproj=args.mmproj,
            model_id=args.model_id,
            llama_dir=args.llama_dir,
        )
    except InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Wrote offline bundle to {bundle}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
