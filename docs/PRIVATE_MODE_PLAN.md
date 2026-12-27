# CodeChat plan: Private mode, external tools, harness parity

For everyday start steps, see [START_HERE.md](START_HERE.md).

Status: draft, 2026-12-27. Local first. Private mode is ON by default.

## 1. Today (read from the working tree)

- Eight built-in tools in `tools.py`. Native function calling with a text fallback. Calls run one at a time (`agent.py`).
- No MCP, Agent Skills, AGENTS.md, web search, fetch or browser tools.
- Fonts, icons and JS libraries are already vendored. No analytics, no app cookies.
- Default model is local llama-server. Nothing silently falls back to a cloud host.

### Gaps that break any privacy promise

| Gap | Where |
|---|---|
| No auth, CSRF or Host check. `/settings` and `/write-file` accept plain form posts, so a website open in any browser can change the model Base URL or write files | `app.py` |
| `/write-file`, `/read-file`, `/browse`, media routes are not confined to the workspace | `app.py`, `media.py` |
| `run_command` is an unrestricted shell with the full environment | `terminal.py` |
| Chat markdown loads remote images and YouTube/Vimeo frames; HTML previews run scripts; no CSP | `static/embed.js` |
| Base URL is global and can point anywhere | `settings_store.py` |

## 2. The two modes

| | Private (default) | Private off |
|---|---|---|
| Model | Local model files only (Ornith, Qwen, or one you add), run by CodeChat's llama-server | Configured Base URL, remote allowed |
| Tools | Built-ins, skills, sandboxed local MCP | Plus web search, fetch, browser, any approved MCP |
| Shell | Sandboxed with no network where possible; otherwise runs with a warning banner | Normal, with approvals |
| UI content | Nothing remote loads | Remote media is click-to-load |
| Telemetry, persistent cookies | None | None from CodeChat; browser uses a throwaway profile. Sites and providers still see requests |

**Mode is chosen once.** It can be selected only on a new, empty chat. After the first message the control is greyed out, and the server refuses changes. Existing chats from before this feature are marked Private.

**No external network in private chats.** No network tools and no remote reads. A model on a loopback URL is not enough, because a local proxy or Ollama cloud model can forward data, so private chats accept only model files CodeChat runs itself.

**Shell without a sandbox.** It still runs. A small banner outside the message flow says network isolation is not verified. Recognized network commands (`curl`, `wget`, `Invoke-WebRequest`, `git push/pull`, package installs) are refused. This filter is best effort and can be bypassed by a script, so the banner stays.

**Shared folder warning.** Files a private chat writes can be read by a later connected chat in the same workspace. CodeChat records folders used privately and asks before a connected chat opens one.

**Local-only install (survival).** Chosen at install, stored in an install file that no HTTP route or tool can write. No toggle, no connected tool code loaded, no remote Base URL. Ships with wheels and model files so it installs and runs with no network.

### What Private mode can and cannot promise

It covers CodeChat, its tools and the processes it starts, except an unsandboxed shell (see the banner). It does not cover the OS, antivirus, GPU drivers, WebView2 runtime services, browser extensions (if the UI is opened in a normal browser), or someone with access to the disk. The UI must say so. If a control cannot be verified, the feature is off (fail closed).

## 3. Architecture

Enforcement lives in code. Prompts are never a security control.

| New module | Job |
|---|---|
| `policy.py` | `ChatPolicy` from install profile + chat mode. Every check asks it. Unknown means private |
| `netguard.py` | Single outbound path for HTTP. Private allows loopback only, re-checked after DNS and redirects |
| `registry.py` | Builds the tool list per chat. Disallowed tools are not advertised and are refused at dispatch |
| `sandbox.py` | No-network child processes, with a startup canary that proves the block |
| `permissions.py` | allow / ask / deny rules and pre/post tool hooks |
| `mcp_client.py` | Official `mcp` SDK 2.x (Python 3.11+, venv and CI already match). stdio, then Streamable HTTP |
| `skills.py`, `instructions.py` | `SKILL.md` progressive loading; nested `AGENTS.md` |
| `web_tools.py` | Search (self-hosted SearXNG), fetch (trafilatura), browser (Playwright MCP) |

Rules for external extensions:

- MCP servers are off until approved, showing the exact launch command. Pin a hash of each tool definition and re-ask when it changes.
- MCP results, web pages and skill text are untrusted data. They cannot grant permissions or change mode.
- Skills are read from `.codechat/skills`, `.agents/skills`, `~/.agents/skills`. Their scripts follow shell rules.
- MCP processes are started per mode and never shared between a private and a connected chat.
- Secrets are passed only to the server that needs them, never the full environment.

Sandbox options: Linux bubblewrap or Landlock; macOS `sandbox-exec` (deprecated, still works); Windows AppContainer (no admin, but many dev tools break inside it). Job objects and proxy variables do not block network.

## 4. Phases

Each phase ships working code and tests. No stubs: unfinished features are absent, not faked.

| # | Work | Done when |
|---|---|---|
| 0 | Lock the local server: Host/Origin check, per-launch token, loopback bind only, workspace confinement | Cross-origin and traversal tests are rejected |
| 1 | `policy`, `netguard`, per-chat flag (existing `conversations.metadata`), new-chat-only selector and badge, CSP, no remote media, scripts off in private HTML preview, local model lock, add-your-own GGUF, shell warning banner and command filter | Tests prove the app itself opens no non-loopback socket for a private chat, and mode cannot change after the first message |
| 1b | Windows sandbox spike, then `sandbox.py` | Canary fails to reach network and real commands (git, python) still work; else the banner stays |
| 2 | `registry`, permissions, hooks, read-only plan mode | Disallowed calls refused even if the model emits them as text |
| 3 | AGENTS.md and Agent Skills | Fixture skill loads on demand within token budget |
| 4 | MCP client and server management UI | Fixture server works; changed definition forces re-approval |
| 5 | Web search, fetch, browser (connected only; third-party telemetry off; Node 20+ for Playwright) | Private and local-only chats cannot see or call them |
| 6 | Subagents (inherit policy, never looser), parallel read-only calls, LLM compaction | Child of a private chat is private |
| 7 | Local-only install and offline bundle, privacy self-check screen | Clean machine installs and runs with networking disabled |

Order: 0, 1, 2 are sequential. 3 and 4 can run in parallel after 2. 7 needs 1b.

## 5. Who does what

- **Sonnet, orchestrator and planner:** writes each work brief and interface contract, reviews diffs, runs the full test suite, integrates.
- **Grok, context and research:** read-only, returns file:line facts and cited sources.
- **Grok, implementers:** one phase slice each, with named files and acceptance tests.

Token and merge discipline:

- One writer at a time for `app.py`, `agent.py`, `static/script.js`, `static/harness.js`.
- Freeze interfaces (`ChatPolicy`, registry entry, permission result) before parallel work.
- Brief = goal, files, contract, tests, out of scope. Reports are short, no code dumps.
- No browser testing by agents. Write code tests; the user tests the UI from a short checklist per phase.

Before phase 0: commit the current uncommitted work so agents build on a known base.

Tests: `unittest`, including `tests.test_guard` and `tests.test_cursor_gateway`, which the command in `COMMANDS.md` currently omits.
