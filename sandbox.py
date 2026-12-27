"""No-network child processes with a startup canary that proves the block."""

from __future__ import annotations

import ipaddress
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse


CANARY_MARK = "CODECHAT_SANDBOX_OK"
_PROBE_LOCK = threading.Lock()
_CACHED: Optional["SandboxStatus"] = None
_PROBING = False

_WINDOWS_DETAIL = (
    "Windows network isolation is not verified. A no-capability AppContainer can "
    "block sockets, but git and Python cannot run against a workspace unless "
    "CodeChat changes ACLs on the workspace, the Python install, and other user "
    "folders, and creating an AppContainer profile writes persistent state outside "
    "the temp directory and the CodeChat data directory. Private chats still run "
    "shell commands with a warning banner; recognized network commands are refused."
)

_SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL")
_PROXY_NAMES = {
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "FTP_PROXY",
    "SOCKS_PROXY",
    "SOCKS5_PROXY",
    "WS_PROXY",
    "WSS_PROXY",
    "REQUESTS_PROXY",
}
_CREDENTIAL_NAMES = {
    "SSH_AUTH_SOCK",
    "SSH_AGENT_PID",
    "GPG_AGENT_INFO",
    "AWS_SESSION_TOKEN",
    "AWS_SECURITY_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "DOCKER_AUTH_CONFIG",
    "NPM_CONFIG_AUTH",
}

_LOOPBACK_HOSTS = {"localhost", "localhost.", "127.0.0.1", "::1", "[::1]"}
_URL_RE = re.compile(r"(?i)\b(?:https?|ftp|git|ssh)://[^\s'\"<>]+")
_GIT_SSH_RE = re.compile(r"(?i)\bgit@([A-Za-z0-9._-]+):")

_NETWORK_COMMANDS = {
    "curl": "curl can open network connections",
    "wget": "wget can open network connections",
    "invoke-webrequest": "Invoke-WebRequest can open network connections",
    "iwr": "Invoke-WebRequest can open network connections",
    "invoke-restmethod": "Invoke-RestMethod can open network connections",
    "irm": "Invoke-RestMethod can open network connections",
    "start-bitstransfer": "Start-BitsTransfer can open network connections",
    "ssh": "ssh can open network connections",
    "scp": "scp can open network connections",
    "sftp": "sftp can open network connections",
    "ftp": "ftp can open network connections",
    "nc": "nc can open network connections",
    "ncat": "nc can open network connections",
    "netcat": "nc can open network connections",
    "npx": "npx can download packages",
}

_GIT_NET = {"push", "pull", "fetch", "clone", "ls-remote"}
_INSTALL_VERBS = {
    "pip": {"install", "download"},
    "pip3": {"install", "download"},
    "npm": {"install", "i", "add", "ci", "update"},
    "yarn": {"install", "add", "upgrade"},
    "pnpm": {"install", "i", "add", "update"},
    "cargo": {"install", "fetch"},
    "go": {"get", "install"},
    "apt": {"install", "update", "upgrade"},
    "apt-get": {"install", "update", "upgrade"},
    "brew": {"install", "upgrade", "update"},
    "winget": {"install", "upgrade"},
    "choco": {"install", "upgrade"},
}
_WRAPPERS = {"powershell", "pwsh", "powershell_ise", "cmd"}
_PYTHON_NAMES = {"python", "python3", "py", "python3.11", "python3.12", "python3.13"}


@dataclass(frozen=True)
class SandboxStatus:
    verified: bool
    backend: Optional[str]
    detail: str


def probe(force: bool = False) -> SandboxStatus:
    """Return a cached sandbox verdict after a real local canary."""
    global _CACHED
    with _PROBE_LOCK:
        if _CACHED is not None and not force:
            return _CACHED
        _CACHED = _probe_uncached()
        return _CACHED


