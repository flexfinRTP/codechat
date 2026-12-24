# CodeChat Agent

A local coding agent for Windows. CodeChat talks to llama-server on `http://127.0.0.1:8080/v1`. The default model is Ornith-1.5-9B Uncensored Q4_K_M. Qwen4-35B-A3B-Unbound v2.0 IQ4_XS can be selected in CodeChat.

Copy-paste start, stop, status, and test commands live in [COMMANDS.md](COMMANDS.md).

![CodeChat UI](codechat1.png)

![CodeChat UI - File Explorer](codechat2.png)

## Current stack

| Piece | Role |
|-------|------|
| Runtime | llama.cpp CUDA `llama-server` |
| Default model | `ornith-uncensored` — Ornith-1.5-9B Uncensored Q4_K_M |
| Backup model | `unbound-v2` — Qwen4-35B-A3B-Unbound v2.0 IQ4_XS |
| Saved runtime | model id, context window, and MoE offload |
| App | Flask on `127.0.0.1:5000` |

Set `LLM_ROOT` to the folder that holds llama.cpp, the GGUF files, and the start scripts. Ornith Q4_K_M is the daily coder. Qwen4 uses MoE offload when the GPU cannot hold the full model.

## What you can do

- Chat and generate with Ornith or Qwen4 after the GGUF files are on disk
- Pick the model and context size in the CodeChat header; either change reloads llama-server and locks chat until the reload finishes
- Attach text, images, PDFs, audio, and video
- Send images to the loaded model when `/props` reports `modalities.vision`
- Send video when `/props` reports `modalities.video`
- Let the agent list, read, search, patch, write, and run workspace commands
- Keep long coding plans running by caching context, continuing after a cutoff, and finishing with the complete files
- Leave a chat while it is still running, open another chat, and read or send from there
- Review diffs, apply hunks, and undo checkpoints in the right-hand Review sidebar
- Use the same llama-server from OpenCode, Cline, or Grok Build TUI
- Switch context to 4096, 8192, 16384, 32768, or 65536

## Local data path

Model prompts go to llama-server on `127.0.0.1:8080`. Chat history is stored in `conversations.db` under the CodeChat folder. Uploads stay in the CodeChat upload directory.

Fonts, icons, Prism, Marked, DOMPurify, and Mermaid are served from `static/vendor`. CodeChat listens on `127.0.0.1:5000`. llama-server listens on `127.0.0.1:8080`. YouTube and Vimeo URLs in a reply still open those players when the PC is online.

Keep `LLM_BASE_URL` on `http://127.0.0.1:8080/v1` to keep generations on this PC. A different base URL sends prompts to that host.

## Setup

Install CodeChat once from the repo folder:

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

Double-click `CodeChat.exe` on Windows. That portable exe needs no installer and opens its own CodeChat program window. It starts llama-server if needed. Chat history and uploads stay next to the exe. The desktop shortcut and `start-codechat.bat` still work from a source checkout.

Build the Windows exe with `powershell -ExecutionPolicy Bypass -File .\build-exe.ps1`. On macOS, `bash ./build-exe.sh` builds `CodeChat.app`. On Linux, the same script builds the `CodeChat` program. Each app opens its own CodeChat window. GitHub Actions workflow `.github/workflows/build-codechat.yml` builds zip packages for Windows, macOS, and Linux. Run that workflow after the next code changes; it does not publish a release by itself.

```powershell
.\start-codechat.bat
```

Manual start still works in two terminals:

```powershell
powershell -ExecutionPolicy Bypass -File .\start-model.ps1
```

```powershell
.\venv\Scripts\python.exe app.py
```

Open `http://127.0.0.1:5000`.

`CODECHAT_HOST` defaults to `127.0.0.1`. `CODECHAT_DEBUG=1` turns the Flask reloader back on.

The model start script reads the saved runtime and starts that model and context. Pass `-Model` or `-Context` to override.

Changing the header Model or Context control stops llama-server and starts it again with the new selection. The same reload happens from Runtime settings when the local model or context window changes.

## Models

| Alias | Role | Load | Inputs |
|-------|------|------|--------|
| `ornith-uncensored` | Default daily coder | Full GPU, reasoning on, temperature 0.6 | Text, image |
| `unbound-v2` | Larger backup | MoE experts on CPU, n-gram table lazy from SSD, temperature 0.7 | Text, image, video |

