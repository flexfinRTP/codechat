# Start here

Welcome. This page walks you through CodeChat in small steps.

CodeChat is a coding helper on your PC. You type a request. A local model reads your project and replies. You stay in charge of file changes.

## One click on Windows

1. Find `CodeChat.exe`.
2. Double-click it.
3. Wait for the CodeChat window to open.

That is the whole start. There is no installer for this portable app.

What happens next: CodeChat opens its own window. If the local model is idle, CodeChat starts it. Your chats and uploads stay next to the exe.

On this PC, the model files and `llama-server` already live in `D:\llm`. CodeChat looks there when it starts. `llama-server` is the small local program that runs the model.

If a message says the model did not start, check that `D:\llm` is still on this computer.

## Your first chat

1. Click **Select Workspace**.
2. Pick the folder that holds your project.
3. Type a short request, such as “Explain what this project does.”
4. Press **Enter**.
5. Read the reply. If CodeChat wants to change a file, open **Review** on the right. Apply the change, or undo it.

You can attach a file with the paperclip. Images and video can be sent to the model when the loaded model can see that kind of file. The models reply with text. They cannot create pictures or videos.

New chats start Private. Private means the model and the built-in tools stay on this machine.

## Source install

Use this path when you run CodeChat from the project folder, with Python.

1. Open a terminal in the CodeChat folder.
2. Create the Python environment if it is missing:

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

On Linux, also install the native window packages:

```bash
./venv/bin/python -m pip install -r requirements-linux.txt
```

3. Choose one install type. See the next two sections.
4. Start CodeChat with `start-codechat.bat`, or with the CodeChat desktop shortcut.

The start script starts the local model if needed, starts CodeChat, and opens the CodeChat program window.

On macOS or Linux, start with `bash ./start-codechat.sh`. That path also opens the program window.

To recreate the desktop shortcut:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-shortcut.ps1
```

On Linux, `bash ./install-shortcut.sh` writes a desktop launcher for the same window.

## Local-only install

Choose local-only when you want every chat to stay Private.

```powershell
python install.py --local-only
```

On Windows you can also run:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -LocalOnly
```

What happens next: CodeChat writes `install.json`. Later installer runs keep local-only. Connected web tools and remote MCP stay off.

For the portable exe, start with `CodeChat.exe --local-only`, or place a `local_only.marker` file next to the exe.

## Connected install

Choose connected when you want Private chats by default, plus the option to start a connected chat.

```powershell
python install.py --connected
```

On Windows you can also run:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Connected
```

What happens next: new chats still start Private. On a new, empty chat you can switch to Connected. After the first message, the mode stays locked.

A connected chat can use web search, page fetch, and remote MCP after you approve those tools. Search needs a SearXNG address you host. SearXNG is a search service you run yourself.

A local-only install cannot be switched to connected by running the installer again.

## Offline bundle

Use an offline bundle when the PC should install with networking turned off.

On a computer that can download packages, build the bundle:

```powershell
.\venv\Scripts\python.exe build_offline_bundle.py --output .\offline-bundle --local-only --model D:\llm\models\ornith-1.5-9b-uncensored\Ornith-1.5-9B-Uncensored-Q4_K_M.gguf --mmproj D:\llm\models\ornith-1.5-9b-uncensored\mmproj-Ornith-1.5-9B-BF16.gguf --llama-dir D:\llm\llama.cpp
```

Copy the `offline-bundle` folder to the other PC. Then install:

```powershell
python install.py --from-bundle .\offline-bundle --offline --wheelhouse .\offline-bundle\wheelhouse --local-only
```

What happens next: the installer checks each file against `manifest.json`. Model files land in an `llm` folder so CodeChat can find them.

## If you get stuck

- Double-click `CodeChat.exe` again. A second start reuses a window that is already running.
- Confirm `D:\llm` holds the model files and `llama-server`.
- Read [README.md](../README.md) for features, and [COMMANDS.md](../COMMANDS.md) for copy-paste commands.

You can take this one step at a time. Start with the double-click. Then pick a folder. Then send one short message.