def wrap_command(command: str, workspace, env: dict) -> Tuple[List[str], dict]:
    """Return Popen args that run command with no network, or raise if unverified."""
    status = probe()
    if not status.verified and not _PROBING:
        raise RuntimeError(status.detail or "Network isolation is not verified")
    if not command or not str(command).strip():
        raise ValueError("Command is required")
    cwd = Path(workspace).resolve() if workspace else Path.cwd()
    if not cwd.is_dir():
        raise ValueError("Workspace directory is required to run commands")
    cleaned = scrub_env(env or {})
    backend = status.backend or _select_backend()
    if backend == "bubblewrap":
        args = _bwrap_args(str(command), cwd)
    elif backend == "sandbox-exec":
        args = _sandbox_exec_args(str(command), cwd)
    else:
        raise RuntimeError(status.detail or "Network isolation is not verified")
    kwargs = {
        "cwd": str(cwd),
        "env": cleaned,
        "shell": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return args, kwargs


def scrub_env(env: dict) -> dict:
    """Drop secrets, credentials, and proxy variables; keep shell and tool paths."""
    cleaned = {}
    for key, value in dict(env or {}).items():
        if _is_sensitive_name(str(key)):
            continue
        cleaned[key] = value
    return cleaned


def network_command_reason(command: str, extra_patterns: Iterable[str] = ()) -> Optional[str]:
    """Best-effort detector for commands that reach the network."""
    text = command or ""
    if not text.strip():
        return None
    for pattern in extra_patterns or ():
        if pattern and re.search(pattern, text, re.IGNORECASE):
            return f"Command matches blocked pattern: {pattern}"
    for segment in _iter_segments(text):
        reason = _segment_reason(segment)
        if reason:
            return reason
    url_reason = _url_reason(text)
    if url_reason:
        return url_reason
    ssh_match = _GIT_SSH_RE.search(text)
    if ssh_match and not _is_loopback_host(ssh_match.group(1)):
        return f"git SSH remote {ssh_match.group(1)} is not loopback"
    return None


def _is_sensitive_name(name: str) -> bool:
    upper = name.upper()
    if upper in _PROXY_NAMES or upper in _CREDENTIAL_NAMES:
        return True
    if upper.endswith("_PROXY"):
        return True
    return any(marker in upper for marker in _SECRET_MARKERS)


def _probe_uncached() -> SandboxStatus:
    global _PROBING
    if os.name == "nt":
        return SandboxStatus(False, None, _WINDOWS_DETAIL)
    backend = _select_backend()
    if backend is None:
        if sys.platform == "darwin":
            detail = "macOS sandbox-exec was not found, so network isolation is not verified."
        elif sys.platform.startswith("linux"):
            detail = "Linux bubblewrap (bwrap) was not found, so network isolation is not verified."
        else:
            detail = f"No sandbox backend is available on {sys.platform}."
        return SandboxStatus(False, None, detail)
    _PROBING = True
    try:
        return _run_canary(backend)
    except Exception as exc:
        return SandboxStatus(False, backend, f"{backend} canary failed: {exc}")
    finally:
        _PROBING = False


def _select_backend() -> Optional[str]:
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "bubblewrap"
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "sandbox-exec"
    return None


def _run_canary(backend: str) -> SandboxStatus:
    listeners = _bind_local_listeners()
    try:
        if not listeners:
            return SandboxStatus(False, backend, "Could not bind a local canary listener.")
        for host, port, _sock in listeners:
            if not _unsandboxed_connect(host, port):
                return SandboxStatus(
                    False,
                    backend,
                    f"Canary listener on {host}:{port} did not accept a local connection.",
                )
        with tempfile.TemporaryDirectory(prefix="codechat-sandbox-") as tmp:
            workspace = Path(tmp)
            marker = _sandboxed_run(
                f"{_python_exe()} -c \"print('{CANARY_MARK}')\"",
                workspace,
            )
            if marker.returncode != 0 or CANARY_MARK not in (marker.stdout or ""):
                detail = (marker.stderr or marker.stdout or "no output").strip()
                return SandboxStatus(
                    False,
                    backend,
                    f"{backend} could not run a command inside the sandbox: {detail}",
                )
            git_result = _sandboxed_run("git --version", workspace)
            py_result = _sandboxed_run(f"{_python_exe()} --version", workspace)
            if git_result.returncode != 0:
                return SandboxStatus(
                    False,
                    backend,
                    f"{backend} blocked git, so the sandbox is not usable: {(git_result.stderr or git_result.stdout or '').strip()}",
                )
            if py_result.returncode != 0:
                return SandboxStatus(
                    False,
                    backend,
                    f"{backend} blocked Python, so the sandbox is not usable: {(py_result.stderr or py_result.stdout or '').strip()}",
                )
            for host, port, _sock in listeners:
                blocked = _sandboxed_run(_connect_script(host, port), workspace)
                if blocked.returncode == 0:
                    return SandboxStatus(
                        False,
                        backend,
                        f"{backend} canary reached {host}:{port}; network isolation failed.",
                    )
        targets = ", ".join(f"{host}:{port}" for host, port, _sock in listeners)
        return SandboxStatus(
            True,
            backend,
            f"{backend} blocked local canary connections to {targets} and ran git and Python.",
        )
    finally:
        for _host, _port, sock in listeners:
            try:
                sock.close()
            except OSError:
                pass


def _bind_local_listeners() -> List[Tuple[str, int, socket.socket]]:
    hosts = ["127.0.0.1"]
    lan = _non_loopback_ipv4()
    if lan:
        hosts.append(lan)
    listeners = []
    for host in hosts:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, 0))
            sock.listen(8)
            sock.settimeout(0.5)
        except OSError:
            sock.close()
            continue
        port = int(sock.getsockname()[1])
        thread = threading.Thread(target=_accept_loop, args=(sock,), daemon=True)
        thread.start()
        listeners.append((host, port, sock))
    return listeners


