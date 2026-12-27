"""Workspace command execution with destructive-command detection."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional, Sequence, Union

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

OUTPUT_LIMIT = 20000
POLL_SECONDS = 0.2


def is_destructive(command: str) -> bool:
    text = command or ""
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in DESTRUCTIVE_PATTERNS)


def kill_tree(process: subprocess.Popen) -> None:
    """Stop the command and every child it started, such as a dev server left behind by a shell."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            timeout=15,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


class _Tail:
    """Keeps the last part of a stream so a chatty command cannot fill memory."""

    def __init__(self, limit: int = OUTPUT_LIMIT * 2):
        self.limit = limit
        self.text = ""
        self.total = 0

    def feed(self, chunk: str) -> None:
        self.total += len(chunk)
        self.text = (self.text + chunk)[-self.limit:]


def _drain(stream, tail: _Tail) -> None:
    try:
        for chunk in iter(lambda: stream.read(4096), ""):
            tail.feed(chunk)
    except (OSError, ValueError):
        pass
    finally:
        stream.close()


def run_command(
    command: str,
    workspace: str,
    timeout_sec: int = 60,
    cancel: Optional[threading.Event] = None,
    on_output: Optional[Callable[[str, str], None]] = None,
    *,
    private: bool = False,
    extra_network_patterns: Optional[Iterable[str]] = None,
    on_privacy_warning: Optional[Callable[[str], None]] = None,
) -> Dict:
    if not command or not command.strip():
        raise ValueError("Command is required")
    cwd = Path(workspace).resolve() if workspace else Path.cwd()
    if not cwd.is_dir():
        raise ValueError("Workspace directory is required to run commands")

    env = os.environ.copy()
    popen_args: Union[str, Sequence[str]] = command
    popen_kwargs: Dict = {
        "cwd": str(cwd),
        "shell": True,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    if private:
        import sandbox

        reason = sandbox.network_command_reason(command, extra_network_patterns or ())
        if reason:
            return {
                "command": command,
                "cwd": str(cwd),
                "exit_code": -1,
                "stdout": "",
                "stderr": "",
                "truncated": False,
                "destructive": is_destructive(command),
                "seconds": 0,
                "ok": False,
                "error": f"Private chats refuse recognized network commands: {reason}",
                "refused": True,
            }
        env = sandbox.scrub_env(env)
        popen_kwargs["env"] = env
        status = sandbox.probe()
        if status.verified:
            wrapped_args, extra = sandbox.wrap_command(command, str(cwd), env)
            popen_args = wrapped_args
            popen_kwargs["shell"] = False
            if isinstance(extra, dict):
                for key, value in extra.items():
                    if key in ("stdout", "stderr", "stdin", "text", "encoding", "errors"):
                        continue
                    popen_kwargs[key] = value
                popen_kwargs.setdefault("env", env)
                popen_kwargs.setdefault("cwd", str(cwd))
        elif on_privacy_warning is not None:
            on_privacy_warning(
                status.detail
                or "Network isolation is not verified. Shell commands still run; recognized network commands are refused."
            )

    process = subprocess.Popen(popen_args, **popen_kwargs)
    out, err = _Tail(), _Tail()
    readers = [
        threading.Thread(target=_drain, args=(process.stdout, out), daemon=True),
        threading.Thread(target=_drain, args=(process.stderr, err), daemon=True),
    ]
    for reader in readers:
        reader.start()

    started = time.monotonic()
    stopped = ""
    while process.poll() is None:
        if cancel is not None and cancel.is_set():
            stopped = "stopped"
            break
        if time.monotonic() - started > timeout_sec:
            stopped = "timed_out"
            break
        if on_output is not None:
            on_output(out.text, err.text)
        time.sleep(POLL_SECONDS)
    if stopped:
        kill_tree(process)
    for reader in readers:
        reader.join(timeout=2)

    stdout, stderr = out.text, err.text
    result = {
        "command": command,
        "cwd": str(cwd),
        "exit_code": process.returncode if process.returncode is not None else -1,
        "stdout": stdout[-OUTPUT_LIMIT:],
        "stderr": stderr[-OUTPUT_LIMIT:],
        "truncated": out.total > OUTPUT_LIMIT or err.total > OUTPUT_LIMIT,
        "destructive": is_destructive(command),
        "seconds": round(time.monotonic() - started, 1),
    }
    if stopped == "stopped":
        result.update(exit_code=-1, stopped=True, error="Command stopped by the user")
    elif stopped == "timed_out":
        result.update(
            exit_code=-1,
            timed_out=True,
            error=f"Command timed out after {timeout_sec}s and was killed. Run long-lived servers in the background.",
        )
    return result
