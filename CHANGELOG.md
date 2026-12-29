# Changelog

## [2026-12-28] - Native program window on every start

### Changed
- **Desktop window**: Windows, macOS, and Linux start in a native program window. Source launchers no longer open the system browser
- **Local URL**: The window still loads Flask on `127.0.0.1` so chat, files, review, and tools stay the same
- **Second start**: A second launch brings the existing CodeChat window forward
- **Browser fallback**: The system browser opens only when `CODECHAT_ALLOW_BROWSER=1` and the native window cannot start

## [2026-12-27] - Private install default

### Changed
- **Install default**: A normal install starts private. Network stays off until a chat turns Private mode off and confirms. `--local-only` still locks that toggle
- **Remote links**: Opening an outside link uses the same warning modal as turning off Private mode

## [2026-12-27] - Connected chat confirmation

### Added
- **Connected confirm**: Turning off Private mode asks first. The chat warns that outside tools and networks can read or record it, and that CodeChat is not collecting it

## [2026-12-27] - Media seeing, replay, and start docs

### Changed
- **Media seeing**: The agent can look at images and video with `read_file` when the loaded model reports those inputs. Later turns still see recently viewed media, up to the replay limit
- **Docs**: README, START_HERE, and COMMANDS now start with one-click Windows launch and plain first-chat steps

## [2026-12-27] - Private mode install and offline bundle

### Added
- **Private mode**: Default chats stay on local GGUF files. Connected chats can use approved MCP, skills, AGENTS.md, and self-hosted SearXNG
- **Local-only install**: `install.py --local-only` writes `install.json`; a later `--connected` rerun cannot silently downgrade it
- **Offline bundle**: `build_offline_bundle.py` stores wheels, source, optional GGUF/mmproj and llama-server files, and a SHA-256 manifest the installer verifies
- **Frozen local-only**: `CodeChat.exe --local-only` or a `local_only.marker` writes the local-only profile next to the exe
- **Desktop window**: WebView2 starts with private storage and Chromium flags that disable background networking, component updates, pings, and SmartScreen

### Changed
- **Windows shell**: Private chats still run commands with a warning banner. The Windows shell is not network-sandboxed; recognized network commands are refused as a best-effort filter

## [2026-12-27] - Long-chat hardening

### Added
- **Stall watchdog**: A silent model stream is retried or resumed from the partial reply, and Stop works while it is silent
- **Loop guard**: An identical tool call warns at 3 repeats and ends the tool loop at 5
- **append_file**: Large files can be written in parts
- **Turn summaries**: Older turns that leave the context window are summarized by the model and reused in later turns
- **Work digest**: The next turn sees what the previous one did with tools
- **Live command output**: A running command shows its latest output in the chat and the run banner
- **Stoppable commands**: Stop kills a running command and its child processes within a second, and the chat is ready for the next prompt

### Changed
- **Prompt limits**: File tree, context files, and earlier code artifacts are capped to a share of the context window
- **Compaction**: Old tool-call arguments and results are cleared first, and the current task is never cut

### Fixed
- **Stop and disconnect**: The partial reply, thinking, tool steps, and plan are saved
- **Cut-off tool calls**: A truncated call is rejected instead of running with empty arguments
- **Continued files**: Output resumed after the length limit is joined without breaking code

## [2026-12-25] - Always-visible thinking and tool activity

### Changed
- **Live activity**: Thinking, tool steps, and the current run status stay visible in the open chat for the whole turn
- **Thinking blocks**: Saved and streaming reasoning stay on the message, expanded by default
- **Qwen4 launch**: Qwen4 starts with reasoning on and DeepSeek-style reasoning output, matching Ornith

### Fixed
- **Hidden thinking**: Live reasoning no longer depends on the old Show thinking toggle being on
- **Prefill tags**: Thinking that ends with `</think>` and no opening tag is still captured
- **Wrap-up reasoning**: The final wrap-up pass now streams and saves reasoning the same way as earlier rounds

## [2026-12-25] - Non-blocking per-chat run banner

### Changed
- **Run stats**: The live Time, Step, Out, Speed, and Context stats now sit in a thin banner under the chat header for the open chat
- **Chat switching**: Opening another conversation no longer covers that chat with the running HUD

### Fixed
- **SQLite sidecars**: Switching chats while a run is writing no longer fails when `conversations.db-shm` disappears during a file-tree refresh

## [2026-12-24] - Long-session memory, summaries, and task lists