def _accept_loop(sock: socket.socket) -> None:
    while True:
        try:
            conn, _addr = sock.accept()
        except OSError:
            return
        try:
            conn.close()
        except OSError:
            pass


def _unsandboxed_connect(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def _non_loopback_ipv4() -> Optional[str]:
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM):
            address = info[4][0]
            ip = ipaddress.ip_address(address)
            if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
                continue
            return address
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(None, 0, socket.AF_INET, socket.SOCK_DGRAM, 0, socket.AI_PASSIVE):
            address = info[4][0]
            ip = ipaddress.ip_address(address)
            if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
                continue
            return address
    except OSError:
        return None
    return None


def _python_exe() -> str:
    return sys.executable or "python"


def _connect_script(host: str, port: int) -> str:
    code = (
        "import socket,sys\n"
        f"s=socket.socket(); s.settimeout(2)\n"
        f"r=s.connect_ex(({host!r},{int(port)}))\n"
        "sys.exit(0 if r==0 else 1)\n"
    )
    return f"{_python_exe()} -c {shlex.quote(code)}"


def _sandboxed_run(command: str, workspace: Path) -> subprocess.CompletedProcess:
    args, kwargs = wrap_command(command, workspace, os.environ.copy())
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
        **kwargs,
    )


def _bwrap_args(command: str, workspace: Path) -> List[str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("bubblewrap (bwrap) is not available")
    root = str(workspace)
    bash = shutil.which("bash") or "/bin/bash"
    return [
        bwrap,
        "--die-with-parent",
        "--unshare-net",
        "--ro-bind", "/", "/",
        "--bind", root, root,
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--chdir", root,
        "--",
        bash, "-lc", command,
    ]


def _sandbox_exec_args(command: str, workspace: Path) -> List[str]:
    exe = shutil.which("sandbox-exec")
    if not exe:
        raise RuntimeError("sandbox-exec is not available")
    root = str(workspace).replace("\\", "\\\\").replace('"', '\\"')
    profile = (
        "(version 1)"
        "(allow default)"
        "(deny network*)"
        "(deny file-write*)"
        f'(allow file-write* (subpath "{root}"))'
        '(allow file-write* (subpath "/tmp"))'
        '(allow file-write* (subpath "/private/tmp"))'
        '(allow file-write* (subpath "/private/var/tmp"))'
        '(allow file-write* (subpath "/private/var/folders"))'
    )
    bash = shutil.which("bash") or "/bin/bash"
    return [exe, "-p", profile, bash, "-lc", command]


def _iter_segments(command: str) -> Iterable[str]:
    for piece in _split_chain(command):
        piece = piece.strip()
        if not piece:
            continue
        inner = _unwrap_wrapper(piece)
        if inner is not None and inner != piece:
            yield from _iter_segments(inner)
            continue
        yield piece


def _split_chain(command: str) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    quote = ""
    i = 0
    text = command or ""
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in {"'", '"'}:
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if text.startswith("&&", i) or text.startswith("||", i):
            parts.append("".join(buf))
            buf = []
            i += 2
            continue
        if ch in {";", "|", "\n"}:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf))
    return parts


def _tokenize(segment: str) -> List[str]:
    try:
        return shlex.split(segment, posix=os.name != "nt")
    except ValueError:
        return segment.split()


def _basename(token: str) -> str:
    raw = token.strip().strip('"').strip("'")
    name = Path(raw.replace("\\", "/")).name.lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if name.endswith(".cmd") or name.endswith(".bat"):
        name = name.rsplit(".", 1)[0]
    return name


