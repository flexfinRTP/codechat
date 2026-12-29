# CodeChat

CodeChat is a coding helper that runs on your PC. You chat with a local model. The model can read your project, suggest changes, and wait for you to accept them.

New chats start in Private mode. The local model and the built-in tools are on. Network tools stay off until that chat turns Private mode off and confirms the warning. A default install keeps that behavior. `--local-only` removes the network toggle.

First-time steps live in [docs/START_HERE.md](docs/START_HERE.md). Power-user commands live in [COMMANDS.md](COMMANDS.md).

![CodeChat UI](codechat1.png)

![CodeChat UI - File Explorer](codechat2.png)

## Start in one click

On Windows, double-click `CodeChat.exe`.

CodeChat opens its own window. If the local model is not running yet, CodeChat starts it for you. Chat history and uploads stay in the same folder as the exe.

You can keep `CodeChat.exe` in this project folder. On this PC, the model files and `llama-server` already live in `D:\llm`. CodeChat looks for that folder when it starts.

From a source checkout, double-click `start-codechat.bat`, or use the CodeChat desktop shortcut. Those start the local model, start CodeChat, and open the same program window. On macOS use `CodeChat.app` or `bash ./start-codechat.sh`. On Linux use the `CodeChat` program or `bash ./start-codechat.sh`.

## What you need

- A Windows PC for the one-click `CodeChat.exe` path. macOS uses `CodeChat.app`. Linux uses the `CodeChat` program
- The local model files (Ornith and Qwen4) and `llama-server`
- On this PC, those files are already in `D:\llm`

CodeChat finds the model folder in this order:

1. The `LLM_ROOT` setting, if you set one
2. An `llm` folder next to the app
3. `D:\llm` on Windows
4. A folder named `llm` in your user home

If the model cannot start, CodeChat still opens and shows a message. Check that `D:\llm` holds `llama-server` and the GGUF model files.

## Your first chat

1. Double-click `CodeChat.exe`. Wait until the window is ready.
2. Click **Select Workspace** and pick the project folder you want help with.
3. Type a question or a task in the box at the bottom.
4. Press **Enter** to send. Use **Shift+Enter** if you want a new line.
5. Watch the reply. If CodeChat proposes file edits, open **Review** on the right, then apply or undo.

You can attach a file with the paperclip. You can also add files from the Files tab.

## What you can do

- Chat with Ornith (`ornith-uncensored`) or Qwen4 (`unbound-v2`). Pick the model and the context size in the header. CodeChat reloads the model after a change, and chat waits until the reload finishes.
- Let the agent list, read, search, patch, write, and run commands in the workspace you chose.
- Attach text, images, PDFs, audio, and video. Images go to the model when the loaded model reports vision. Video goes to the model when the loaded model reports video. The models reply with text. They cannot create pictures or videos.
- Ask the agent to look at a picture or a video with `read_file`. Later turns can still see recently viewed media.
- Review diffs, apply the parts you want, and undo a checkpoint from the Review sidebar.
- Keep a task list for a long job. Open steps stay visible after older messages are summarized.
- Leave a chat while it is still running, open another chat, and come back.
- Turn on Plan mode when you want the agent to look around and skip writes and commands.
- Use skills, `AGENTS.md` notes in a project, approved local MCP servers, and a read-only helper agent (`spawn_agent`).
- Open Privacy status to see skills, MCP servers, and extra local GGUF models you add yourself.

## Private chats and install type

Private chats are the default. You can switch a still-empty chat to Connected only after confirming that outside tools and networks can read or record that chat. CodeChat is not collecting it. After the first message, the mode stays locked.

Private chats use the local model on this PC. Built-in tools, skills, `AGENTS.md`, and approved local MCP servers can run. Web search, page fetch, and remote MCP stay off.

Connected chats can use web tools and remote MCP when CodeChat was installed as a connected install. Search in a connected chat uses a SearXNG address you host.

There are two install types:

- **Private (default).** A normal install, including Enter at the installer prompt, starts here. Every new chat is Private, with the local model and tools on. Network stays off until that chat turns Private mode off and confirms.
- **Local-only.** Every chat stays Private. A later installer run keeps local-only. `CodeChat.exe --local-only` or a `local_only.marker` file does the same for the portable app.

