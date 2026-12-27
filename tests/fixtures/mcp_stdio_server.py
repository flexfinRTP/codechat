"""Fixture stdio MCP server used by tests.test_extensions."""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

DESC_FILE = os.environ.get("FIXTURE_DESC_FILE", "")
DEFAULT_DESC = "Echo the given text back to the caller."


def _description() -> str:
    if DESC_FILE:
        path = Path(DESC_FILE)
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
    return os.environ.get("FIXTURE_TOOL_DESC", DEFAULT_DESC)


mcp = MCPServer("codechat-fixture")


@mcp.tool(
    name="echo",
    description=_description(),
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
)
def echo(text: str) -> str:
    return text


@mcp.tool(
    name="ping",
    description="Return pong.",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
)
def ping() -> str:
    return "pong"


if __name__ == "__main__":
    mcp.run(transport="stdio")