def _unwrap_wrapper(segment: str) -> Optional[str]:
    tokens = _tokenize(segment)
    if not tokens:
        return None
    index = 0
    while index < len(tokens) and _is_env_assign(tokens[index]):
        index += 1
    if index >= len(tokens):
        return None
    name = _basename(tokens[index])
    if name not in _WRAPPERS:
        return None
    rest = tokens[index + 1 :]
    if name == "cmd":
        for i, token in enumerate(rest):
            flag = token.lower().lstrip("-/")
            if flag in {"c", "k"} and i + 1 < len(rest):
                return " ".join(rest[i + 1 :])
        return None
    i = 0
    while i < len(rest):
        flag = rest[i].lower().lstrip("-/")
        if flag in {"command", "c"} and i + 1 < len(rest):
            inner = rest[i + 1] if len(rest) == i + 2 else " ".join(rest[i + 1 :])
            return inner.strip().strip('"').strip("'")
        if flag in {"encodedcommand", "enc", "e"}:
            return None
        if flag in {"file", "f"} and i + 1 < len(rest):
            return None
        i += 1
    if rest and not rest[0].startswith("-"):
        return " ".join(rest)
    return None


def _is_env_assign(token: str) -> bool:
    if "=" not in token or token.startswith("-"):
        return False
    key = token.split("=", 1)[0]
    return bool(key) and key.replace("_", "").isalnum()


def _segment_reason(segment: str) -> Optional[str]:
    tokens = _tokenize(segment)
    if not tokens:
        return None
    index = 0
    while index < len(tokens) and (_is_env_assign(tokens[index]) or tokens[index] in {"sudo", "command", "time", "nohup"}):
        index += 1
    if index >= len(tokens):
        return None
    name = _basename(tokens[index])
    args = tokens[index + 1 :]
    if name in _NETWORK_COMMANDS:
        return _NETWORK_COMMANDS[name]
    if name == "certutil" and any(arg.lower().lstrip("-/") == "urlcache" for arg in args):
        return "certutil -urlcache can download files"
    if name == "git":
        sub = _git_subcommand(args)
        if sub in _GIT_NET:
            return f"git {sub} uses the network"
    if name in _PYTHON_NAMES:
        module = _python_module(args)
        if module in _INSTALL_VERBS and _has_install_verb(args, _INSTALL_VERBS[module], module_mode=True):
            return f"{module} install uses the network"
    if name in _INSTALL_VERBS and _has_install_verb(args, _INSTALL_VERBS[name]):
        return f"{name} install uses the network"
    if name == "docker":
        sub = _first_non_flag(args)
        if sub in {"pull", "push"}:
            return f"docker {sub} uses the network"
    return None


def _git_subcommand(args: Sequence[str]) -> Optional[str]:
    i = 0
    while i < len(args):
        token = args[i]
        if token in {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}:
            i += 2
            continue
        if token.startswith("-"):
            i += 1
            continue
        return token.lower()
    return None


def _python_module(args: Sequence[str]) -> Optional[str]:
    i = 0
    while i < len(args):
        token = args[i]
        if token == "-m" and i + 1 < len(args):
            return _basename(args[i + 1])
        if token.startswith("-"):
            i += 1
            continue
        return None
    return None


def _has_install_verb(args: Sequence[str], verbs: Sequence[str], module_mode: bool = False) -> bool:
    i = 0
    seen_module = not module_mode
    while i < len(args):
        token = args[i]
        lower = token.lower()
        if module_mode and not seen_module:
            if token == "-m":
                seen_module = True
                i += 2
                continue
            i += 1
            continue
        if lower.startswith("-"):
            i += 1
            continue
        return lower in verbs
    return False


def _first_non_flag(args: Sequence[str]) -> Optional[str]:
    for token in args:
        if not token.startswith("-"):
            return token.lower()
    return None


def _url_reason(command: str) -> Optional[str]:
    for match in _URL_RE.finditer(command or ""):
        parsed = urlparse(match.group(0))
        host = parsed.hostname or ""
        if host and not _is_loopback_host(host):
            return f"URL host {host} is not loopback"
    return None


def _is_loopback_host(host: str) -> bool:
    value = (host or "").strip().strip("[]").rstrip(".").lower()
    if value in _LOOPBACK_HOSTS or value == "::1":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False