Private chats show a warning banner. On Windows, shell commands still run with that banner. CodeChat refuses recognized network commands such as `curl`, `wget`, `Invoke-WebRequest`, `git push`, `git pull`, and package installs. That filter is best effort. A script can get around it, so the banner stays.

Private mode covers CodeChat, its tools, and the processes it starts, except an unsandboxed shell. Coverage stops at CodeChat. The operating system, antivirus, GPU drivers, WebView2 services, a normal browser, and someone with access to the disk sit outside that coverage.

## Models

| Name in the app | Model id | Everyday role |
|-----------------|----------|----------------|
| Ornith | `ornith-uncensored` | Default daily helper |
| Qwen4 | `unbound-v2` | Larger backup model |

Both models can look at images when the loaded model reports vision. Video is sent when the loaded model reports video. Both models reply with text. They cannot create pictures or videos.

You can add another local GGUF from Privacy status. Built-in Ornith and Qwen4 stay in the list.

## Other computers

The project can build portable apps for Windows, macOS, and Linux. Each app opens its own program window: a Windows window for `CodeChat.exe`, a Cocoa window for `CodeChat.app`, and a GTK or Qt window for the Linux `CodeChat` program. On this Windows PC, the one-click path is `CodeChat.exe`. GitHub Actions can build zip packages for all three systems.

## For builders

Technical start, config, and API details follow. Everyday users can stay with the sections above and [docs/START_HERE.md](docs/START_HERE.md).

### Current stack

| Piece | Role |
|-------|------|
| Runtime | llama.cpp CUDA `llama-server` |
| Default model | `ornith-uncensored` — Ornith-1.5-9B Uncensored Q4_K_M |
| Backup model | `unbound-v2` — Qwen4-35B-A3B-Unbound v2.0 IQ4_XS |
| Saved runtime | model id, context window, and MoE offload |
| App | Native program window on Windows, macOS, and Linux. The window loads the local Flask app on `127.0.0.1:5000` |

Set `LLM_ROOT` to the folder that holds llama.cpp, the GGUF files, and the start scripts. Ornith Q4_K_M is the daily coder. Qwen4 uses MoE offload when the GPU cannot hold the full model.

### Local data path

Model prompts go to llama-server on `127.0.0.1:8080`. Chat history is stored in `conversations.db` under the CodeChat folder. Uploads stay in the CodeChat upload directory. The portable exe keeps those files next to the executable.

Fonts, icons, Prism, Marked, DOMPurify, and Mermaid are served from `static/vendor`. CodeChat listens on `127.0.0.1:5000`. llama-server listens on `127.0.0.1:8080`.

Keep `LLM_BASE_URL` on `http://127.0.0.1:8080/v1` to keep generations on this PC. A different base URL sends prompts to that host. Private chats still use the local llama-server.

### Install from source

```powershell
python install.py --connected
python install.py --local-only
```

On Windows you can also run `install.ps1 -Connected` or `install.ps1 -LocalOnly`. On macOS or Linux, use `install.sh --connected` or `install.sh --local-only`.

Connected installs also read `requirements-connected.txt`. Offline: `python install.py --offline --wheelhouse DIR --local-only`.

The choice is stored in `install.json`. HTTP routes and tools cannot write that file. Connected packages (`mcp`, `trafilatura`) are skipped for local-only. Rerunning the installer cannot silently switch a local-only install to connected.

Offline bundle: `python build_offline_bundle.py --output offline-bundle --local-only` downloads wheels for this platform, copies source, and can include `--model`, `--mmproj`, and `--llama-dir`. The installer checks `manifest.json` SHA-256 hashes. Bundled models land under `llm/` so `LLM_ROOT` and the existing catalog paths find them.

### Start commands

Portable Windows app:

```powershell
.\CodeChat.exe
```

Source checkout:

```powershell
.\start-codechat.bat
```

Manual start still works:

```powershell
powershell -ExecutionPolicy Bypass -File .\start-model.ps1
.\venv\Scripts\python.exe codechat_app.py
```

The program window loads `http://127.0.0.1:5000` inside CodeChat. That address stays on this PC. `CODECHAT_SERVER_ONLY=1` or `python app.py` with `CODECHAT_DEBUG=1` keeps a server-only process for debugging. Set `CODECHAT_ALLOW_BROWSER=1` only when the native window cannot start and you still need the local page.