### Added
- **Session memory**: Each chat keeps a goal, conversation summary, files touched, and task list in SQLite so later turns still know the work after older messages leave the live window
- **History summaries**: When context fills, CodeChat summarizes dropped turns into session memory instead of only deleting them
- **Task lists**: `update_plan` now tracks pending, in_progress, done, and cancelled steps, merges updates, and shows the open list above the chat box
- **Resume**: Unfinished todos reload on the next turn, including after a cutoff, so the agent can continue without the user restating the plan

### Fixed
- **System trim**: Context caching keeps session memory and the current task list when the system prompt has to shrink

## [2026-12-24] - Background chats and review sidebar

### Added
- **Background runs**: A chat keeps generating after you open another conversation, with a running mark on the chat list and a background HUD
- **Second-run confirm**: Starting another process while one is already running asks Confirm or Stop, because one run already uses most of the PC
- **Review sidebar**: Pending code acceptance and checkpoints live in a collapsible sidebar on the right

## [2026-12-24] - Portable CodeChat executable

### Added
- **Windows exe**: `CodeChat.exe` is a no-installer portable app. Double-click it to open a CodeChat program window
- **Cross-platform builds**: Windows `CodeChat.exe`, macOS `CodeChat.app`, and Linux `CodeChat`, each opening its own program window
- **GitHub packages**: workflow builds `CodeChat-windows.zip`, `CodeChat-macos.zip`, and `CodeChat-linux.zip`
- **Portable data**: Frozen builds keep `conversations.db` and uploads next to the executable

### Fixed
- **Frozen assets**: Templates and static files load from the PyInstaller bundle
- **LLM_ROOT**: The model folder resolves from the environment, a local `llm` folder, a Windows model drive, or `~/llm`

## [2026-12-24] - Long-running agent plans

### Fixed
- **Long tasks**: CodeChat caches tool history when the context window fills, continues after a token cutoff, and still returns the streamed answer if a run ends early
- **Round budget**: Default max tool rounds is 40, with a ceiling of 80, plus a final wrap-up pass for complete files and code
- **Plan loop**: Long tasks keep a checklist, continue in the background while steps remain, and if a run still stops the reply says what is left and asks for **continue**
- **Always output**: Every prompt ends with a saved reply, including a work record when the model returns no text

## [2026-12-24] - Cursor picker for local Ornith and Qwen4

### Added
- **Cursor gateway**: `cursor_gateway.py` on `127.0.0.1:8081` requires a key, lists both local models, and reloads llama-server when Cursor picks the other one
- **Tunnel launcher**: local gateway start script opens a Cloudflare HTTPS URL for Cursor Settings

### Fixed
- **Cursor context overflow**: Gateway trims oversized Cursor prompts so they fit the local 32768-token window

### Changed
- **Cursor Agent tools**: Gateway keeps tool schemas, tool results, and converts text tool calls into OpenAI `tool_calls`
- **Dynamic context**: Gateway fits prompts to the live llama-server window from `/props`
- **Context retry**: If llama-server still reports overflow, the gateway trims harder and retries once
- **Tunnel URL**: Restarting the gateway keeps the current Cloudflare URL when the tunnel is still running

## [2026-12-24] - Tool argument streaming and launcher temp dir

### Fixed
- **Tool calls**: Streamed JSON fragments such as `"` and `}` are kept, so `read_file` and `search` receive their arguments
- **Launcher**: Desktop shortcut and start scripts use the venv interpreter, avoiding the PyInstaller `_MEI` temp-dir cleanup warning

## [2026-12-23] - Local models in Cline for Cursor

### Added
- **Cline catalog**: `%USERPROFILE%\.cline\data\settings\` lists `ornith-uncensored` and `unbound-v2` against `http://127.0.0.1:8080/v1`
- **Grok Build TUI models**: `%USERPROFILE%\.grok\config.toml` registers the same two aliases
- **Cline sync**: CodeChat model and context reloads update the Cline active model

## [2026-12-22] - Enter sends chat

### Changed
- **Chat input**: Enter sends the message; Shift+Enter and Alt+Enter insert a new line

## [2026-12-22] - Live run status HUD

### Changed
- **Processing overlay**: Replaced `Model round N` with a live HUD showing phase, rotating status lines, elapsed time, step, output tokens, speed, context, and the active tool

## [2026-12-22] - Reload lock while the model restarts