Both launchers pass `--mmproj`, `--no-mmproj-offload`, and `--image-min-tokens 1024` when the projector file is present. The projector stays in system RAM so the GPU keeps the text-model budget. Image max tokens stay at the llama-server default of 2116 unless `--image-max-tokens` is raised.

Qwen4 `--n-cpu-moe` follows context size:

| Context | `--n-cpu-moe` |
|---------|----------------|
| 4096 | 34 |
| 8192 | 35 |
| 16384 | 36 |
| 32768 | 38 |
| 65536 | 40 |

Default context is 16384. Max tokens are capped at half the selected context window.

## Configuration

`.env` and Runtime settings control CodeChat. SQLite overrides win after a settings save.

```
LLM_BASE_URL=http://127.0.0.1:8080/v1
LLM_MODEL=ornith-uncensored
LLM_API_KEY=local
LLM_MAX_TOKENS=8192
LLM_TEMPERATURE=0.7
LLM_CONTEXT_WINDOW=16384
LLM_MAX_TOOL_ROUNDS=40
LLM_VISION_MODE=auto
COMMAND_TIMEOUT_SEC=60
SHOW_THINKING=0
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
- Vision mode: Auto, On, or Off
- Show thinking

Optional path overrides: `LLM_ROOT`, `LLAMA_SERVER_EXE`, `ORNITH_MODEL_PATH`, `ORNITH_MMPROJ_PATH`, `LLAMA_MODEL_PATH`, `QWEN4_MMPROJ_PATH`.

## OpenCode, Cline, and Cursor

OpenCode uses the same server. The default model is `llamacpp/ornith-uncensored`. After Qwen4 is loaded, switch to `llamacpp/unbound-v2`. CodeChat model and context changes update the OpenCode context limit and active alias.

Cline can use the same local server:

- API Provider: OpenAI Compatible
- Base URL: `http://127.0.0.1:8080/v1`
- API Key: `local`
- Model ID: `ornith-uncensored` or `unbound-v2`
- Context Window Size: match the context size selected in CodeChat

llama-server loads one model at a time. Reload that alias first, then pick the same ID in Cline.

## Core Capabilities

- **Workspace selection** — folder picker with drive listing, sets the working directory for the AI
- **File explorer** — sidebar tree with types, sizes, click-to-view, right-click to add context
- **Folder context** — right-click a folder to recursively add all its text files (up to 50, skips binaries)
- **Agent tools** — list, read, search, patch, write, and run workspace commands
- **Streaming** — tokens, tool events, Stop, and a live run HUD with time, step, output, speed, and context
- **Diff review** — pending hunks, Apply all, checkpoints, and Undo
- **Context budget** — window meter and automatic history trim
- **Attachments** — text, images, PDFs, audio, and video; images and video are sent to llama-server when the loaded model reports that input
- **Runtime settings** — model, URL, temperature, tokens, vision mode, thinking display, and context size
- **Model and context** — header pickers reload Ornith or Qwen4 at 4096, 8192, 16384, 32768, or 65536
- **File watcher** — workspace changes refresh the file tree and loaded context
- **Apply to disk** — file-targeted code stages a diff for review
- **Rich output** — chat embeds images, video, audio, PDF, YouTube, Vimeo, HTML/SVG previews, Mermaid diagrams, and rendered Markdown documents
- **Media viewer** — click image, video, audio, or PDF files in the file tree to open the viewer
- **Markdown chat** — full Markdown rendering with syntax-highlighted code blocks, copy buttons, tables, and Apply
- **Persistent history** — SQLite stores all conversations, messages, contexts, artifacts, and token counts
- **Dark/light theme** — dark by default, one-click toggle

## Project Structure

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
├── thinking.py
├── terminal.py
├── watcher.py
├── static/
├── templates/
├── tests/
├── evals/
├── launcher.py
├── start-codechat.bat
├── start-codechat.ps1
├── install-shortcut.ps1
├── COMMANDS.md
├── requirements.txt
├── CHANGELOG.md
└── README.md
```

## API Endpoints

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

## Keyboard Shortcuts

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
