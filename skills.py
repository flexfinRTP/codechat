"""Discover Agent Skills and expose progressive-loading tools."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from registry import ToolSpec

SKILL_FILE = "SKILL.md"
MAX_SKILL_BYTES = 64 * 1024
MAX_SKILL_FILE_BYTES = 64 * 1024
MAX_CATALOG_LINE = 1200
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: str
    scope: str


def discover(
    workspace: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
    builtin_dirs: Iterable[str | os.PathLike[str]] | None = None,
) -> list[Skill]:
    """Return valid skills. Later scopes override earlier ones by name.

    Search order (lowest to highest priority): builtin_dirs, ~/.agents/skills,
    ~/.codechat/skills, <workspace>/.agents/skills, <workspace>/.codechat/skills.
    """
    home_path = Path(home) if home is not None else Path.home()
    found: dict[str, Skill] = {}
    for directory, scope in _skill_roots(workspace, home_path, builtin_dirs):
        for skill in _scan_dir(directory, scope):
            found[skill.name] = skill
    return [found[name] for name in sorted(found)]


def catalog_prompt(skills: list[Skill], max_chars: int) -> str:
    """Compact name + description catalog, truncated to max_chars."""
    if max_chars <= 0 or not skills:
        return ""
    lines = ["Available skills (load with load_skill before use):"]
    for skill in skills:
        desc = " ".join(skill.description.split())
        line = f"- {skill.name}: {desc}"
        if len(line) > MAX_CATALOG_LINE:
            line = line[: MAX_CATALOG_LINE - 1] + "…"
        lines.append(line)
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    clipped = text[: max_chars - 1]
    cut = clipped.rfind("\n")
    if cut >= 0:
        clipped = clipped[:cut]
    return clipped + "…"


def tool_specs(skills: list[Skill]) -> list[ToolSpec]:
    index = {skill.name: skill for skill in skills}

    def load_skill(arguments: dict) -> dict:
        name = str((arguments or {}).get("name") or "").strip()
        skill = index.get(name)
        if skill is None:
            return {"ok": False, "error": f"unknown skill: {name}", "untrusted": True}
        skill_dir = Path(skill.path)
        skill_md = skill_dir / SKILL_FILE
        if not _inside(skill_dir, skill_md) or not skill_md.is_file():
            return {"ok": False, "error": "skill file missing", "untrusted": True}
        text, truncated = _read_bounded(skill_md, MAX_SKILL_BYTES)
        parsed = _parse_skill_md(text, skill_dir.name)
        body = parsed["body"] if parsed else text
        files = _list_skill_files(skill_dir)
        return {
            "ok": True,
            "untrusted": True,
            "name": skill.name,
            "description": skill.description,
            "scope": skill.scope,
            "path": skill.path,
            "instructions": body,
            "files": files,
            "truncated": truncated,
        }

    def read_skill_file(arguments: dict) -> dict:
        args = arguments or {}
        name = str(args.get("name") or "").strip()
        relative = str(args.get("path") or "").strip()
        skill = index.get(name)
        if skill is None:
            return {"ok": False, "error": f"unknown skill: {name}", "untrusted": True}
        if not relative:
            return {"ok": False, "error": "path is required", "untrusted": True}
        skill_dir = Path(skill.path)
        target = _safe_skill_path(skill_dir, relative)
        if target is None:
            return {"ok": False, "error": "path escapes the skill directory", "untrusted": True}
        if not target.is_file():
            return {"ok": False, "error": "file not found", "untrusted": True}
        text, truncated = _read_bounded(target, MAX_SKILL_FILE_BYTES)
        return {
            "ok": True,
            "untrusted": True,
            "name": skill.name,
            "path": relative.replace("\\", "/"),
            "content": text,
            "truncated": truncated,
        }

    return [
        ToolSpec(
            name="load_skill",
            description="Load an Agent Skill's SKILL.md instructions by name.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Skill name from the catalog."},
                },
                "required": ["name"],
            },
            handler=load_skill,
            source="skill",
            read_only=True,
            network=False,
        ),
        ToolSpec(
            name="read_skill_file",
            description="Read a file inside a loaded skill directory. Path is relative to the skill root.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Skill name."},
                    "path": {"type": "string", "description": "Relative path inside the skill directory."},
                },
                "required": ["name", "path"],
            },
            handler=read_skill_file,
            source="skill",
            read_only=True,
            network=False,
        ),
    ]


def _skill_roots(
    workspace: str | os.PathLike[str] | None,
    home: Path,
    builtin_dirs: Iterable[str | os.PathLike[str]] | None,
) -> list[tuple[Path, str]]:
    roots: list[tuple[Path, str]] = []
    if builtin_dirs:
        for item in builtin_dirs:
            roots.append((Path(item), "builtin"))
    roots.append((home / ".agents" / "skills", "user"))
    roots.append((home / ".codechat" / "skills", "user"))
    if workspace is not None:
        workspace_path = Path(workspace)
        roots.append((workspace_path / ".agents" / "skills", "project"))
        roots.append((workspace_path / ".codechat" / "skills", "project"))
    return roots


def _scan_dir(directory: Path, scope: str) -> list[Skill]:
    if not directory.is_dir():
        return []
    skills: list[Skill] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        skill = _load_skill_dir(entry, scope)
        if skill is not None:
            skills.append(skill)
    return skills


def _load_skill_dir(entry: Path, scope: str) -> Skill | None:
    try:
        if entry.is_symlink():
            resolved = entry.resolve()
            if not resolved.is_dir():
                return None
            skill_dir = resolved
        elif entry.is_dir():
            skill_dir = entry.resolve()
        else:
            return None
    except OSError:
        return None
    skill_md = skill_dir / SKILL_FILE
    if not skill_md.is_file():
        return None
    if not _inside(skill_dir, skill_md):
        return None
    try:
        text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    parsed = _parse_skill_md(text, skill_dir.name)
    if parsed is None:
        return None
    return Skill(
        name=parsed["name"],
        description=parsed["description"],
        path=str(skill_dir),
        scope=scope,
    )


def _parse_skill_md(text: str, directory_name: str) -> dict[str, str] | None:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None
    data = _parse_frontmatter(match.group(1))
    if data is None:
        return None
    name = data.get("name")
    description = data.get("description")
    if not isinstance(name, str) or not isinstance(description, str):
        return None
    name = name.strip()
    description = description.strip()
    if not _valid_name(name) or name != directory_name:
        return None
    if not description or len(description) > 1024:
        return None
    compatibility = data.get("compatibility")
    if compatibility is not None:
        if not isinstance(compatibility, str):
            return None
        compatibility = compatibility.strip()
        if not compatibility or len(compatibility) > 500:
            return None
    license_value = data.get("license")
    if license_value is not None and not isinstance(license_value, str):
        return None
    allowed = data.get("allowed-tools")
    if allowed is not None and not isinstance(allowed, str):
        return None
    metadata = data.get("metadata")
    if metadata is not None:
        if not isinstance(metadata, dict):
            return None
        for key, value in metadata.items():
            if not isinstance(key, str) or not isinstance(value, str):
                return None
    return {"name": name, "description": description, "body": match.group(2)}


def _valid_name(name: str) -> bool:
    return bool(name) and len(name) <= 64 and NAME_RE.fullmatch(name) is not None


def _parse_frontmatter(raw: str) -> dict[str, Any] | None:
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            loaded = yaml.safe_load(raw)
        except Exception:
            loaded = None
        if isinstance(loaded, dict):
            return loaded
        if loaded is None and not raw.strip():
            return {}
    return _parse_frontmatter_subset(raw)


def _parse_frontmatter_subset(raw: str) -> dict[str, Any] | None:
    lines = raw.splitlines()
    data: dict[str, Any] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if line[:1] in (" ", "\t"):
            return None
        if ":" not in line:
            return None
        key, rest = line.split(":", 1)
        key = key.strip()
        if not key:
            return None
        rest = rest.strip()
        if rest in ("|", ">", "|-", ">-", "|+", ">+"):
            block, i = _read_block(lines, i + 1, folded=rest.startswith(">"))
            data[key] = block
            continue
        if rest == "":
            nested, i = _read_nested_map(lines, i + 1)
            if nested is None:
                return None
            data[key] = nested
            continue
        data[key] = _parse_scalar(rest)
        i += 1
    return data


def _read_block(lines: list[str], start: int, folded: bool) -> tuple[str, int]:
    collected: list[str] = []
    i = start
    indent = None
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            collected.append("")
            i += 1
            continue
        current = len(line) - len(line.lstrip(" "))
        if line[:1] not in (" ", "\t") and current == 0:
            break
        if indent is None:
            indent = current if current > 0 else 1
        collected.append(line[indent:] if len(line) >= indent else line.lstrip())
        i += 1
    while collected and collected[-1] == "":
        collected.pop()
    if folded:
        paragraphs: list[str] = []
        buf: list[str] = []
        for item in collected:
            if item == "":
                if buf:
                    paragraphs.append(" ".join(buf))
                    buf = []
                paragraphs.append("")
            else:
                buf.append(item)
        if buf:
            paragraphs.append(" ".join(buf))
        text = "\n".join(paragraphs).strip()
    else:
        text = "\n".join(collected)
    return text, i


def _read_nested_map(lines: list[str], start: int) -> tuple[dict[str, str] | None, int]:
    nested: dict[str, str] = {}
    i = start
    saw = False
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.strip().startswith("#"):
            i += 1
            continue
        if line[:1] not in (" ", "\t"):
            break
        stripped = line.strip()
        if ":" not in stripped:
            return None, i
        key, rest = stripped.split(":", 1)
        nested[key.strip()] = str(_parse_scalar(rest.strip()))
        saw = True
        i += 1
    if not saw:
        return {}, i
    return nested, i


def _parse_scalar(value: str) -> Any:
    if not value:
        return ""
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        inner = value[1:-1]
        if value.startswith('"'):
            inner = bytes(inner, "utf-8").decode("unicode_escape")
        return inner
    if value in ("true", "True"):
        return True
    if value in ("false", "False"):
        return False
    if value in ("null", "Null", "~"):
        return None
    return value


def _inside(root: Path, target: Path) -> bool:
    try:
        root_resolved = root.resolve()
        target_resolved = target.resolve()
        target_resolved.relative_to(root_resolved)
        return True
    except (OSError, ValueError):
        return False


def _safe_skill_path(skill_dir: Path, relative: str) -> Path | None:
    if not relative or relative.startswith(("/", "\\")):
        return None
    candidate = Path(relative)
    if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
        return None
    target = skill_dir / candidate
    if not _inside(skill_dir, target):
        return None
    try:
        resolved = target.resolve()
        resolved.relative_to(skill_dir.resolve())
    except (OSError, ValueError):
        return None
    if resolved.is_symlink():
        return None
    return resolved


def _read_bounded(path: Path, limit: int) -> tuple[str, bool]:
    data = path.read_bytes()
    truncated = len(data) > limit
    chunk = data[:limit]
    text = chunk.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    if truncated:
        text += "\n…[truncated]"
    return text, truncated


def _list_skill_files(skill_dir: Path) -> list[str]:
    files: list[str] = []
    try:
        root = skill_dir.resolve()
    except OSError:
        return files
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [name for name in dirnames if not Path(dirpath, name).is_symlink()]
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.is_symlink() or not _inside(root, path):
                continue
            relative = path.resolve().relative_to(root).as_posix()
            if relative != SKILL_FILE:
                files.append(relative)
            if len(files) >= 200:
                return files
    return files