### Added
- **Runtime overlay**: Model, context, and settings reloads gray out the screen until llama-server is ready
- **Chat lock**: Send stays blocked during reload; `/process` returns 503 while a reload is in progress
- **Reload status**: `/runtime/status` reports `reloading`

## [2026-12-21] - CodeChat shortcut icon

### Added
- **static/codechat.ico** and **static/codechat-icon.png**: Dark terminal-prompt icon with the CodeChat blue mark and green status dot
- **Desktop shortcut** and **CodeChat.exe** use the new icon
- **templates/index.html**: Browser tab uses the same icon

## [2026-12-21] - Offline UI assets and Windows launcher

### Added
- **static/vendor**: Local copies of Font Awesome, Inter, Fira Code, Prism, Marked, DOMPurify, and Mermaid
- **launcher.py**, **start-codechat.bat**, **start-codechat.ps1**, **CodeChat.exe**: Start llama-server and CodeChat, then open `http://127.0.0.1:5000`
- **Desktop shortcut**: `CodeChat.lnk` created by `install-shortcut.ps1`
- **tests/test_offline.py** and **evals/offline_eval.py**: Check that the UI no longer loads CDN assets

### Changed
- **templates/index.html**: Styles and scripts load from `/static/vendor`
- **app.py**: Listens on `127.0.0.1` by default; Flask debug reloader is off unless `CODECHAT_DEBUG=1`
- **requirements.txt**: Removed unused `sqlalchemy` and `flask_assets`

## [2026-12-21] - Local run commands and current stack docs

### Added
- **COMMANDS.md**: Terminal commands for install, start, stop, status, OpenCode, tests, and evals
- **README.md**: Current models, projectors, context sizes, config keys, local data path, and OpenCode/Cline settings

### Changed
- **README.md**: Setup uses the CodeChat venv interpreter and the local model start script
- **Vision launch**: Documented `--image-min-tokens 1024` on both local models

## [2026-12-21] - Image and video input for Ornith and Qwen4

### Added
- **Vision projectors**: Ornith `mmproj-Ornith-1.5-9B-BF16.gguf` and Unbound `mmproj-Q8_0.gguf`
- **llama-server**: Both models start with `--mmproj`, `--no-mmproj-offload`, and `--image-min-tokens 1024`
- **CodeChat media**: Image uploads and workspace images are sent as `image_url`; video is sent as `video_url` when `/props` reports `modalities.video`
- **Vision detection**: `/props` `modalities.vision` and `modalities.video` replace the previous text search

### Changed
- **Context files**: Workspace images and videos can be added to conversation context and are attached to the model turn
- **Agent reads**: `read_file` on an image or video attaches that media to the next model turn

## [2026-12-21] - Ornith 1.5 9B Uncensored as the local default

### Added
- **Ornith Q4_K_M**: `vonvonhero/Ornith-1.5-9B-Uncensored-GGUF` installed under the local model folder
- **Model picker**: Header and Runtime settings reload llama-server between `ornith-uncensored` and `unbound-v2`
- **`POST /runtime/model`**: Stops the current llama-server, starts the selected model, and saves the alias
- **start-model.ps1**: Starts the model and context stored in the saved runtime file

### Changed
- **Default model**: CodeChat, `.env`, and OpenCode now use `ornith-uncensored`
- **Qwen4**: Unbound v2.0 IQ4_XS remains installed and selectable
- **Context reload**: Context changes restart the currently selected model
- **OpenCode**: Both local aliases are registered; the active alias follows the CodeChat selection

## [2026-12-21] - Selectable Qwen4 context size

### Added
- **Context picker**: Header and Runtime settings can set context to 4096, 8192, 16384, 32768, or 65536
- **Server reload**: Changing context stops and restarts llama-server with the matching `-c` and `--n-cpu-moe` values
- **runtime_control.py**: Reads llama-server `/props`, persists the saved runtime file, and updates the OpenCode context limit
- **`GET /runtime/status`** and **`POST /runtime/context`**: Report the loaded window and apply a new context size

### Changed
- **start-unbound.ps1**: Reads the saved context from the saved runtime file
- **Context budget**: The header meter uses the loaded server window when llama-server is up
- **Max tokens**: Capped at half the selected context window

## [2026-12-21] - Harness audit fixes for review, attachments, and Stop

