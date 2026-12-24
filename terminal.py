"""Workspace command execution with destructive-command detection."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Dict

DESTRUCTIVE_PATTERNS = [
    r"\brm\b",
    r"\brmdir\b",
    r"\bdel\b",
    r"\berase\b",
    r"\brd\s+/s\b",
    r"\bRemove-Item\b",
    r"\bformat\b",
    r"\bmkfs\b",
    r"\bgit\s+reset\s+--hard\b",
    r"\bgit\s+clean\b",
    r"\bgit\s+push\s+--force\b",
    r"\bDROP\s+TABLE\b",
    r"\bDROP\s+DATABASE\b",
    r"\bshutdown\b",
    r"\bStop-Computer\b",
    r">\s*/dev/sd",
]


def is_destructive(command: str) -> bool:
    text = command or ""
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in DESTRUCTIVE_PATTERNS)


def run_command(command: str, workspace: str, timeout_sec: int = 60) -> Dict:
    if not command or not command.strip():
        raise ValueError("Command is required")
    cwd = Path(workspace).resolve() if workspace else Path.cwd()
    if not cwd.is_dir():
        raise ValueError("Workspace directory is required to run commands")

    completed = subprocess.run(
        command,
        cwd=str(cwd),
        shell=True,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        env=os.environ.copy(),
    )
    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    limit = 20000
    return {
        "command": command,
        "cwd": str(cwd),
        "exit_code": completed.returncode,
        "stdout": stdout[-limit:],
        "stderr": stderr[-limit:],
        "truncated": len(stdout) > limit or len(stderr) > limit,
        "destructive": is_destructive(command),
    }