`CODECHAT_HOST` defaults to `127.0.0.1`. `CODECHAT_DEBUG=1` turns the Flask reloader back on.

The model start script reads the saved runtime and starts that model and context. Pass `-Model` or `-Context` to override.

Changing the header Model or Context control stops llama-server and starts it again with the new selection. The same reload happens from Runtime settings when the local model or context window changes.

Build the Windows exe with `powershell -ExecutionPolicy Bypass -File .\build-exe.ps1`. On macOS, `bash ./build-exe.sh` builds `CodeChat.app`. On Linux, the same script builds the `CodeChat` program. Each app opens its own CodeChat window. GitHub Actions workflow `.github/workflows/build-codechat.yml` builds zip packages for Windows, macOS, and Linux. Run that workflow after the next code changes; it does not publish a release by itself.

### Model load details

| Alias | Role | Load | Inputs |
|-------|------|------|--------|
| `ornith-uncensored` | Default daily coder | Full GPU, reasoning on, temperature 0.6 | Text, image |
| `unbound-v2` | Larger backup | MoE experts on CPU, n-gram table lazy from SSD, reasoning on, temperature 0.7 | Text, image, video |

Both launchers pass `--mmproj`, `--no-mmproj-offload`, and `--image-min-tokens 1024` when the projector file is present. The projector stays in system RAM so the GPU keeps the text-model budget. Image max tokens stay at the llama-server default of 2116 unless `--image-max-tokens` is raised.

Qwen4 `--n-cpu-moe` follows context size:

| Context | `--n-cpu-moe` |
|---------|----------------|
| 4096 | 34 |
| 8192 | 35 |
| 16384 | 36 |
| 32768 | 38 |
| 65536 | 40 |

Default context is 16384. Max tokens are capped at half the selected context window. Context choices are 4096, 8192, 16384, 32768, and 65536.

### Configuration

`.env` and Runtime settings control CodeChat. SQLite overrides win after a settings save.

```
LLM_BASE_URL=http://127.0.0.1:8080/v1
LLM_MODEL=ornith-uncensored
LLM_API_KEY=local
LLM_MAX_TOKENS=8192
LLM_TEMPERATURE=0.7
LLM_CONTEXT_WINDOW=16384
LLM_MAX_TOOL_ROUNDS=40
LLM_FIRST_TOKEN_TIMEOUT=300
LLM_STREAM_IDLE_TIMEOUT=180
LLM_VISION_MODE=auto
COMMAND_TIMEOUT_SEC=60
SHOW_THINKING=1
```

Runtime settings fields:

- Base URL
- Local model: Ornith or Qwen4
- Model alias text
- API key
- Temperature
- Max tokens
- Context window
- Max tool rounds
- Command timeout
- SearXNG URL
- Tool schema budget
- Vision mode: Auto, On, or Off
- Expand thinking

Optional path overrides: `LLM_ROOT`, `LLAMA_SERVER_EXE`, `ORNITH_MODEL_PATH`, `ORNITH_MMPROJ_PATH`, `LLAMA_MODEL_PATH`, `QWEN4_MMPROJ_PATH`.

### OpenCode, Cline, and Cursor

OpenCode uses the same server. The default model is `llamacpp/ornith-uncensored`. After Qwen4 is loaded, switch to `llamacpp/unbound-v2`. CodeChat model and context changes update the OpenCode context limit and active alias.

Cline can use the same local server:

- API Provider: OpenAI Compatible
- Base URL: `http://127.0.0.1:8080/v1`
- API Key: `local`
- Model ID: `ornith-uncensored` or `unbound-v2`
- Context Window Size: match the context size selected in CodeChat

llama-server loads one model at a time. Reload that alias first, then pick the same ID in Cline.

Cursor can use `cursor_gateway.py` on `127.0.0.1:8081`. The gateway requires a key, lists both local models, and reloads llama-server when Cursor picks the other one.

### Core capabilities