### Fixed
- **Pending diffs**: Restaging a file keeps the original disk content so hunk review stays against the first version
- **Full apply**: Accepting every hunk writes the proposed file bytes, including the original trailing newline
- **Attachments**: Follow-up turns reload saved images, PDFs, and text; the live user message shows attachment chips
- **Thinking**: Reasoning streams into the thinking block; the settings modal can persist Show thinking
- **Stop**: A cancelled run stores the partial assistant reply
- **Tools**: llama-server tool calls on the final stream message are accepted; a tools failure retries as text tool calls
- **Watcher**: Context refresh matches resolved Windows paths; setting a workspace starts the watcher
- **Context budget**: Token counts use attachment-aware message text instead of a raw list dump

## [2026-12-21] - Agent harness loop, review, and runtime controls

### Added
- **Tool loop**: The agent can `list_dir`, `read_file`, `search`, `apply_patch`, `write_file`, and `run_command` against the workspace
- **Streaming and Stop**: `/process` streams tokens, tool events, and thinking; Stop cancels the active run
- **Context budget**: Token counts come from llama-server `/tokenize` when available, history is trimmed to the configured window, and the header shows used/window
- **Diff review**: Writes stage as pending changes with per-hunk accept/reject and Apply all
- **Checkpoints**: Every applied write stores the previous file bytes; Undo restores that checkpoint
- **Patch format**: Existing files are edited with unique search/replace or unified diffs; pending content is visible to later tool reads
- **Terminal tool**: Commands run in the workspace; destructive commands wait for Approve/Reject
- **Attachments**: Text, image, audio, video, and PDF uploads; images go to the model as vision input when the server reports vision support; PDFs are extracted with pypdf
- **Runtime settings**: Base URL, model, key, temperature, max tokens, context window, tool rounds, command timeout, and vision mode persist in SQLite
- **File watcher**: Workspace revisions refresh the file tree and reloaded context files
- **Thinking toggle**: Reasoning is stored on the assistant message and can be shown or hidden

### Changed
- **Apply**: Code-block Apply stages a diff for review instead of writing immediately
- **System prompt**: The agent is instructed to use tools and patches

## [2026-12-21] - Embedded rich output

### Added
- **Chat embeds**: Assistant and user messages render images, video, audio, PDF, YouTube, and Vimeo inline from Markdown, links, hosted URLs, and bare workspace paths
- **Live previews**: `html` and `svg` fences show a sandboxed preview with a Source toggle; `markdown` fences show a rendered document; `mermaid` fences render diagrams
- **Media serving**: `GET /workspace-media` streams image, video, audio, and PDF files with Range support for playback and seeking
- **File explorer media**: Video, audio, and PDF files open in the media viewer; HTML files show a preview above source in the file viewer
- **media.py**: Shared classification, MIME mapping, and workspace-relative path resolution
- **static/embed.js**: Deterministic renderer used by chat messages
- **Tests and evals**: `tests/test_media.py`, `tests/test_workspace_media.py`, and `evals/media_output_eval.js`

### Changed
- **System prompt**: The agent is instructed to emit embeddable image, video, audio, PDF, HTML, Mermaid, and Markdown output
- **Workspace tree**: Media files stay visible to the agent and are tagged by kind
- **`/workspace-image`**: Remains available and now uses the shared media server, limited to images
- **Markdown sanitizing**: Chat HTML from Markdown is sanitized before trusted embeds are restored

## [2026-12-21] - Switch to llama.cpp Unbound v2.0

### Changed
- **LLM Backend**: Replaced Ollama `qwen3.5:9b` with llama-server serving Qwen4-35B-A3B-Unbound v2.0 IQ4_XS
- **app.py**: Default endpoint is `http://127.0.0.1:8080/v1` and default model alias is `unbound-v2`
- **app.py**: `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_MAX_TOKENS`, and `LLM_TEMPERATURE` are the primary settings; `OLLAMA_BASE_URL` and `OLLAMA_MODEL` remain as fallbacks
- **app.py**: Visible replies use assistant content and strip thinking blocks; connection errors name llama-server
- **app.py**: Default completion limit raised from 4096 to 8192 tokens
- **README.md**: Setup now starts the Qwen4 launcher and documents OpenCode and Cline against the same server

### Configuration
- `LLM_BASE_URL` defaults to `http://127.0.0.1:8080/v1`
- `LLM_MODEL` defaults to `unbound-v2`
- Start command: `powershell -ExecutionPolicy Bypass -File .\start-unbound.ps1`

## [2026-03-18] - Agent Mode: Workspace & File System Rework

