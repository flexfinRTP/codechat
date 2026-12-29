"""MCP client manager: config, approvals, stdio and Streamable HTTP sessions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from paths import data_root
from policy import ChatPolicy, PolicyError
from registry import ToolSpec

CONFIG_NAME = "mcp.json"
APPROVALS_NAME = "mcp_approvals.json"
CONNECT_TIMEOUT = 30.0
CALL_TIMEOUT = 60.0
LIST_TIMEOUT = 30.0
TOOLS_CACHE_TTL = 45.0
SHUTDOWN_TIMEOUT = 15.0
MAX_RESULT_CHARS = 50_000
MAX_TOOL_NAME = 64
SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_]+")

_BASE_ENV_WIN = (
    "APPDATA",
    "COMSPEC",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "PATH",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERNAME",
    "USERPROFILE",
    "WINDIR",
)
_BASE_ENV_POSIX = ("HOME", "LANG", "LC_ALL", "LOGNAME", "PATH", "SHELL", "TERM", "TMPDIR", "USER")


class McpError(Exception):
    """Raised for MCP manager configuration or runtime failures."""


class McpManager:
    def __init__(self, data_dir: str | os.PathLike[str] | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else Path(data_root())
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._config_path = self.data_dir / CONFIG_NAME
        self._approvals_path = self.data_dir / APPROVALS_NAME
        self._lock = threading.RLock()
        self._runtime: dict[tuple[str, str], dict[str, Any]] = {}
        self._sessions: dict[tuple[str, str], "_Session"] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._loop_ready = threading.Event()
        self._closed = False
        self._tool_cache: dict[tuple[str, str], tuple[str, float, list[dict[str, Any]]]] = {}

    def list_servers(self) -> list[dict[str, Any]]:
        with self._lock:
            servers = self._read_config()
            approvals = self._read_approvals()
            rows = []
            for name in sorted(servers):
                cfg = servers[name]
                runtime = self._combined_runtime(name)
                approval = approvals.get(name) or {}
                config_hash = _config_hash(cfg)
                approved = bool(approval) and approval.get("config_hash") == config_hash
                transport = _transport_of(cfg)
                row: dict[str, Any] = {
                    "name": name,
                    "transport": transport,
                    "approved": approved,
                    "status": runtime.get("status") or ("approved" if approved else "unapproved"),
                    "error": runtime.get("error"),
                    "tools": list(runtime.get("tools") or approval.get("tool_names") or []),
                    "changed": bool(runtime.get("changed") or (approval and approval.get("config_hash") != config_hash)),
                }
                if transport == "stdio":
                    row["command_line"] = _command_line(cfg)
                else:
                    row["url"] = str(cfg.get("url") or "")
                rows.append(row)
            return rows

    def add_server(self, name: str, cfg: dict) -> dict[str, Any]:
        name = _validate_name(name)
        cleaned = _validate_config(cfg)
        with self._lock:
            servers = self._read_config()
            servers[name] = cleaned
            self._write_config(servers)
            self._drop_runtime(name)
        self._invalidate_tools(name)
        self._close_server_sessions(name)
        return {"ok": True, "name": name}

    def remove_server(self, name: str) -> dict[str, Any]:
        name = str(name or "").strip()
        with self._lock:
            servers = self._read_config()
            if name not in servers:
                raise McpError(f"unknown server: {name}")
            del servers[name]
            self._write_config(servers)
            approvals = self._read_approvals()
            approvals.pop(name, None)
            self._write_approvals(approvals)
            self._drop_runtime(name)
        self._invalidate_tools(name)
        self._close_server_sessions(name)
        return {"ok": True, "name": name}

    def approve(self, name: str, policy: ChatPolicy) -> dict[str, Any]:
        name = str(name or "").strip()
        with self._lock:
            servers = self._read_config()
            if name not in servers:
                raise McpError(f"unknown server: {name}")
            cfg = dict(servers[name])
        blocked = _launch_block_reason(cfg, policy)
        if blocked:
            self._set_runtime(name, _mode_key(policy), status="blocked", error=blocked, tools=[], changed=False)
            raise PolicyError(blocked)
        self._invalidate_tools(name)
        tools = self._connect_and_list(name, cfg, policy)
        with self._lock:
            self._tool_cache[self._cache_key(name, policy)] = (_config_hash(cfg), time.monotonic(), tools)
        pins = {tool["name"]: tool["hash"] for tool in tools}
        with self._lock:
            approvals = self._read_approvals()
            approvals[name] = {
                "config_hash": _config_hash(cfg),
                "tools": pins,
                "tool_names": [tool["name"] for tool in tools],
            }
            self._write_approvals(approvals)
        self._set_runtime(
            name,
            _mode_key(policy),
            status="connected",
            error=None,
            tools=[tool["name"] for tool in tools],
            changed=False,
            live_tools=tools,
        )
        return {"ok": True, "name": name, "tools": [tool["name"] for tool in tools]}

    def revoke(self, name: str) -> dict[str, Any]:
        name = str(name or "").strip()
        with self._lock:
            approvals = self._read_approvals()
            approvals.pop(name, None)
            self._write_approvals(approvals)
            self._drop_runtime(name)
        self._invalidate_tools(name)
        self._close_server_sessions(name)
        return {"ok": True, "name": name}

    def tool_specs(self, policy: ChatPolicy) -> list[ToolSpec]:
        specs: list[ToolSpec] = []
        used_names: set[str] = set()
        with self._lock:
            servers = self._read_config()
            approvals = self._read_approvals()
        for name in sorted(servers):
            cfg = servers[name]
            approval = approvals.get(name)
            if not approval or approval.get("config_hash") != _config_hash(cfg):
                continue
            blocked = _launch_block_reason(cfg, policy)
            mode = _mode_key(policy)
            if blocked:
                self._set_runtime(name, mode, status="blocked", error=blocked, tools=[], changed=False)
                continue
            try:
                live = self._ensure_tools(name, cfg, policy)
            except Exception as exc:
                self._set_runtime(name, mode, status="error", error=str(exc), tools=[], changed=False)
                continue
            pinned = approval.get("tools") or {}
            drifted = False
            advertised: list[str] = []
            live_by_name = {tool["name"]: tool for tool in live}
            for tool_name, pin in pinned.items():
                current = live_by_name.get(tool_name)
                if current is None or current["hash"] != pin:
                    drifted = True
                    continue
                advertised.append(tool_name)
            for tool_name in live_by_name:
                if tool_name not in pinned:
                    drifted = True
            self._set_runtime(
                name,
                mode,
                status="changed" if drifted else "connected",
                error=None,
                tools=advertised,
                changed=drifted,
                live_tools=live,
            )
            needs_network = _needs_network(cfg)
            for tool_name in advertised:
                tool = live_by_name[tool_name]
                public = _public_tool_name(name, tool_name, used_names)
                specs.append(
                    ToolSpec(
                        name=public,
                        description=tool.get("description") or f"MCP tool {tool_name} on {name}",
                        parameters=tool.get("input_schema") or {"type": "object", "properties": {}},
                        handler=self._make_handler(name, tool_name, policy),
                        source="mcp",
                        read_only=bool(tool.get("read_only")),
                        network=needs_network,
                    )
                )
        return specs

    def shutdown(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            loop = self._loop
            thread = self._thread
            self._closed = True
        if loop is not None and loop.is_running():
            async def _close_all() -> None:
                for session in sessions:
                    await session.close()

            try:
                fut = asyncio.run_coroutine_threadsafe(_close_all(), loop)
                fut.result(SHUTDOWN_TIMEOUT)
            except Exception:
                pass
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=SHUTDOWN_TIMEOUT)
        with self._lock:
            self._loop = None
            self._thread = None
            self._closed = False
            self._loop_ready.clear()

    def _make_handler(self, server: str, tool: str, policy: ChatPolicy) -> Callable[[dict], dict]:
        def handler(arguments: dict) -> dict:
            return self._call_tool(server, tool, arguments or {}, policy)

        return handler

    def _call_tool(self, server: str, tool: str, arguments: dict, policy: ChatPolicy) -> dict:
        with self._lock:
            servers = self._read_config()
            approvals = self._read_approvals()
            cfg = servers.get(server)
            approval = approvals.get(server)
        if cfg is None:
            return {"ok": False, "error": f"unknown server: {server}", "untrusted": True}
        if not approval or approval.get("config_hash") != _config_hash(cfg):
            return {"ok": False, "error": "server is not approved", "untrusted": True}
        blocked = _launch_block_reason(cfg, policy)
        if blocked:
            return {"ok": False, "error": blocked, "untrusted": True}
        try:
            live = self._ensure_tools(server, cfg, policy)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "untrusted": True}
        pinned = (approval.get("tools") or {}).get(tool)
        current = next((item for item in live if item["name"] == tool), None)
        if pinned is None or current is None or current["hash"] != pinned:
            self._set_runtime(server, _mode_key(policy), status="changed", error=None, changed=True)
            return {"ok": False, "error": "tool definition changed; re-approve the server", "untrusted": True}
        session = self._session_for(server, cfg, policy)
        try:
            result = session.call_tool(tool, arguments, CALL_TIMEOUT)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "untrusted": True}
        return _bound_result(result)

    def _connect_and_list(self, name: str, cfg: dict, policy: ChatPolicy) -> list[dict[str, Any]]:
        session = self._session_for(name, cfg, policy)
        tools = session.list_tools(LIST_TIMEOUT)
        return [_tool_record(tool) for tool in tools]

    def _cache_key(self, name: str, policy: ChatPolicy) -> tuple[str, str]:
        return (name, _mode_key(policy))

    def _invalidate_tools(self, name: str) -> None:
        with self._lock:
            for key in [item for item in self._tool_cache if item[0] == name]:
                self._tool_cache.pop(key, None)

    def _ensure_tools(self, name: str, cfg: dict, policy: ChatPolicy) -> list[dict[str, Any]]:
        key = self._cache_key(name, policy)
        config_hash = _config_hash(cfg)
        now = time.monotonic()
        with self._lock:
            cached = self._tool_cache.get(key)
        if cached and cached[0] == config_hash and now - cached[1] < TOOLS_CACHE_TTL:
            return [dict(item) for item in cached[2]]
        session = self._session_for(name, cfg, policy)
        tools = [_tool_record(tool) for tool in session.list_tools(LIST_TIMEOUT)]
        with self._lock:
            self._tool_cache[key] = (config_hash, now, tools)
        return [dict(item) for item in tools]

    def _session_for(self, name: str, cfg: dict, policy: ChatPolicy) -> "_Session":
        key = (name, _mode_key(policy))
        with self._lock:
            existing = self._sessions.get(key)
            if existing is not None and existing.alive:
                return existing
        session = _Session(self, name, cfg, policy)
        session.start()
        with self._lock:
            previous = self._sessions.get(key)
            self._sessions[key] = session
        if previous is not None and previous is not session:
            previous.close_sync()
        return session

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            self._loop_ready.clear()
            loop = asyncio.new_event_loop()

            def runner() -> None:
                asyncio.set_event_loop(loop)
                self._loop_ready.set()
                loop.run_forever()
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()

            thread = threading.Thread(target=runner, name="codechat-mcp", daemon=True)
            self._loop = loop
            self._thread = thread
            thread.start()
        if not self._loop_ready.wait(5):
            raise McpError("MCP event loop failed to start")
        return loop

    def run_coro(self, coro: Any, timeout: float) -> Any:
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout)

    def _read_config(self) -> dict[str, dict]:
        if not self._config_path.is_file():
            return {}
        try:
            payload = json.loads(self._config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise McpError(f"invalid mcp.json: {exc}") from exc
        servers = payload.get("mcpServers") if isinstance(payload, dict) else None
        if not isinstance(servers, dict):
            return {}
        cleaned: dict[str, dict] = {}
        for name, cfg in servers.items():
            if isinstance(name, str) and isinstance(cfg, dict):
                cleaned[name] = cfg
        return cleaned

    def _write_config(self, servers: dict[str, dict]) -> None:
        payload = {"mcpServers": servers}
        _atomic_write(self._config_path, payload)

    def _read_approvals(self) -> dict[str, dict]:
        if not self._approvals_path.is_file():
            return {}
        try:
            payload = json.loads(self._approvals_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        servers = payload.get("servers") if isinstance(payload, dict) else None
        return servers if isinstance(servers, dict) else {}

    def _write_approvals(self, approvals: dict[str, dict]) -> None:
        _atomic_write(self._approvals_path, {"servers": approvals})

    def _set_runtime(self, name: str, mode: str, **fields: Any) -> None:
        with self._lock:
            current = dict(self._runtime.get((name, mode)) or {})
            current.update(fields)
            self._runtime[(name, mode)] = current

    def _combined_runtime(self, name: str) -> dict[str, Any]:
        rows = [value for (server, _mode), value in self._runtime.items() if server == name]
        if not rows:
            return {}
        changed = any(row.get("changed") for row in rows)
        error = next((row.get("error") for row in rows if row.get("error")), None)
        status = next((row.get("status") for row in rows if row.get("status") == "connected"), None)
        if status is None:
            status = rows[-1].get("status")
        tools: list[str] = []
        for row in rows:
            for tool in row.get("tools") or []:
                if tool not in tools:
                    tools.append(tool)
        return {"status": status, "error": error, "tools": tools, "changed": changed}

    def _drop_runtime(self, name: str) -> None:
        for key in [item for item in self._runtime if item[0] == name]:
            self._runtime.pop(key, None)
        for key in [item for item in self._tool_cache if item[0] == name]:
            self._tool_cache.pop(key, None)

    def _close_server_sessions(self, name: str) -> None:
        with self._lock:
            keys = [key for key in self._sessions if key[0] == name]
            sessions = [self._sessions.pop(key) for key in keys]
        for session in sessions:
            session.close_sync()


class _Session:
    def __init__(self, manager: McpManager, name: str, cfg: dict, policy: ChatPolicy) -> None:
        self.manager = manager
        self.name = name
        self.cfg = cfg
        self.policy = policy
        self.alive = False
        self._client = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._task_future = None

    def start(self) -> None:
        loop = self.manager._ensure_loop()
        self._task_future = asyncio.run_coroutine_threadsafe(self._run(), loop)
        if not self._ready.wait(CONNECT_TIMEOUT + 5):
            self.close_sync()
            raise McpError(f"timed out connecting to MCP server {self.name}")
        if self._error is not None:
            raise McpError(str(self._error))
        if not self.alive:
            raise McpError(f"MCP server {self.name} failed to start")

    async def _run(self) -> None:
        self._stop = asyncio.Event()
        try:
            client = await _open_client(self.cfg, self.policy)
            self._client = client
            self.alive = True
            self._ready.set()
            await self._stop.wait()
        except Exception as exc:
            self._error = exc
            self.alive = False
            self._ready.set()
        finally:
            client = self._client
            self._client = None
            self.alive = False
            if client is not None:
                try:
                    await client.__aexit__(None, None, None)
                except Exception:
                    pass

    def list_tools(self, timeout: float) -> list[Any]:
        async def _list() -> list[Any]:
            client = self._client
            if client is None:
                raise McpError(f"MCP server {self.name} is not connected")
            tools: list[Any] = []
            cursor = None
            while True:
                result = await client.list_tools(cursor=cursor)
                tools.extend(result.tools)
                cursor = result.next_cursor
                if not cursor:
                    break
            return tools

        return self.manager.run_coro(_list(), timeout)

    def call_tool(self, name: str, arguments: dict, timeout: float) -> Any:
        async def _call() -> Any:
            client = self._client
            if client is None:
                raise McpError(f"MCP server {self.name} is not connected")
            return await client.call_tool(name, arguments, read_timeout_seconds=timeout)

        return self.manager.run_coro(_call(), timeout + 5)

    def close_sync(self) -> None:
        loop = self.manager._loop
        if loop is None or not loop.is_running():
            self.alive = False
            return

        async def _signal() -> None:
            if self._stop is not None:
                self._stop.set()

        try:
            asyncio.run_coroutine_threadsafe(_signal(), loop).result(5)
        except Exception:
            pass
        if self._task_future is not None:
            try:
                self._task_future.result(SHUTDOWN_TIMEOUT)
            except Exception:
                pass
        self.alive = False
        self._client = None

    async def close(self) -> None:
        if self._stop is not None:
            self._stop.set()
        self.alive = False


async def _open_client(cfg: dict, policy: ChatPolicy) -> Any:
    try:
        from mcp import Client, StdioServerParameters
    except ImportError as exc:
        raise McpError("mcp package is not installed") from exc

    transport = _transport_of(cfg)
    if transport == "stdio":
        params = _stdio_parameters(cfg, policy, StdioServerParameters)
        client = Client(params, read_timeout_seconds=CALL_TIMEOUT)
    else:
        url = _expand_vars(str(cfg.get("url") or ""))
        from netguard import check_url

        check_url(url, policy)
        headers = _expand_mapping(cfg.get("headers") or {})
        if headers:
            transport_cm = _http_transport(url, headers)
            client = Client(transport_cm, read_timeout_seconds=CALL_TIMEOUT)
        else:
            client = Client(url, read_timeout_seconds=CALL_TIMEOUT)
    await asyncio.wait_for(client.__aenter__(), CONNECT_TIMEOUT)
    return client


def _http_transport(url: str, headers: dict[str, str]) -> Any:
    from contextlib import asynccontextmanager

    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    @asynccontextmanager
    async def transport():
        async with create_mcp_http_client(headers=headers) as http:
            async with streamable_http_client(url, http_client=http) as streams:
                yield streams

    return transport()


def _stdio_parameters(cfg: dict, policy: ChatPolicy, stdio_cls: Any) -> Any:
    command = _resolve_command(_expand_vars(str(cfg.get("command") or "")))
    args = [_expand_vars(str(item)) for item in (cfg.get("args") or [])]
    configured_env = _expand_mapping(cfg.get("env") or {})
    child_env = _child_env(cfg.get("env") or {})
    cwd = cfg.get("cwd")
    if policy.is_private:
        import sandbox

        command_line = _join_command([command, *args])
        wrapped_args, popen_kwargs = sandbox.wrap_command(command_line, os.getcwd(), child_env)
        if not wrapped_args:
            raise McpError("sandbox.wrap_command returned no arguments")
        command = str(wrapped_args[0])
        args = [str(item) for item in wrapped_args[1:]]
        if isinstance(popen_kwargs, dict):
            if popen_kwargs.get("env"):
                child_env = {str(k): str(v) for k, v in dict(popen_kwargs["env"]).items()}
                child_env.update(configured_env)
            if popen_kwargs.get("cwd"):
                cwd = popen_kwargs.get("cwd")
    return stdio_cls(command=command, args=args, env=child_env, cwd=cwd)


def _launch_block_reason(cfg: dict, policy: ChatPolicy) -> str | None:
    transport = _transport_of(cfg)
    local_only = bool(getattr(policy, "local_only_install", False))
    if transport == "http":
        if local_only:
            return "local-only install cannot start remote MCP servers"
        if policy.is_private or not policy.allows_remote_mcp:
            return "private mode cannot start remote MCP servers"
        url = _expand_vars(str(cfg.get("url") or ""))
        try:
            from netguard import check_url

            check_url(url, policy)
        except Exception as exc:
            return str(exc)
        return None
    if policy.is_private:
        import sandbox

        probe = sandbox.probe()
        if not getattr(probe, "verified", False):
            detail = getattr(probe, "detail", "") or "sandbox is not verified"
            return f"private mode requires a verified sandbox to start MCP servers ({detail})"
    return None


def _needs_network(cfg: dict) -> bool:
    if _transport_of(cfg) == "http":
        return True
    if "network" in cfg:
        return bool(cfg.get("network"))
    return False


def _transport_of(cfg: dict) -> str:
    if cfg.get("url"):
        return "http"
    return "stdio"


def _validate_name(name: str) -> str:
    name = str(name or "").strip()
    if not SERVER_NAME_RE.fullmatch(name):
        raise McpError("server name must be 1-64 characters of letters, digits, '.', '_' or '-'")
    return name


def _validate_config(cfg: dict) -> dict:
    if not isinstance(cfg, dict):
        raise McpError("server config must be an object")
    has_command = bool(str(cfg.get("command") or "").strip())
    has_url = bool(str(cfg.get("url") or "").strip())
    if has_command == has_url:
        raise McpError("server config must have either command or url")
    cleaned: dict[str, Any] = {}
    if has_command:
        cleaned["command"] = str(cfg.get("command")).strip()
        args = cfg.get("args") or []
        if not isinstance(args, list) or any(not isinstance(item, (str, int, float)) for item in args):
            raise McpError("args must be a list of strings")
        cleaned["args"] = [str(item) for item in args]
        env = cfg.get("env") or {}
        if env and (not isinstance(env, dict) or any(not isinstance(k, str) for k in env)):
            raise McpError("env must be an object of string keys")
        cleaned["env"] = {str(k): str(v) for k, v in dict(env).items()}
        if cfg.get("cwd"):
            cleaned["cwd"] = str(cfg.get("cwd"))
    else:
        url = str(cfg.get("url")).strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            raise McpError("url must be http or https")
        cleaned["url"] = url
        headers = cfg.get("headers") or {}
        if headers and (not isinstance(headers, dict) or any(not isinstance(k, str) for k in headers)):
            raise McpError("headers must be an object of string keys")
        cleaned["headers"] = {str(k): str(v) for k, v in dict(headers).items()}
    if "network" in cfg:
        cleaned["network"] = bool(cfg.get("network"))
    return cleaned


def _child_env(configured: dict) -> dict[str, str]:
    keys = _BASE_ENV_WIN if os.name == "nt" else _BASE_ENV_POSIX
    base = {key: os.environ[key] for key in keys if os.environ.get(key)}
    try:
        import sandbox

        base = sandbox.scrub_env(base)
    except Exception:
        pass
    expanded = _expand_mapping(configured)
    child = dict(base)
    child.update(expanded)
    return child


def _expand_mapping(values: dict) -> dict[str, str]:
    return {str(key): _expand_vars(str(value)) for key, value in dict(values).items()}


def _expand_vars(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        return os.environ.get(match.group(1), "")

    return ENV_REF_RE.sub(replace, value)


def _resolve_command(command: str) -> str:
    if not command:
        raise McpError("command is required")
    if os.path.isabs(command) or os.sep in command or (os.altsep and os.altsep in command):
        return command
    found = shutil.which(command)
    if found:
        return found
    if sys.platform == "win32":
        for ext in (".cmd", ".bat", ".exe", ".com"):
            found = shutil.which(command + ext)
            if found:
                return found
        try:
            from mcp.os.win32.utilities import get_windows_executable_command

            return get_windows_executable_command(command)
        except Exception:
            return command
    return command


def _command_line(cfg: dict) -> str:
    command = str(cfg.get("command") or "")
    args = [str(item) for item in (cfg.get("args") or [])]
    return _join_command([command, *args])


def _join_command(parts: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(parts)
    import shlex

    return shlex.join(parts)


def _config_hash(cfg: dict) -> str:
    payload = {
        "command": cfg.get("command"),
        "args": cfg.get("args") or [],
        "env": cfg.get("env") or {},
        "cwd": cfg.get("cwd"),
        "url": cfg.get("url"),
        "headers": cfg.get("headers") or {},
        "network": cfg.get("network"),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _tool_record(tool: Any) -> dict[str, Any]:
    annotations = None
    if getattr(tool, "annotations", None) is not None:
        annotations = tool.annotations.model_dump(mode="json", by_alias=True, exclude_none=True)
    payload = {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.input_schema,
        "outputSchema": tool.output_schema,
        "annotations": annotations,
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    read_only = False
    if tool.annotations is not None and getattr(tool.annotations, "read_only_hint", None) is True:
        read_only = True
    return {
        "name": tool.name,
        "description": tool.description or "",
        "input_schema": tool.input_schema or {"type": "object", "properties": {}},
        "hash": digest,
        "read_only": read_only,
    }


def _public_tool_name(server: str, tool: str, used: set[str]) -> str:
    server_part = SAFE_NAME_RE.sub("_", server).strip("_") or "server"
    tool_part = SAFE_NAME_RE.sub("_", tool).strip("_") or "tool"
    raw = f"mcp__{server_part}__{tool_part}"
    if len(raw) > MAX_TOOL_NAME:
        digest = hashlib.sha256(f"{server}\0{tool}".encode("utf-8")).hexdigest()[:8]
        raw = raw[: MAX_TOOL_NAME - 9] + "_" + digest
    candidate = raw
    index = 2
    while candidate in used:
        suffix = f"_{index}"
        candidate = raw[: MAX_TOOL_NAME - len(suffix)] + suffix
        index += 1
    used.add(candidate)
    return candidate


def _bound_result(result: Any) -> dict[str, Any]:
    content = []
    for block in getattr(result, "content", None) or []:
        content.append(_json_safe(block.model_dump(mode="json", by_alias=True) if hasattr(block, "model_dump") else block))
    payload = {
        "ok": not bool(getattr(result, "is_error", False)),
        "untrusted": True,
        "is_error": bool(getattr(result, "is_error", False)),
        "content": content,
        "structured_content": _json_safe(getattr(result, "structured_content", None)),
    }
    encoded = json.dumps(payload, ensure_ascii=True, default=str)
    if len(encoded) > MAX_RESULT_CHARS:
        payload = {
            "ok": payload["ok"],
            "untrusted": True,
            "is_error": payload["is_error"],
            "truncated": True,
            "content": [{"type": "text", "text": encoded[:MAX_RESULT_CHARS] + "…[truncated]"}],
            "structured_content": None,
        }
    return payload


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump(mode="json", by_alias=True))
    return str(value)


def _mode_key(policy: ChatPolicy) -> str:
    return "private" if policy.is_private else "connected"


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
