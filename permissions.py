"""Allow / ask / deny rules and user-level tool hooks."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Union

from paths import data_root
from policy import ChatPolicy, PolicyError

HOOK_TIMEOUT_SECONDS = 15.0
_VALID_ACTIONS = frozenset({"allow", "ask", "deny"})
_BUILTIN_FILE_TOOLS = frozenset(
    {
        "list_dir",
        "read_file",
        "search",
        "write_file",
        "append_file",
        "apply_patch",
        "update_plan",
    }
)
DEFAULT_NETWORK_COMMAND_PATTERNS = (
    r"\bcurl(?:\.exe)?\b",
    r"\bwget(?:\.exe)?\b",
    r"\bInvoke-WebRequest\b",
    r"\bInvoke-RestMethod\b",
    r"\biwr\b",
    r"\bgit(?:\.exe)?\s+(?:push|pull|fetch|clone)\b",
    r"\b(?:pip|pip3|npm|pnpm|yarn|uv)(?:\.exe)?\s+install\b",
    r"\bconda(?:\.exe)?\s+install\b",
    r"\b(?:apt|apt-get|dnf|yum|brew)\s+install\b",
)


@dataclass(frozen=True)
class Decision:
    action: str  # 'allow'|'ask'|'deny'
    reason: str

    def __post_init__(self) -> None:
        if self.action not in _VALID_ACTIONS:
            raise PolicyError(f"Invalid permission action {self.action!r}")


@dataclass(frozen=True)
class _Rule:
    tool: str
    action: str
    args_pattern: Optional[re.Pattern]
    origin: str


@dataclass(frozen=True)
class _Hook:
    matcher: str
    command: str


def _as_path(value: Optional[Union[str, Path]]) -> Optional[Path]:
    if value is None:
        return None
    return Path(value)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _compile_pattern(pattern: str, *, field: str) -> re.Pattern:
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid {field} regex {pattern!r}: {exc}") from exc


def _parse_rules(raw_rules: Any, *, origin: str, allow_ok: bool) -> List[_Rule]:
    if raw_rules is None:
        return []
    if not isinstance(raw_rules, list):
        raise ValueError("permissions rules must be a list")
    parsed: List[_Rule] = []
    for index, item in enumerate(raw_rules):
        if not isinstance(item, dict):
            raise ValueError(f"permissions rule {index} must be an object")
        tool = item.get("tool")
        action = item.get("action")
        if not isinstance(tool, str) or not tool:
            raise ValueError(f"permissions rule {index} needs a tool glob")
        if action not in _VALID_ACTIONS:
            raise ValueError(f"permissions rule {index} has invalid action {action!r}")
        if not allow_ok and action == "allow":
            continue
        args_pattern = item.get("args_pattern")
        compiled = None
        if args_pattern is not None:
            if not isinstance(args_pattern, str):
                raise ValueError(f"permissions rule {index} args_pattern must be a string")
            compiled = _compile_pattern(args_pattern, field="args_pattern")
        parsed.append(_Rule(tool=tool, action=action, args_pattern=compiled, origin=origin))
    return parsed


def _parse_hooks(raw_hooks: Any) -> Dict[str, List[_Hook]]:
    result = {"pre_tool": [], "post_tool": []}
    if raw_hooks is None:
        return result
    if not isinstance(raw_hooks, dict):
        raise ValueError("permissions hooks must be an object")
    for phase in ("pre_tool", "post_tool"):
        items = raw_hooks.get(phase) or []
        if not isinstance(items, list):
            raise ValueError(f"hooks.{phase} must be a list")
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"hooks.{phase}[{index}] must be an object")
            matcher = item.get("matcher")
            command = item.get("command")
            if not isinstance(matcher, str) or not matcher:
                raise ValueError(f"hooks.{phase}[{index}] needs a matcher glob")
            if not isinstance(command, str) or not command.strip():
                raise ValueError(f"hooks.{phase}[{index}] needs a command")
            result[phase].append(_Hook(matcher=matcher, command=command))
    return result


def _parse_patterns(raw: Any) -> List[re.Pattern]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("network_command_patterns must be a list")
    compiled: List[re.Pattern] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item:
            raise ValueError(f"network_command_patterns[{index}] must be a non-empty string")
        compiled.append(_compile_pattern(item, field="network_command_patterns"))
    return compiled


def _args_json(args: Optional[Mapping[str, Any]]) -> str:
    payload = args if isinstance(args, Mapping) else {}
    return json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))


def _rule_matches(rule: _Rule, tool_name: str, args_text: str) -> bool:
    if not fnmatch.fnmatchcase(tool_name, rule.tool):
        return False
    if rule.args_pattern is None:
        return True
    return rule.args_pattern.search(args_text) is not None


def _hook_matches(hook: _Hook, tool_name: str) -> bool:
    return fnmatch.fnmatchcase(tool_name, hook.matcher)


def _kill_hook_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            text=True,
        )
    else:
        proc.kill()
    try:
        proc.wait(timeout=2)
    except Exception:
        pass


class Permissions:
    def __init__(
        self,
        data_dir: Optional[Union[str, Path]] = None,
        workspace: Optional[Union[str, Path]] = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else Path(data_root())
        self.workspace = _as_path(workspace)
        self.error: Optional[str] = None
        self.strict = False
        self.rules: List[_Rule] = []
        self.hooks: Dict[str, List[_Hook]] = {"pre_tool": [], "post_tool": []}
        self.network_command_patterns: List[re.Pattern] = [
            re.compile(pattern) for pattern in DEFAULT_NETWORK_COMMAND_PATTERNS
        ]
        self._load()

    def _load(self) -> None:
        user_path = self.data_dir / "permissions.json"
        try:
            if user_path.exists():
                payload = _read_json(user_path)
                if not isinstance(payload, dict):
                    raise ValueError("permissions.json must contain an object")
                self.rules.extend(_parse_rules(payload.get("rules"), origin="user", allow_ok=True))
                self.hooks = _parse_hooks(payload.get("hooks"))
                extra = _parse_patterns(payload.get("network_command_patterns"))
                self.network_command_patterns.extend(extra)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            self.strict = True
            self.error = f"Invalid user permissions.json: {exc}"
            self.rules = []
            self.hooks = {"pre_tool": [], "post_tool": []}
            return

        if self.workspace is None:
            return
        workspace_path = self.workspace / ".codechat" / "permissions.json"
        try:
            if not workspace_path.exists():
                return
            payload = _read_json(workspace_path)
            if not isinstance(payload, dict):
                raise ValueError("workspace permissions.json must contain an object")
            # Workspace config may only tighten: deny/ask rules and extra patterns.
            self.rules.extend(
                _parse_rules(payload.get("rules"), origin="workspace", allow_ok=False)
            )
            extra = _parse_patterns(payload.get("network_command_patterns"))
            self.network_command_patterns.extend(extra)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            self.strict = True
            self.error = f"Invalid workspace permissions.json: {exc}"

    def _matching_actions(self, tool_name: str, args_text: str) -> List[_Rule]:
        return [rule for rule in self.rules if _rule_matches(rule, tool_name, args_text)]

    def _command_text(self, args: Optional[Mapping[str, Any]]) -> str:
        if not isinstance(args, Mapping):
            return ""
        command = args.get("command")
        if command is None:
            return _args_json(args)
        return str(command)

    def _matches_network_command(self, args: Optional[Mapping[str, Any]]) -> Optional[str]:
        text = self._command_text(args)
        for pattern in self.network_command_patterns:
            if pattern.search(text):
                return pattern.pattern
        return None

    def evaluate(
        self,
        spec: Any,
        args: Optional[Mapping[str, Any]],
        policy: ChatPolicy,
        plan_mode: bool = False,
    ) -> Decision:
        if self.strict:
            return Decision("ask", self.error or "Permissions config is invalid; asking for every tool")

        name = getattr(spec, "name", "") or ""
        source = getattr(spec, "source", "") or ""
        read_only = bool(getattr(spec, "read_only", False))
        network = bool(getattr(spec, "network", False))
        args_map: Mapping[str, Any] = args if isinstance(args, Mapping) else {}
        args_text = _args_json(args_map)

        if plan_mode and not read_only:
            return Decision("deny", f"Tool {name!r} is not read-only and plan mode is on")
        if network and (policy is None or not policy.allows_remote_network):
            return Decision("deny", f"Tool {name!r} needs remote network, which this policy forbids")
        if source == "web" and (policy is None or not policy.allows_web_tools):
            return Decision("deny", f"Web tool {name!r} is not allowed under this policy")
        if (
            name == "run_command"
            and policy is not None
            and policy.is_private
            and self._matches_network_command(args_map)
        ):
            matched = self._matches_network_command(args_map)
            return Decision(
                "deny",
                f"Private chats refuse recognized network commands (matched {matched})",
            )

        matched = self._matching_actions(name, args_text)
        deny_rules = [rule for rule in matched if rule.action == "deny"]
        if deny_rules:
            rule = deny_rules[0]
            return Decision("deny", f"Denied by {rule.origin} rule for tool pattern {rule.tool!r}")
        ask_rules = [rule for rule in matched if rule.action == "ask"]
        allow_rules = [rule for rule in matched if rule.action == "allow"]

        if source == "mcp":
            if read_only and allow_rules and not ask_rules:
                rule = allow_rules[0]
                return Decision("allow", f"Allowed by {rule.origin} rule for read-only MCP tool")
            if ask_rules:
                rule = ask_rules[0]
                return Decision("ask", f"Ask required by {rule.origin} rule for tool pattern {rule.tool!r}")
            return Decision("ask", "MCP tools require approval unless they are read-only and a user rule allows them")

        if ask_rules:
            rule = ask_rules[0]
            return Decision("ask", f"Ask required by {rule.origin} rule for tool pattern {rule.tool!r}")
        if allow_rules:
            rule = allow_rules[0]
            return Decision("allow", f"Allowed by {rule.origin} rule for tool pattern {rule.tool!r}")

        if source == "builtin" and name in _BUILTIN_FILE_TOOLS:
            return Decision("allow", "Built-in file tools are allowed; writes stay staged for approval")
        if name == "run_command":
            return Decision("allow", "run_command is allowed; the app still asks for destructive commands")
        if source == "web":
            if policy is not None and policy.allows_web_tools:
                return Decision("allow", "Web tools are allowed in connected chats")
            return Decision("deny", f"Web tool {name!r} is not allowed under this policy")
        if source == "builtin":
            return Decision("allow", "Built-in tool allowed by default")
        return Decision("ask", f"Tool {name!r} from source {source!r} requires approval")

    def _hook_env(self, policy: Optional[ChatPolicy]) -> Dict[str, str]:
        env = dict(os.environ)
        if policy is not None and policy.is_private:
            try:
                import sandbox  # lazy: sandbox.py may land in a later phase
            except ImportError:
                return env
            scrub = getattr(sandbox, "scrub_env", None)
            if callable(scrub):
                try:
                    scrubbed = scrub(env)
                    if isinstance(scrubbed, dict):
                        return {str(k): str(v) for k, v in scrubbed.items()}
                except Exception:
                    return env
        return env

    def _run_hook_command(
        self,
        command: str,
        payload: str,
        policy: Optional[ChatPolicy],
    ) -> subprocess.CompletedProcess:
        env = self._hook_env(policy)
        workspace = str(self.workspace) if self.workspace is not None else None
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "cwd": workspace,
            "env": env,
        }
        argv: Union[str, Sequence[str]] = command
        use_shell = True
        if policy is not None and policy.is_private:
            try:
                import sandbox
            except ImportError:
                sandbox = None
            if sandbox is not None:
                verified = False
                probe = getattr(sandbox, "probe", None)
                if callable(probe):
                    try:
                        result = probe()
                        verified = bool(getattr(result, "verified", False))
                    except Exception:
                        verified = False
                wrap = getattr(sandbox, "wrap_command", None)
                if verified and callable(wrap):
                    wrapped_args, extra = wrap(command, workspace, env)
                    argv = wrapped_args
                    use_shell = False
                    if isinstance(extra, dict):
                        for key, value in extra.items():
                            if key in ("stdin", "stdout", "stderr", "input", "timeout"):
                                continue
                            popen_kwargs[key] = value
                        popen_kwargs.setdefault("env", env)
        proc = subprocess.Popen(argv, shell=use_shell, **popen_kwargs)
        try:
            stdout, stderr = proc.communicate(payload, timeout=HOOK_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _kill_hook_process(proc)
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)

    def run_pre_hooks(
        self,
        tool_name: str,
        args: Optional[Mapping[str, Any]],
        policy: Optional[ChatPolicy] = None,
    ) -> Optional[Decision]:
        payload = json.dumps(
            {"tool": tool_name, "args": args if isinstance(args, Mapping) else {}},
            default=str,
        )
        for hook in self.hooks.get("pre_tool") or []:
            if not _hook_matches(hook, tool_name):
                continue
            try:
                completed = self._run_hook_command(hook.command, payload, policy)
            except subprocess.TimeoutExpired:
                return Decision("deny", f"Pre-tool hook timed out: {hook.command}")
            except OSError as exc:
                return Decision("deny", f"Pre-tool hook failed to start: {exc}")
            if completed.returncode == 2:
                reason = (completed.stderr or "").strip() or "Pre-tool hook denied the call"
                return Decision("deny", reason)
            if completed.returncode != 0:
                reason = (completed.stderr or completed.stdout or "").strip()
                return Decision(
                    "deny",
                    reason or f"Pre-tool hook exited {completed.returncode}",
                )
        return None

    def run_post_hooks(
        self,
        tool_name: str,
        args: Optional[Mapping[str, Any]],
        result: Any,
        policy: Optional[ChatPolicy] = None,
    ) -> None:
        payload = json.dumps(
            {
                "tool": tool_name,
                "args": args if isinstance(args, Mapping) else {},
                "result": result,
            },
            default=str,
        )
        for hook in self.hooks.get("post_tool") or []:
            if not _hook_matches(hook, tool_name):
                continue
            try:
                self._run_hook_command(hook.command, payload, policy)
            except (subprocess.TimeoutExpired, OSError):
                continue
