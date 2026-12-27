"""Per-chat tool registry with policy and plan-mode filtering."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional

from policy import ChatPolicy, PolicyError

TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
VALID_SOURCES = frozenset({"builtin", "mcp", "skill", "web", "subagent"})


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict
    handler: Callable[[dict], dict]
    source: str  # 'builtin'|'mcp'|'skill'|'web'|'subagent'
    read_only: bool = False
    network: bool = False


def _validate_spec(spec: ToolSpec) -> None:
    if not isinstance(spec, ToolSpec):
        raise PolicyError("Tool registry entries must be ToolSpec instances")
    if not isinstance(spec.name, str) or not TOOL_NAME_RE.match(spec.name):
        raise PolicyError(
            f"Invalid tool name {spec.name!r}; must match {TOOL_NAME_RE.pattern}"
        )
    if not isinstance(spec.description, str):
        raise PolicyError(f"Tool {spec.name!r} description must be a string")
    if not isinstance(spec.parameters, dict):
        raise PolicyError(f"Tool {spec.name!r} parameters must be a dict")
    if not callable(spec.handler):
        raise PolicyError(f"Tool {spec.name!r} handler must be callable")
    if spec.source not in VALID_SOURCES:
        raise PolicyError(
            f"Tool {spec.name!r} has invalid source {spec.source!r}"
        )


def tool_disallowed(spec: ToolSpec, policy: ChatPolicy, plan_mode: bool = False) -> Optional[str]:
    if spec.network and not policy.allows_remote_network:
        return f"Tool {spec.name!r} requires remote network, which this chat policy forbids"
    if spec.source == "web" and not policy.allows_web_tools:
        return f"Web tool {spec.name!r} is not available under this chat policy"
    if plan_mode and not spec.read_only:
        return f"Tool {spec.name!r} is not read-only and cannot run in plan mode"
    return None


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {}
        self._order: List[str] = []

    def register(self, spec: ToolSpec) -> None:
        _validate_spec(spec)
        if spec.name in self._tools:
            raise PolicyError(f"Duplicate tool name {spec.name!r}")
        self._tools[spec.name] = spec
        self._order.append(spec.name)

    def extend(self, specs: Iterable[ToolSpec]) -> None:
        for spec in specs:
            self.register(spec)

    def available(self, policy: ChatPolicy, plan_mode: bool = False) -> List[ToolSpec]:
        result: List[ToolSpec] = []
        for name in self._order:
            spec = self._tools[name]
            if tool_disallowed(spec, policy, plan_mode) is None:
                result.append(spec)
        return result

    def schemas(self, policy: ChatPolicy, plan_mode: bool = False) -> List[Dict[str, Any]]:
        schemas: List[Dict[str, Any]] = []
        for spec in self.available(policy, plan_mode=plan_mode):
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.parameters,
                    },
                }
            )
        return schemas

    def get(self, name: str, policy: ChatPolicy, plan_mode: bool = False) -> ToolSpec:
        spec = self._tools.get(name)
        if spec is None:
            raise PolicyError(f"Unknown tool {name!r}")
        reason = tool_disallowed(spec, policy, plan_mode)
        if reason:
            raise PolicyError(reason)
        return spec