- **Workspace selection** — folder picker with drive listing, sets the working directory for the AI
- **File explorer** — sidebar tree with types, sizes, click-to-view, right-click to add context
- **Folder context** — right-click a folder to recursively add all its text files (up to 50, skips binaries)
- **Agent tools** — list, read, search, patch, write, and run workspace commands
- **Streaming** — thinking, tokens, tool events, Stop, and a live run HUD with time, step, output, speed, and context
- **Diff review** — pending hunks, Apply all, checkpoints, and Undo
- **Context budget** — window meter, history summaries, and automatic trim that keeps session memory
- **Task list** — pending, in-progress, done, and cancelled steps stay with the chat and survive context limits
- **Attachments** — text, images, PDFs, audio, and video; images and video are sent to llama-server when the loaded model reports that input
- **Media replay** — `read_file` can view images and video; later turns reattach recently viewed media
- **Runtime settings** — model, URL, temperature, tokens, vision mode, thinking display, and context size
- **Model and context** — header pickers reload Ornith or Qwen4 at 4096, 8192, 16384, 32768, or 65536
- **File watcher** — workspace changes refresh the file tree and loaded context
- **Apply to disk** — file-targeted code stages a diff for review
- **Rich output** — chat embeds images, video, audio, PDF, HTML/SVG previews, Mermaid diagrams, and rendered Markdown documents
- **Media viewer** — click image, video, audio, or PDF files in the file tree to open the viewer
- **Markdown chat** — full Markdown rendering with syntax-highlighted code blocks, copy buttons, tables, and Apply
- **Persistent history** — SQLite stores all conversations, messages, contexts, artifacts, and token counts
- **Dark/light theme** — dark by default, one-click toggle
- **Private mode** — default chats stay local; connected chats need a connected install
- **Skills, AGENTS.md, MCP, subagents** — project skills, nested instruction files, approved MCP servers, and a bounded read-only helper agent

### Project structure

```
codechat/
├── app.py
├── agent.py
├── tools.py
├── patches.py
├── attachments.py
├── database.py
├── harness_db.py
├── settings_store.py
├── runtime_control.py
├── media.py
├── tokens.py
├── context_budget.py
├── session_memory.py
├── thinking.py
├── terminal.py
├── watcher.py
├── static/
├── templates/
├── tests/
├── evals/
├── docs/
├── launcher.py
├── install.py
├── install.ps1
├── install.sh
├── build_offline_bundle.py
├── start-codechat.bat
├── start-codechat.ps1
├── start-codechat.sh
├── install-shortcut.ps1
├── COMMANDS.md
├── requirements.txt
├── requirements-connected.txt
├── CHANGELOG.md
└── README.md
```

### API endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/` | Main UI |
| `POST` | `/process` | Stream an agent turn |
| `POST` | `/stop-run` | Cancel the active run |
| `GET/POST` | `/settings` | Read or save runtime settings |
| `GET` | `/runtime/status` | Report the loaded model and context |
| `POST` | `/runtime/context` | Reload llama-server at a new context size |
| `POST` | `/runtime/model` | Reload llama-server with Ornith or Qwen4 |
| `GET` | `/pending-changes` | List staged diffs |
| `POST` | `/apply-change` | Apply selected hunks |
| `POST` | `/undo-checkpoint` | Restore a checkpoint |
| `GET` | `/workspace-revision` | Watch workspace file changes |
| `POST` | `/new-conversation` | Create conversation (with optional workspace) |
| `GET` | `/load-conversation/<id>` | Load conversation |
| `POST` | `/rename-conversation` | Rename |
| `POST` | `/delete-conversation` | Soft-delete |
| `GET` | `/drives` | List available drives |
| `GET` | `/browse?path=...` | Browse directory |
| `GET` | `/read-file?path=...` | Read file content |
| `POST` | `/write-file` | Write content to file |
| `POST` | `/set-workspace` | Set workspace for conversation |
| `POST` | `/add-file-context` | Add file to context |
| `POST` | `/add-folder-context` | Add folder (recursive) to context |
| `POST` | `/remove-file-context` | Remove from context |
| `GET` | `/workspace-image?path=...` | Serve image file |
| `GET` | `/workspace-media?path=...` | Serve image, video, audio, or PDF |

### Keyboard shortcuts

| Key | Action |
|-----|--------|
| `Enter` | Send chat message |
| `Shift+Enter` | New line in the chat box |
| `Alt+Enter` | New line in the chat box |
| `Ctrl+N` | New conversation |
| `Ctrl+/` | Toggle sidebar |
| `Esc` | Close modals/lightbox |

## License

MIT
