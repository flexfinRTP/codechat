# CodeChat and frontier coding harnesses

CodeChat's main product is a private local coding harness. New chats start in Private mode. The local model and the built-in tools are on. Network tools stay off until that chat turns Private mode off and confirms the warning.

This is not full parity with Cursor, Claude Code, or Codex. The table is the current product, not a promise.

| Capability | CodeChat now | Gap |
|---|---|---|
| Local uncensored GGUF models | Yes. Ornith, Qwen, or a GGUF you add | None for the local path |
| Private by default | Yes. Every new chat starts Private | Local-only install is optional and locks the toggle |
| File read, search, edit, patch | Yes. Writes wait for review | None |
| Shell | Yes, with approval for destructive commands | Windows shell is not network-sandboxed |
| Diff review and undo | Yes. Pending changes and checkpoints | None |
| Plan mode | Yes. Read-only tools | None |
| Project instructions | Yes. `AGENTS.md`, then `CLAUDE.md` | None |
| Agent Skills | Yes. Progressive `SKILL.md` load | None |
| MCP | Yes. Approve, pin, re-approve on change | Remote MCP only after a connected chat confirms |
| Web fetch and search | Connected chats only. Search needs your SearXNG | No built-in browser |
| Browser | Opt-in Playwright MCP preset | Not a built-in tool |
| Subagents | Yes. Read-only helper, same privacy mode | Helper cannot edit files |
| Context compaction | Yes. Older history is recapped | None |
| Permissions and hooks | Yes | None |
| Headless / CI mode | No | Add a non-interactive runner |
| Slash commands | No | Add `/plan`, `/review`, and custom prompts |
| IDE extension | Cursor gateway only | No VS Code or JetBrains extension |
| Background agents | No | One run per chat |

## Plan for the gaps

1. Keep Private mode, local tools, and the per-chat network confirm as the default.
2. Add slash commands and a headless runner so the same harness can run without the window.
3. Let a subagent edit files only inside the parent chat's privacy mode, with the same review step.
4. Keep the browser as an approved MCP server until a built-in browser can meet the same warning and sandbox rules.
5. Treat Windows network isolation as unverified until a sandbox can run normal dev tools without admin rights.

Install default: `install.py` with no flag writes a private install. Chats start Private. `--local-only` removes the network toggle.