### Added
- **Workspace Selection**: Full folder browser modal with drive listing (Windows drives auto-detected), path navigation, and workspace picker
- **File Explorer Panel**: Sidebar "Files" tab with tree-style file browser for the active workspace, showing file sizes, icons by type, and support for navigating directories
- **Context Management**: Sidebar "Context" tab showing files loaded into conversation context; right-click any file in the Files tab to add it; remove from Context tab
- **Agent System Prompt**: AI now receives the full workspace file tree (3 levels deep) and all context files, enabling it to reason about the entire project structure
- **Apply Code to Files**: When the AI generates code blocks with file paths (```lang:path/to/file```), an "Apply" button appears to write the code directly to disk
- **Image Support**: Images in the workspace are detected and rendered — click to view in a lightbox overlay; image files in the file tree open in the lightbox
- **Qwen3 Thinking Token Stripping**: `<think>...</think>` blocks from Qwen3 model output are automatically stripped before display
- **Markdown Rendering**: Assistant messages now render full Markdown (headings, lists, bold, code blocks, blockquotes) via `marked.js`
- **Toast Notifications**: Non-intrusive toast messages for success/error/info feedback throughout the app
- **File Viewer Modal**: Click any text file in the file tree to view its syntax-highlighted content in a modal, with copy and add-to-context buttons
- **File Write Endpoint**: `POST /write-file` endpoint for the agent to write code changes to disk
- **File Read Endpoint**: `GET /read-file` endpoint for reading workspace files
- **Browse Endpoint**: `GET /browse` endpoint for directory listing
- **Drives Endpoint**: `GET /drives` endpoint for listing available drives
- **Image Serving**: `GET /workspace-image` endpoint for serving workspace images to the browser
- **Add/Remove Context Endpoints**: `POST /add-file-context` and `POST /remove-file-context` for managing conversation context files from the workspace

### Changed
- **database.py**: Added `workspace_path` column to conversations table with migration support, plus `set_workspace()` and `get_workspace()` methods
- **app.py**: Reworked into a full agent backend — new file system endpoints, workspace-aware conversation context, agent-optimized system prompt, thinking token stripping
- **Default Model**: Kept default as `qwen3.5:9b` (configurable via `OLLAMA_MODEL` env var)
- **UI Layout**: Sidebar now has three tabs (Chats, Files, Context) plus workspace selector; messages show user/assistant avatars; dark theme is now the default
- **Message Format**: Messages now render as Markdown with inline code blocks that have language labels, copy buttons, and "Apply" buttons for file-targeted code
- **Conversation Items**: Now show the associated workspace folder name

### Removed
- **Context Window Button**: Removed the standalone "Create Context Window" header button (replaced by the Context tab workflow)

## [2026-03-18] - Model Warmup on Startup

### Added
- **app.py**: Added `warmup_model()` function that sends a minimal request to Ollama at launch, preloading the model into memory/VRAM so the first real user message responds quickly
- **app.py**: Warmup runs in a background thread so the Flask server starts accepting connections immediately
- **app.py**: Warmup is gated on `WERKZEUG_RUN_MAIN` to avoid running twice under the debug reloader

## [2026-03-18] - Switch to Local Ollama LLM

### Changed
- **LLM Backend**: Replaced Anthropic Claude API with local Ollama instance using `qwen3.5:9b` model
- **app.py**: Swapped `anthropic` SDK for `openai` SDK targeting Ollama's OpenAI-compatible endpoint (`http://localhost:11434/v1`)
- **app.py**: Removed Anthropic API key requirement; Ollama runs locally with no key needed
- **app.py**: Updated API call from `client.messages.create()` (Anthropic) to `client.chat.completions.create()` (OpenAI-compatible)
- **app.py**: Updated response parsing to use OpenAI response format (`choices[0].message.content`, `usage.prompt_tokens`, `usage.completion_tokens`)
- **app.py**: Updated error handling from `anthropic.APIError` to `ConnectionError` with Ollama-specific messaging
- **app.py**: Added `OLLAMA_BASE_URL` and `OLLAMA_MODEL` env var support for easy configuration
- **requirements.txt**: Replaced `anthropic` dependency with `openai`
- **README.md**: Updated prerequisites, dependencies, and acknowledgments to reflect Ollama/qwen usage

### Configuration
- `OLLAMA_BASE_URL` defaults to `http://localhost:11434/v1`
- `OLLAMA_MODEL` defaults to `qwen3.5:9b`
- Both can be overridden via `.env` file
