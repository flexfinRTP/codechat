from flask import Flask, request, render_template, jsonify, session, flash, send_file, abort, Response, stream_with_context
import os
import re
import sys
import threading
import string
from pathlib import Path
from openai import OpenAI, APIConnectionError
import json
import requests
from dotenv import load_dotenv
from paths import data_root, resource_root
from database import ConversationDatabase
from media import (
    MEDIA_EXTENSIONS,
    classify_media,
    media_payload,
    mime_for_path,
    resolve_media_path,
)
from settings_store import SettingsStore
from harness_db import HarnessDatabase
from attachments import (
    save_upload,
    build_user_content,
    public_attachment,
    hydrate_attachment,
    append_media_parts,
    media_record_from_path,
    UPLOAD_DIR,
    ensure_upload_dir,
)
from patches import apply_hunks, hunks_from_texts
from tools import ToolRuntime, resolve_in_workspace
from watcher import WorkspaceWatcher
from tokens import count_tokens, message_text, server_root
from agent import (
    conversation_run,
    create_run,
    finish_run,
    get_run,
    list_active_runs,
    normalize_plan,
    resume_note,
    run_agent,
)
from runtime_control import (
    apply_context,
    apply_model,
    clamp_max_tokens,
    is_reloading,
    normalize_context,
    normalize_model,
    read_modalities,
    runtime_status,
)
from typing import List, Dict, Any, Optional
from datetime import datetime
import pytz
from colorama import init, Fore, Style

init()
load_dotenv(data_root() / ".env")

app = Flask(
    __name__,
    template_folder=str(resource_root() / "templates"),
    static_folder=str(resource_root() / "static"),
)
app.secret_key = os.urandom(24)

COLORS = {
    'primary': '#1E88E5',
    'secondary': '#424242',
    'accent': '#00C853',
    'error': '#D32F2F',
    'background': '#FAFAFA',
    'text': '#212121',
    'code_bg': '#263238'
}

conversation_db = ConversationDatabase(str(data_root() / "conversations.db"))
settings_store = SettingsStore(conversation_db)
harness_db = HarnessDatabase(conversation_db)
workspace_watcher = WorkspaceWatcher()
ensure_upload_dir()


def current_settings() -> Dict[str, Any]:
    return settings_store.load()


def current_client(settings: Optional[Dict[str, Any]] = None) -> OpenAI:
    settings = settings or current_settings()
    return OpenAI(
        base_url=settings["base_url"],
        api_key=settings["api_key"] or "local",
        timeout=3600.0,
    )


def detect_vision(settings: Dict[str, Any]) -> bool:
    mode = settings.get("vision_mode", "auto")
    if mode == "on":
        return True
    if mode == "off":
        return False
    return read_modalities(settings["base_url"])["vision"]


def detect_video(settings: Dict[str, Any]) -> bool:
    mode = settings.get("vision_mode", "auto")
    if mode == "off":
        return False
    if mode == "on":
        return True
    return read_modalities(settings["base_url"])["video"]


def context_media_records(contexts: list) -> List[Dict[str, Any]]:
    records = []
    for context in contexts or []:
        metadata = context.get("metadata") or {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except json.JSONDecodeError:
                metadata = {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except json.JSONDecodeError:
                metadata = {}
        if not isinstance(metadata, dict) or metadata.get("media_kind") not in ("image", "video"):
            continue
        record = media_record_from_path(context.get("file_path") or "")
        if record:
            records.append(record)
    return records

BINARY_EXTENSIONS = {'.exe', '.dll', '.so', '.dylib', '.bin', '.dat', '.zip', '.tar',
                     '.gz', '.7z', '.rar', '.doc', '.docx', '.xls', '.xlsx',
                     '.ppt', '.pptx', '.avi',
                     '.woff', '.woff2', '.ttf', '.otf', '.eot', '.pyc', '.pyo', '.class'}
IGNORE_DIRS = {'.git', '__pycache__', 'node_modules', '.venv', 'venv', '.env',
               'env', '.idea', '.vscode', '.cursor', 'dist', 'build', '.next',
               '.nuxt', 'target', 'bin', 'obj', '.tox', '.mypy_cache', '.pytest_cache',
               'coverage', '.nyc_output', '.sass-cache'}


def warmup_model():
    try:
        settings = current_settings()
        print(f"{Fore.YELLOW}Warming up model '{settings['model']}'...{Style.RESET_ALL}")
        import time
        start = time.time()
        current_client(settings).chat.completions.create(
            model=settings["model"],
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=1,
            temperature=0,
        )
        elapsed = round(time.time() - start, 1)
        print(f"{Fore.GREEN}Model '{settings['model']}' warmed up in {elapsed}s — ready for fast responses{Style.RESET_ALL}")
    except Exception as e:
        print(f"{Fore.RED}Model warmup failed: {e}{Style.RESET_ALL}")


def strip_thinking_tokens(text: Optional[str]) -> str:
    """Strip thinking blocks from local model output."""
    if not text:
        return ""
    cleaned = re.sub(r'<think>[\s\S]*?</think>', '', text)
    cleaned = re.sub(r'<think>[\s\S]*$', '', cleaned)
    return cleaned.strip()


def assistant_text(message) -> str:
    """Return visible assistant text, ignoring separate reasoning fields."""
    content = getattr(message, "content", None)
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(part.get("text") or "")
            elif isinstance(part, str):
                parts.append(part)
        content = "".join(parts)
    return strip_thinking_tokens(content)


def format_timestamp(timestamp: str) -> str:
    try:
        try:
            dt = datetime.strptime(timestamp, '%Y-%m-%d %H:%M:%S.%f')
        except ValueError:
            dt = datetime.strptime(timestamp, '%Y-%m-%d %H:%M:%S')
        local_tz = pytz.timezone('UTC')
        local_dt = local_tz.localize(dt)
        return local_dt.strftime('%B %d, %Y %I:%M %p')
    except ValueError as e:
        print(f"Error parsing timestamp {timestamp}: {e}")
        return timestamp


def is_safe_path(path: str, workspace: str = None) -> bool:
    """Validate that a path is safe to access."""
    try:
        resolved = Path(path).resolve()
        if workspace:
            ws_resolved = Path(workspace).resolve()
            resolved.relative_to(ws_resolved)
            return True
        return resolved.exists()
    except (ValueError, OSError):
        return False


def get_directory_tree(root_path: str, max_depth: int = 3, current_depth: int = 0) -> str:
    """Build a text-based directory tree for the system prompt."""
    if current_depth >= max_depth:
        return ""
    
    tree_lines = []
    try:
        root = Path(root_path)
        items = sorted(root.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        
        for item in items:
            if item.name in IGNORE_DIRS or item.name.startswith('.'):
                continue
            if item.suffix.lower() in BINARY_EXTENSIONS:
                continue
            
            indent = "  " * current_depth
            if item.is_dir():
                tree_lines.append(f"{indent}📁 {item.name}/")
                subtree = get_directory_tree(str(item), max_depth, current_depth + 1)
                if subtree:
                    tree_lines.append(subtree)
            else:
                size_kb = item.stat().st_size / 1024
                kind = classify_media(item.name)
                marker = f" [{kind}]" if kind else ""
                tree_lines.append(f"{indent}📄 {item.name}{marker} ({size_kb:.1f}KB)")
    except PermissionError:
        tree_lines.append(f"{'  ' * current_depth}⛔ [Permission Denied]")
    except Exception:
        pass
    
    return "\n".join(tree_lines)


def build_agent_system_prompt(workspace_path: str = None, contexts: list = None, code_artifacts: list = None) -> str:
    """Build the system prompt with workspace awareness for the coding agent."""
    prompt = """You are CodeChat, an AI coding agent with tools for the user's workspace.
Use tools to inspect the workspace before answering. Do not guess file contents.

TOOLS:
- list_dir, read_file, search: inspect the workspace
- apply_patch: propose a unique search/replace or unified diff
- write_file: propose a full-file write for new files or complete replacements
- run_command: run a workspace command; destructive commands wait for user approval

RULES:
1. Prefer apply_patch with a unique old_string/new_string for existing files.
2. Use write_file for new files. Include the full new file contents.
3. Writes stay pending until the user accepts the diff. Continue using pending content as the current file.
4. When you also show code in the reply, use ```language:path/to/file.ext fences.
5. Analyze errors, suggest fixes, and explain your reasoning clearly.
6. Always consider the full project context when making changes.
9. Long tasks run as a plan of steps. Keep using tools until the work is finished.
10. If earlier tool output was cached or trimmed, re-read the files you still need.
11. If a reply is cut off, continue from the cutoff. Do not restart or repeat finished text.
12. The last reply must contain the complete finished files and code, not a partial draft.
7. The chat UI renders rich output inline. Use these forms so media, documents, and previews appear naturally:
   - Images: ![caption](relative/or/absolute/path.png)
   - Video: ![caption](path/to/clip.mp4)
   - Audio: ![caption](path/to/track.mp3)
   - PDF: [document title](path/to/file.pdf)
   - Bare workspace media paths on their own line also render.
   - YouTube and Vimeo URLs render as players.
   - UI mockups and SVG: a complete ```html or ```svg fence; the UI shows a live preview.
   - Diagrams: a ```mermaid fence.
   - Formatted documents: Markdown in the reply body, or a ```markdown fence for a rendered document preview.
   - Source code stays in fenced blocks with language tags.
8. Prefer embedding the actual workspace file over describing it.
"""

    if workspace_path and os.path.isdir(workspace_path):
        tree = get_directory_tree(workspace_path, max_depth=3)
        prompt += f"\n\nWORKSPACE: {workspace_path}\n"
        prompt += f"FILE STRUCTURE:\n{tree}\n"

    if contexts:
        prompt += "\n\nLOADED CONTEXT FILES:\n"
        for context in contexts:
            prompt += f"\n--- {context['file_path']} ---\n{context['file_content']}\n"

    if code_artifacts:
        prompt += "\n\nPREVIOUS CODE ARTIFACTS:\n"
        for artifact in code_artifacts:
            prompt += f"\n--- {artifact['language']} ---\n{artifact['content']}\n"

    return prompt


def _history_content(message: Dict[str, Any], vision_enabled: bool, video_enabled: bool):
    content = message.get("content") or ""
    metadata = message.get("metadata") or {}
    attachments = metadata.get("attachments") or []
    if message.get("role") != "user" or not attachments:
        return content
    prompt = content
    marker = "\n\n[Attachments:"
    if marker in prompt:
        prompt = prompt.split(marker)[0]
    records = [hydrate_attachment(item) for item in attachments]
    return build_user_content(prompt, records, vision_enabled, video_enabled)


def prepare_conversation_context(conversation_id: int) -> Dict[str, Any]:
    messages = conversation_db.get_conversation_messages(conversation_id)
    contexts = conversation_db.get_project_contexts(conversation_id)
    code_artifacts = conversation_db.get_code_artifacts(conversation_id)
    workspace_path = conversation_db.get_workspace(conversation_id)
    settings = current_settings()
    vision_enabled = detect_vision(settings)
    video_enabled = detect_video(settings)

    system_context = build_agent_system_prompt(workspace_path, contexts, code_artifacts)
    history = [
        {"role": msg["role"], "content": _history_content(msg, vision_enabled, video_enabled)}
        for msg in messages
    ]
    media_records = context_media_records(contexts)
    if media_records and history and history[-1]["role"] == "user":
        history[-1]["content"] = append_media_parts(
            history[-1]["content"], media_records, vision_enabled, video_enabled
        )

    return {
        "system": system_context,
        "messages": history,
        "workspace_path": workspace_path,
        "media_records": media_records,
        "vision_enabled": vision_enabled,
        "video_enabled": video_enabled,
    }


def preprocess_code_content(content: str) -> str:
    lines = content.split('\n')
    processed_lines = []
    in_multiline_comment = False
    in_docstring = False
    docstring_quotes = None

    for line in lines:
        if not line.strip():
            continue
        if not in_docstring and not in_multiline_comment:
            docstring_start = re.match(r'\s*(\'\'\'|""").*', line)
            if docstring_start:
                in_docstring = True
                docstring_quotes = docstring_start.group(1)
                processed_lines.append(line.strip())
                continue
        if in_docstring:
            processed_lines.append(line.strip())
            if line.strip().endswith(docstring_quotes):
                in_docstring = False
            continue
        if re.match(r'^\s*#.*$', line):
            continue
        if not in_multiline_comment:
            in_string = False
            string_char = None
            for i, char in enumerate(line):
                if char in '"\'':
                    if not in_string:
                        in_string = True
                        string_char = char
                    elif char == string_char:
                        in_string = False
                if char == '#' and not in_string:
                    line = line[:i].rstrip()
                    break
        line = ' '.join(line.split())
        if line:
            processed_lines.append(line)

    from textwrap import dedent
    processed_content = '\n'.join(processed_lines)
    processed_content = dedent(processed_content)
    return processed_content


def compress_file_content(file_path: str, content: str) -> str:
    ext = file_path.split('.')[-1].lower()
    if ext in ['json', 'yaml', 'yml']:
        return content
    return preprocess_code_content(content)


# ─── Routes ───────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    recent_conversations = conversation_db.get_conversation_history()
    for conv in recent_conversations:
        conv['formatted_time'] = format_timestamp(conv['last_updated'])
    return render_template(
        "index.html",
        conversations=recent_conversations,
        colors=COLORS,
        model_name=current_settings()["model"]
    )


@app.route("/new-conversation", methods=["POST"])
def new_conversation():
    name = request.form.get("name", "New Chat")
    workspace_path = request.form.get("workspace_path", None)

    if len(name) > 100:
        name = name[:97] + "..."

    conversation_id = conversation_db.create_conversation(name, workspace_path=workspace_path)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    return jsonify({
        "conversation_id": conversation_id,
        "name": name,
        "workspace_path": workspace_path,
        "timestamp": timestamp,
        "formatted_time": format_timestamp(timestamp)
    })


@app.route("/rename-conversation", methods=["POST"])
def rename_conversation():
    conversation_id = request.form.get("conversation_id")
    new_name = request.form.get("name")

    if not conversation_id or not new_name:
        return jsonify({"error": "Conversation ID and new name are required"}), 400
    if len(new_name) > 100:
        return jsonify({"error": "Conversation name too long"}), 400

    try:
        success = conversation_db.rename_conversation(conversation_id, new_name)
        if success:
            return jsonify({
                "message": "Conversation renamed successfully",
                "conversation_id": conversation_id,
                "new_name": new_name,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            })
        return jsonify({"error": "Conversation not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/delete-conversation", methods=["POST"])
def delete_conversation():
    conversation_id = request.form.get("conversation_id")
    if not conversation_id:
        return jsonify({"error": "Conversation ID is required"}), 400

    try:
        success = conversation_db.delete_conversation(conversation_id)
        if success:
            return jsonify({
                "message": "Conversation deleted successfully",
                "conversation_id": conversation_id,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            })
        return jsonify({"error": "Conversation not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/load-conversation/<int:conversation_id>")
def load_conversation(conversation_id):
    try:
        messages = conversation_db.get_conversation_messages(conversation_id)
        contexts = conversation_db.get_project_contexts(conversation_id)
        conversation_tokens = conversation_db.get_conversation_tokens(conversation_id)
        code_artifacts = conversation_db.get_code_artifacts(conversation_id)
        workspace_path = conversation_db.get_workspace(conversation_id)

        for message in messages:
            message['formatted_time'] = format_timestamp(message['timestamp'])
            message['artifacts'] = [
                artifact for artifact in code_artifacts
                if abs(datetime.strptime(artifact['timestamp'], '%Y-%m-%d %H:%M:%S').timestamp() -
                      datetime.strptime(message['timestamp'], '%Y-%m-%d %H:%M:%S').timestamp()) <= 1
            ]

        if workspace_path:
            workspace_watcher.set_workspace(workspace_path)

        return jsonify({
            "messages": messages,
            "contexts": contexts,
            "tokens": conversation_tokens,
            "artifacts": code_artifacts,
            "workspace_path": workspace_path,
            "pending_changes": harness_db.list_pending(conversation_id),
            "checkpoints": harness_db.list_checkpoints(conversation_id),
            "colors": COLORS
        })
    except Exception as e:
        print(f"{Fore.RED}Failed to load conversation {conversation_id}: {str(e)}{Style.RESET_ALL}")
        return jsonify({"error": str(e)}), 500


# ─── File System / Workspace Endpoints ────────────────────────────────────────

@app.route("/drives")
def list_drives():
    """List available drives (Windows) or root dirs."""
    drives = []
    if os.name == 'nt':
        for letter in string.ascii_uppercase:
            drive = f"{letter}:\\"
            if os.path.exists(drive):
                try:
                    total, used, free = 0, 0, 0
                    import shutil
                    usage = shutil.disk_usage(drive)
                    total = usage.total
                    free = usage.free
                    drives.append({
                        "path": drive,
                        "label": f"{letter}:",
                        "total_gb": round(total / (1024**3), 1),
                        "free_gb": round(free / (1024**3), 1)
                    })
                except Exception:
                    drives.append({"path": drive, "label": f"{letter}:"})
    else:
        drives.append({"path": "/", "label": "/"})
        home = str(Path.home())
        drives.append({"path": home, "label": f"~ ({home})"})
    return jsonify({"drives": drives})


@app.route("/browse")
def browse_directory():
    """Browse a directory and return its contents."""
    dir_path = request.args.get("path", "")
    if not dir_path:
        return jsonify({"error": "Path is required"}), 400

    try:
        dir_path = str(Path(dir_path).resolve())
        if not os.path.isdir(dir_path):
            return jsonify({"error": "Directory not found"}), 404

        items = []
        for entry in sorted(Path(dir_path).iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if entry.name in IGNORE_DIRS:
                continue
            try:
                item = {
                    "name": entry.name,
                    "path": str(entry),
                    "is_dir": entry.is_dir(),
                }
                if not entry.is_dir():
                    stat = entry.stat()
                    item["size"] = stat.st_size
                    item["ext"] = entry.suffix.lower()
                    kind = classify_media(entry.name)
                    item["is_image"] = kind == "image"
                    item["is_video"] = kind == "video"
                    item["is_audio"] = kind == "audio"
                    item["is_pdf"] = kind == "pdf"
                    item["media_kind"] = kind
                    item["is_binary"] = entry.suffix.lower() in BINARY_EXTENSIONS
                items.append(item)
            except PermissionError:
                continue

        parent = str(Path(dir_path).parent)
        return jsonify({
            "path": dir_path,
            "parent": parent if parent != dir_path else None,
            "items": items
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/read-file")
def read_file():
    """Read a file's content."""
    file_path = request.args.get("path", "")
    if not file_path:
        return jsonify({"error": "Path is required"}), 400

    try:
        fp = Path(file_path).resolve()
        if not fp.is_file():
            return jsonify({"error": "File not found"}), 404

        kind = classify_media(str(fp))
        if kind:
            payload = media_payload(fp, kind)
            payload["is_image"] = kind == "image"
            return jsonify(payload)

        if fp.suffix.lower() in BINARY_EXTENSIONS:
            return jsonify({"error": "Binary files cannot be read as text"}), 400

        size = fp.stat().st_size
        if size > 5 * 1024 * 1024:
            return jsonify({"error": "File too large (>5MB)"}), 400

        content = fp.read_text(encoding='utf-8', errors='replace')
        return jsonify({
            "path": str(fp),
            "name": fp.name,
            "content": content,
            "size": size,
            "language": _detect_language(fp.name),
            "is_image": False,
            "media_kind": None
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/write-file", methods=["POST"])
def write_file():
    """Write content to a file in the workspace."""
    data = request.get_json() if request.is_json else {
        "path": request.form.get("path"),
        "content": request.form.get("content")
    }
    file_path = data.get("path", "")
    content = data.get("content", "")
    workspace = data.get("workspace", "")

    if not file_path:
        return jsonify({"error": "Path is required"}), 400

    try:
        fp = Path(file_path).resolve()

        if workspace and not is_safe_path(str(fp), workspace):
            return jsonify({"error": "Path is outside the workspace"}), 403

        existed = fp.exists()
        previous = fp.read_text(encoding="utf-8", errors="replace") if existed else None
        conversation_id = data.get("conversation_id")
        checkpoint_id = harness_db.add_checkpoint(
            int(conversation_id) if conversation_id else None,
            str(fp),
            previous,
            content,
            existed,
        )
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding='utf-8')

        return jsonify({
            "message": f"File written successfully: {fp.name}",
            "path": str(fp),
            "size": len(content),
            "checkpoint_id": checkpoint_id
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/set-workspace", methods=["POST"])
def set_workspace():
    """Set the workspace path for a conversation."""
    conversation_id = request.form.get("conversation_id")
    workspace_path = request.form.get("workspace_path", "")

    if not conversation_id:
        return jsonify({"error": "Conversation ID is required"}), 400

    try:
        resolved = str(Path(workspace_path).resolve()) if workspace_path else None
        if resolved and not os.path.isdir(resolved):
            return jsonify({"error": "Directory not found"}), 404

        success = conversation_db.set_workspace(conversation_id, resolved)
        if success:
            if resolved:
                workspace_watcher.set_workspace(resolved)
            return jsonify({
                "message": "Workspace set successfully",
                "workspace_path": resolved
            })
        return jsonify({"error": "Conversation not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _serve_workspace_media(allowed_kinds=None):
    """Serve a workspace media file with Range support for playback."""
    file_path = request.args.get("path", "")
    workspace = request.args.get("workspace") or None
    if not file_path:
        abort(400)

    try:
        fp = resolve_media_path(file_path, workspace)
    except (ValueError, OSError):
        abort(400)

    if not fp.is_file():
        abort(404)

    kind = classify_media(str(fp))
    if not kind:
        abort(400)
    if allowed_kinds and kind not in allowed_kinds:
        abort(400)

    return send_file(
        str(fp),
        mimetype=mime_for_path(str(fp)),
        as_attachment=False,
        conditional=True,
        download_name=fp.name,
    )


@app.route("/workspace-media")
def workspace_media():
    """Serve image, video, audio, or PDF files from the filesystem."""
    return _serve_workspace_media()


@app.route("/workspace-image")
def workspace_image():
    """Serve an image file from the filesystem."""
    return _serve_workspace_media(allowed_kinds={"image"})


@app.route("/add-file-context", methods=["POST"])
def add_file_context():
    """Add a workspace file to the conversation context."""
    conversation_id = request.form.get("conversation_id")
    file_path = request.form.get("file_path")

    if not conversation_id or not file_path:
        return jsonify({"error": "Conversation ID and file path are required"}), 400

    try:
        fp = Path(file_path).resolve()
        if not fp.is_file():
            return jsonify({"error": "File not found"}), 404

        media_kind = classify_media(str(fp))
        if media_kind in ("image", "video") and fp.suffix.lower() != ".svg":
            metadata = {
                "source": "workspace",
                "media_kind": media_kind,
                "original_size": fp.stat().st_size,
            }
            context_id = conversation_db.add_project_context(
                conversation_id, str(fp), f"[media {media_kind}] {fp.name}",
                file_type=media_kind,
                metadata=metadata,
            )
            return jsonify({
                "message": f"Added {fp.name} to context",
                "context_id": context_id,
                "file_path": str(fp),
                "size": fp.stat().st_size,
            })

        if fp.suffix.lower() in BINARY_EXTENSIONS or media_kind:
            return jsonify({"error": "Binary and media files cannot be added as text context"}), 400

        content = fp.read_text(encoding='utf-8', errors='replace')
        compressed = compress_file_content(fp.name, content)

        metadata = {
            "original_size": len(content),
            "compressed_size": len(compressed),
            "source": "workspace"
        }

        context_id = conversation_db.add_project_context(
            conversation_id, str(fp), compressed,
            file_type=_detect_language(fp.name),
            metadata=json.dumps(metadata)
        )

        return jsonify({
            "message": f"Added {fp.name} to context",
            "context_id": context_id,
            "file_path": str(fp),
            "size": len(compressed)
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/add-folder-context", methods=["POST"])
def add_folder_context():
    """Recursively add all text files in a folder to conversation context."""
    conversation_id = request.form.get("conversation_id")
    folder_path = request.form.get("folder_path")
    max_files = int(request.form.get("max_files", 50))

    if not conversation_id or not folder_path:
        return jsonify({"error": "Conversation ID and folder path are required"}), 400

    try:
        root = Path(folder_path).resolve()
        if not root.is_dir():
            return jsonify({"error": "Directory not found"}), 404

        added = []
        skipped = []
        for fp in sorted(root.rglob("*")):
            if len(added) >= max_files:
                break
            if not fp.is_file():
                continue
            if any(part in IGNORE_DIRS for part in fp.parts):
                continue
            if fp.suffix.lower() in BINARY_EXTENSIONS or fp.suffix.lower() in MEDIA_EXTENSIONS:
                skipped.append(fp.name)
                continue
            if fp.stat().st_size > 1 * 1024 * 1024:
                skipped.append(fp.name)
                continue

            try:
                content = fp.read_text(encoding='utf-8', errors='replace')
                compressed = compress_file_content(fp.name, content)
                metadata = json.dumps({
                    "original_size": len(content),
                    "compressed_size": len(compressed),
                    "source": "workspace_folder"
                })
                conversation_db.add_project_context(
                    conversation_id, str(fp), compressed,
                    file_type=_detect_language(fp.name),
                    metadata=metadata
                )
                added.append(str(fp))
            except Exception:
                skipped.append(fp.name)

        return jsonify({
            "message": f"Added {len(added)} files from {root.name}/",
            "added_count": len(added),
            "skipped_count": len(skipped),
            "files": [Path(f).name for f in added]
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/remove-file-context", methods=["POST"])
def remove_file_context():
    """Remove a file from conversation context."""
    conversation_id = request.form.get("conversation_id")
    file_path = request.form.get("file_path")

    if not conversation_id or not file_path:
        return jsonify({"error": "Conversation ID and file path are required"}), 400

    try:
        with conversation_db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                DELETE FROM project_contexts 
                WHERE conversation_id = ? AND file_path = ?
            ''', (conversation_id, file_path))
            if cursor.rowcount > 0:
                return jsonify({"message": f"Removed context: {file_path}"})
            return jsonify({"error": "Context not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─── Process / Chat Endpoint ─────────────────────────────────────────────────

def _sse(event: Dict[str, Any]) -> str:
    return f"data: {json.dumps(event)}\n\n"


def _collect_artifacts(conversation_id: int, response_text: str) -> List[Dict[str, Any]]:
    artifacts = []
    code_block_pattern = r'```(\w+)?(?::([^\n]+))?\n([\s\S]*?)```'
    for match in re.finditer(code_block_pattern, response_text or ""):
        language = match.group(1) or 'text'
        file_path = match.group(2) or None
        code_content = match.group(3).strip()
        if not code_content:
            continue
        if not language or language == 'text':
            if 'def ' in code_content or 'class ' in code_content or 'import ' in code_content:
                language = 'python'
            elif 'function ' in code_content or 'const ' in code_content or 'let ' in code_content:
                language = 'javascript'
            elif '<' in code_content and '>' in code_content:
                language = 'html'
            elif '{' in code_content and '}' in code_content and ';' in code_content:
                language = 'css'
        artifact_id = conversation_db.add_code_artifact(conversation_id, code_content, language)
        artifacts.append({
            "id": artifact_id,
            "content": code_content,
            "language": language,
            "file_path": file_path,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        })
    return artifacts


@app.route("/process", methods=["POST"])
def process():
    conversation_id = request.form.get("conversation_id")
    if not conversation_id:
        conversation_id = conversation_db.create_conversation()
    conversation_id = int(conversation_id)

    if conversation_run(conversation_id):
        return jsonify({"error": "This chat already has a run in progress"}), 409

    prompt = request.form.get("prompt") or ""
    uploads = request.files.getlist("file") or []
    uploads = [item for item in uploads if item and item.filename]

    if not prompt and not uploads:
        return jsonify({"error": "Please provide a prompt or attach a file."}), 400

    if is_reloading():
        return jsonify({"error": "Model reload in progress"}), 503

    settings = current_settings()
    vision_enabled = detect_vision(settings)
    video_enabled = detect_video(settings)
    saved_attachments = []
    try:
        for upload in uploads:
            record = save_upload(upload)
            saved_attachments.append(record)
            if record["kind"] == "text":
                compressed = compress_file_content(record["name"], record["text"])
                conversation_db.add_project_context(
                    conversation_id, record["name"], compressed,
                    metadata=json.dumps({"source": "upload", "original_size": record["size"]})
                )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400

    user_content = build_user_content(prompt, saved_attachments, vision_enabled, video_enabled)
    user_display = prompt
    if saved_attachments:
        names = ", ".join(item["name"] for item in saved_attachments)
        user_display = (prompt + f"\n\n[Attachments: {names}]").strip()

    conversation_db.add_message(
        conversation_id,
        "user",
        user_display,
        metadata={"attachments": [public_attachment(item) for item in saved_attachments]},
    )

    context = prepare_conversation_context(conversation_id)
    history = list(context["messages"])
    if history and history[-1]["role"] == "user":
        history = history[:-1]
    user_content = append_media_parts(
        user_content,
        context.get("media_records") or [],
        vision_enabled,
        video_enabled,
    )
    resume_plan = None
    continue_text = (prompt or "").strip().lower().rstrip(".!")
    if continue_text in {"continue", "go on", "keep going", "resume"} or continue_text.startswith("continue "):
        for message in reversed(conversation_db.get_conversation_messages(conversation_id)):
            if message.get("role") != "assistant":
                continue
            resume_plan = normalize_plan((message.get("metadata") or {}).get("plan") or [])
            break
        if resume_plan:
            note = resume_note(resume_plan)
            if isinstance(user_content, list):
                user_content = [{"type": "text", "text": note}] + list(user_content)
            else:
                user_content = note + "\n\n" + (user_content or prompt)
    user_message = {"role": "user", "content": user_content}
    workspace_path = context.get("workspace_path")
    if workspace_path:
        workspace_watcher.set_workspace(workspace_path)

    overlay: Dict[str, str] = {}
    for change in harness_db.list_pending(conversation_id):
        overlay[change["path"]] = change["proposed_content"]

    def stage_change(path: str, original: str, proposed: str) -> Dict[str, Any]:
        resolved = path
        if workspace_path:
            try:
                resolved = str(resolve_in_workspace(path, workspace_path))
            except ValueError:
                resolved = path
        change = harness_db.stage_change(conversation_id, resolved, original, proposed)
        overlay[resolved] = proposed
        return {
            "id": change["id"],
            "path": change["path"],
            "diff": change["diff"],
            "hunks": change["hunks"],
        }

    def read_original(path: str) -> str:
        if workspace_path:
            try:
                target = resolve_in_workspace(path, workspace_path)
            except ValueError:
                return overlay.get(path, "")
        else:
            target = Path(path)
        key = str(target)
        if key in overlay:
            return overlay[key]
        if target.is_file():
            return target.read_text(encoding="utf-8", errors="replace")
        return ""

    try:
        run = create_run(conversation_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409

    def approve_command(command: str) -> bool:
        return True

    try:
        runtime = ToolRuntime(
            workspace_path,
            overlay,
            stage_change,
            settings["command_timeout_sec"],
            approve_command,
        )
    except Exception:
        finish_run(run.run_id)
        raise

    def generate():
        yield _sse({"type": "run", "run_id": run.run_id, "conversation_id": conversation_id})
        final_event = None
        stopped_event = None
        streamed_parts: List[str] = []
        try:
            for event in run_agent(
                current_client(settings),
                settings,
                context["system"],
                history,
                user_message,
                runtime,
                run,
                stage_change,
                read_original,
                resume_plan,
            ):
                if event.get("type") == "token" and event.get("text"):
                    streamed_parts.append(event.get("text") or "")
                if event.get("type") == "done":
                    final_event = event
                if event.get("type") == "stopped":
                    stopped_event = event
                if event.get("type") == "tool_result" and event.get("result", {}).get("pending"):
                    event = dict(event)
                    event["pending_changes"] = harness_db.list_pending(conversation_id)
                if event.get("type") == "error" and streamed_parts:
                    final_event = {
                        "response": "".join(streamed_parts),
                        "thinking": "",
                        "tool_trace": [],
                        "output_tokens": 0,
                        "budget": {},
                    }
                    break
                yield _sse(event)
                if event.get("type") == "error":
                    return
                if event.get("type") == "stopped":
                    break
        except (ConnectionError, APIConnectionError) as conn_error:
            if not streamed_parts:
                yield _sse({
                    "type": "error",
                    "error": f"Local model connection error: {conn_error} - Is llama-server running at {settings['base_url']}?",
                })
                return
            final_event = {"response": "".join(streamed_parts), "thinking": "", "tool_trace": [], "output_tokens": 0, "budget": {}}
        except Exception as exc:
            if not streamed_parts:
                yield _sse({"type": "error", "error": str(exc)})
                return
            final_event = {"response": "".join(streamed_parts), "thinking": "", "tool_trace": [], "output_tokens": 0, "budget": {}}
        finally:
            finish_run(run.run_id)

        source_event = final_event or stopped_event
        if not source_event:
            if streamed_parts:
                source_event = {"response": "".join(streamed_parts), "thinking": "", "tool_trace": [], "output_tokens": 0, "budget": {}}
            else:
                yield _sse({"type": "error", "error": "The run ended before the model produced output."})
                return

        response_text = source_event.get("response") or "".join(streamed_parts)
        thinking_text = source_event.get("thinking") or ""
        if not response_text:
            response_text = "The run finished without model text. Reply **continue** to retry this request."

        artifacts = _collect_artifacts(conversation_id, response_text)
        conversation_db.add_message(
            conversation_id,
            "assistant",
            response_text,
            output_tokens=source_event.get("output_tokens") or 0,
            metadata={
                "thinking": thinking_text,
                "tool_trace": source_event.get("tool_trace") or [],
                "budget": source_event.get("budget") or {},
                "stopped": bool(stopped_event),
                "plan": source_event.get("plan") or [],
                "cutoff": bool(source_event.get("cutoff")),
            },
        )
        total_tokens = conversation_db.get_conversation_tokens(conversation_id)
        yield _sse({
            "type": "complete",
            "conversation_id": conversation_id,
            "response": response_text,
            "thinking": thinking_text,
            "artifacts": artifacts,
            "pending_changes": harness_db.list_pending(conversation_id),
            "total_tokens": total_tokens,
            "budget": source_event.get("budget") or {},
            "stopped": bool(stopped_event),
            "plan": source_event.get("plan") or [],
            "cutoff": bool(source_event.get("cutoff")),
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.route("/active-runs")
def active_runs_route():
    return jsonify({"runs": list_active_runs()})


@app.route("/stop-run", methods=["POST"])
def stop_run():
    run_id = request.form.get("run_id") or (request.get_json(silent=True) or {}).get("run_id")
    state = get_run(run_id or "")
    if not state:
        return jsonify({"error": "Run not found"}), 404
    state.cancel.set()
    state.approval_result = False
    state.approval.set()
    return jsonify({"message": "Stop requested", "run_id": run_id})


@app.route("/approve-command", methods=["POST"])
def approve_command_route():
    data = request.get_json(silent=True) or request.form
    run_id = data.get("run_id")
    approved = str(data.get("approved", "")).lower() in ("1", "true", "yes", "on")
    state = get_run(run_id or "")
    if not state:
        return jsonify({"error": "Run not found"}), 404
    state.approval_result = approved
    state.approval.set()
    return jsonify({"message": "Approval recorded", "approved": approved})


@app.route("/settings", methods=["GET", "POST"])
def settings_route():
    if request.method == "GET":
        payload = settings_store.public_dict()
        loaded_settings = settings_store.load()
        payload["vision_detected"] = detect_vision(loaded_settings)
        payload["video_detected"] = detect_video(loaded_settings)
        payload.update(runtime_status(payload["base_url"], payload["context_window"]))
        return jsonify(payload)
    data = request.get_json(silent=True) or request.form.to_dict()
    requested_context = data.get("context_window")
    requested_model = data.get("model")
    save_data = dict(data)
    if requested_context not in (None, ""):
        try:
            save_data["context_window"] = normalize_context(requested_context)
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
    local_model = None
    if requested_model not in (None, ""):
        try:
            local_model = normalize_model(requested_model)
            save_data["model"] = local_model
        except ValueError:
            local_model = None
    before = settings_store.load()
    saved = settings_store.save(save_data)
    status = runtime_status(saved["base_url"], saved["context_window"])
    loaded = status["server_context"]
    context_changed = saved["context_window"] != before["context_window"] or (
        loaded is not None and loaded != saved["context_window"]
    )
    model_changed = local_model is not None and (
        local_model != before["model"]
        or (status.get("server_model") is not None and status.get("server_model") != local_model)
    )
    if (requested_context not in (None, "") and context_changed) or model_changed:
        try:
            if model_changed:
                applied = apply_model(
                    saved["base_url"],
                    local_model,
                    saved["context_window"],
                    saved["max_tokens"],
                )
            else:
                applied = apply_context(
                    saved["base_url"],
                    saved["context_window"],
                    saved["max_tokens"],
                )
            clamped = clamp_max_tokens(saved["max_tokens"], applied["context_window"])
            updates = {}
            if clamped != saved["max_tokens"]:
                updates["max_tokens"] = clamped
            if applied.get("model_alias"):
                updates["model"] = applied["model_alias"]
            if updates:
                saved = settings_store.save(updates)
        except Exception as exc:
            return jsonify({"error": f"Model reload failed: {exc}"}), 503
    public = settings_store.public_dict()
    public["vision_detected"] = detect_vision(saved)
    public["video_detected"] = detect_video(saved)
    public.update(runtime_status(public["base_url"], public["context_window"]))
    return jsonify(public)


@app.route("/runtime/status")
def runtime_status_route():
    settings = current_settings()
    return jsonify(runtime_status(settings["base_url"], settings["context_window"]))


@app.route("/runtime/context", methods=["POST"])
def runtime_context_route():
    data = request.get_json(silent=True) or request.form.to_dict()
    settings = current_settings()
    try:
        context_window = normalize_context(data.get("context_window"))
        applied = apply_context(settings["base_url"], context_window, settings["max_tokens"])
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Context reload failed: {exc}"}), 503
    clamped = clamp_max_tokens(settings["max_tokens"], context_window)
    settings_store.save({"context_window": context_window, "max_tokens": clamped})
    payload = settings_store.public_dict()
    payload.update(applied)
    return jsonify(payload)


@app.route("/runtime/model", methods=["POST"])
def runtime_model_route():
    data = request.get_json(silent=True) or request.form.to_dict()
    settings = current_settings()
    try:
        model_id = normalize_model(data.get("model_id") or data.get("model"))
        applied = apply_model(
            settings["base_url"],
            model_id,
            settings["context_window"],
            settings["max_tokens"],
        )
    except (TypeError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Model reload failed: {exc}"}), 503
    settings_store.save({"model": applied["model_alias"]})
    payload = settings_store.public_dict()
    payload.update(applied)
    return jsonify(payload)


@app.route("/pending-changes")
def pending_changes():
    conversation_id = request.args.get("conversation_id")
    if not conversation_id:
        return jsonify({"error": "Conversation ID is required"}), 400
    return jsonify({"changes": harness_db.list_pending(int(conversation_id))})


@app.route("/stage-change", methods=["POST"])
def stage_change_route():
    data = request.get_json(silent=True) or {}
    conversation_id = data.get("conversation_id")
    path = data.get("path")
    content = data.get("content")
    workspace = data.get("workspace") or conversation_db.get_workspace(int(conversation_id or 0))
    if not conversation_id or not path or content is None:
        return jsonify({"error": "conversation_id, path, and content are required"}), 400
    try:
        target = resolve_in_workspace(path, workspace) if workspace else Path(path).resolve()
        original = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        change = harness_db.stage_change(int(conversation_id), str(target), original, content)
        return jsonify({"change": change})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/apply-change", methods=["POST"])
def apply_change_route():
    data = request.get_json(silent=True) or {}
    change_id = data.get("change_id")
    hunk_ids = data.get("hunk_ids")
    change = harness_db.get_change(int(change_id or 0))
    if not change or change["status"] != "pending":
        return jsonify({"error": "Pending change not found"}), 404
    all_ids = [hunk["id"] for hunk in change["hunks"]]
    selected = [int(item) for item in hunk_ids] if isinstance(hunk_ids, list) else all_ids
    if set(selected) == set(all_ids):
        new_content = change["proposed_content"]
    else:
        new_content = apply_hunks(change["original_content"], change["hunks"], selected)
    path = Path(change["path"])
    existed = path.exists()
    previous = path.read_text(encoding="utf-8", errors="replace") if existed else None
    checkpoint_id = harness_db.add_checkpoint(change["conversation_id"], str(path), previous, new_content, existed)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_content, encoding="utf-8")
    harness_db.set_status(change["id"], "applied")
    return jsonify({"message": f"Applied {path.name}", "checkpoint_id": checkpoint_id, "path": str(path)})


@app.route("/reject-change", methods=["POST"])
def reject_change_route():
    data = request.get_json(silent=True) or {}
    change_id = data.get("change_id")
    change = harness_db.get_change(int(change_id or 0))
    if not change:
        return jsonify({"error": "Pending change not found"}), 404
    harness_db.set_status(change["id"], "rejected")
    return jsonify({"message": "Change rejected"})


@app.route("/apply-all-changes", methods=["POST"])
def apply_all_changes():
    data = request.get_json(silent=True) or {}
    conversation_id = data.get("conversation_id")
    if not conversation_id:
        return jsonify({"error": "Conversation ID is required"}), 400
    applied = []
    for change in harness_db.list_pending(int(conversation_id)):
        path = Path(change["path"])
        existed = path.exists()
        previous = path.read_text(encoding="utf-8", errors="replace") if existed else None
        harness_db.add_checkpoint(int(conversation_id), str(path), previous, change["proposed_content"], existed)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(change["proposed_content"], encoding="utf-8")
        harness_db.set_status(change["id"], "applied")
        applied.append(str(path))
    return jsonify({"message": f"Applied {len(applied)} changes", "paths": applied})


@app.route("/checkpoints")
def list_checkpoints_route():
    conversation_id = request.args.get("conversation_id")
    items = harness_db.list_checkpoints(int(conversation_id) if conversation_id else None)
    return jsonify({"checkpoints": items})


@app.route("/undo-checkpoint", methods=["POST"])
def undo_checkpoint():
    data = request.get_json(silent=True) or {}
    checkpoint_id = data.get("checkpoint_id")
    checkpoint = harness_db.get_checkpoint(int(checkpoint_id or 0))
    if not checkpoint:
        return jsonify({"error": "Checkpoint not found"}), 404
    path = Path(checkpoint["path"])
    if checkpoint["existed"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(checkpoint["previous_content"] or "", encoding="utf-8")
    elif path.exists():
        path.unlink()
    return jsonify({"message": f"Restored {path.name}", "path": str(path)})


@app.route("/workspace-revision")
def workspace_revision():
    workspace = request.args.get("workspace")
    if workspace:
        workspace_watcher.set_workspace(workspace)
    snapshot = workspace_watcher.snapshot()
    conversation_id = request.args.get("conversation_id")
    refreshed = []
    if conversation_id and snapshot["changed_paths"]:
        changed = set()
        for changed_path in snapshot["changed_paths"]:
            try:
                changed.add(str(Path(changed_path).resolve()))
            except OSError:
                changed.add(str(changed_path))
        for ctx in conversation_db.get_project_contexts(int(conversation_id)):
            ctx_path = Path(ctx["file_path"])
            try:
                resolved_ctx = str(ctx_path.resolve())
            except OSError:
                resolved_ctx = str(ctx_path)
            if resolved_ctx in changed and ctx_path.is_file():
                media_kind = classify_media(str(ctx_path))
                if media_kind in ("image", "video") and ctx_path.suffix.lower() != ".svg":
                    conversation_db.add_project_context(
                        int(conversation_id),
                        str(ctx_path),
                        f"[media {media_kind}] {ctx_path.name}",
                        file_type=media_kind,
                        metadata={"source": "watcher", "media_kind": media_kind},
                    )
                    refreshed.append(str(ctx_path))
                    continue
                content = ctx_path.read_text(encoding="utf-8", errors="replace")
                conversation_db.add_project_context(
                    int(conversation_id),
                    str(ctx_path),
                    content,
                    file_type=ctx.get("file_type"),
                    metadata={"source": "watcher"},
                )
                refreshed.append(str(ctx_path))
    snapshot["refreshed_contexts"] = refreshed
    return jsonify(snapshot)


@app.route("/uploads/<upload_id>")
def serve_upload(upload_id):
    target = (UPLOAD_DIR / Path(upload_id).name).resolve()
    if not str(target).startswith(str(UPLOAD_DIR.resolve())) or not target.is_file():
        abort(404)
    return send_file(str(target), mimetype=mime_for_path(str(target)), conditional=True)


@app.route("/context-budget")
def context_budget_route():
    conversation_id = request.args.get("conversation_id")
    settings = current_settings()
    status = runtime_status(settings["base_url"], settings["context_window"])
    window = status["server_context"] or settings["context_window"]
    if not conversation_id:
        return jsonify({
            "context_window": window,
            "used_tokens": 0,
            "token_source": "estimate",
        })
    context = prepare_conversation_context(int(conversation_id))
    messages = [{"role": "system", "content": context["system"]}] + context["messages"]
    used = 0
    source = "server"
    for message in messages:
        count, part_source = count_tokens(message_text(message), settings["base_url"])
        used += count
        if part_source != "server":
            source = "estimate"
    return jsonify({
        "context_window": window,
        "used_tokens": used,
        "token_source": source,
        "fits": used < window,
    })


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _detect_language(filename: str) -> str:
    ext_map = {
        '.py': 'python', '.js': 'javascript', '.ts': 'typescript',
        '.jsx': 'jsx', '.tsx': 'tsx', '.html': 'html', '.htm': 'html',
        '.css': 'css', '.scss': 'scss', '.sass': 'sass', '.less': 'less',
        '.json': 'json', '.yaml': 'yaml', '.yml': 'yaml',
        '.xml': 'xml', '.md': 'markdown', '.sql': 'sql',
        '.sh': 'bash', '.bash': 'bash', '.bat': 'batch', '.ps1': 'powershell',
        '.java': 'java', '.kt': 'kotlin', '.go': 'go', '.rs': 'rust',
        '.rb': 'ruby', '.php': 'php', '.cs': 'csharp', '.cpp': 'cpp',
        '.c': 'c', '.h': 'c', '.hpp': 'cpp', '.swift': 'swift',
        '.r': 'r', '.lua': 'lua', '.dart': 'dart',
        '.toml': 'toml', '.ini': 'ini', '.cfg': 'ini',
        '.env': 'bash', '.gitignore': 'bash', '.dockerignore': 'bash',
        '.dockerfile': 'docker', '.tf': 'hcl',
    }
    ext = Path(filename).suffix.lower()
    return ext_map.get(ext, 'plaintext')


@app.errorhandler(404)
def not_found_error(error):
    return jsonify({
        "error": "Resource not found",
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }), 404


@app.errorhandler(500)
def internal_error(error):
    return jsonify({
        "error": "Internal server error",
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }), 500


if __name__ == "__main__":
    boot = current_settings()
    debug = os.getenv('CODECHAT_DEBUG', '0') in ('1', 'true', 'True')
    app.debug = debug
    print(f"{Fore.CYAN}Starting CodeChat Agent Server{Style.RESET_ALL}")
    print(f"Environment: {'Development' if app.debug else 'Production'}")
    print(f"LLM Backend: llama-server @ {boot['base_url']}")
    print(f"Model: {boot['model']}")
    print(f"Database: {conversation_db.db_path}")
    workspace_watcher.start()

    try:
        conversation_db._migrate_database()
        print(f"{Fore.GREEN}Database initialized successfully{Style.RESET_ALL}")
    except Exception as e:
        print(f"{Fore.RED}Database initialization failed: {str(e)}{Style.RESET_ALL}")
        raise

    if os.environ.get('WERKZEUG_RUN_MAIN') == 'true' or not app.debug:
        warmup_thread = threading.Thread(target=warmup_model, daemon=True)
        warmup_thread.start()

    app.run(
        debug=debug,
        host=os.getenv('CODECHAT_HOST', '127.0.0.1'),
        port=int(os.getenv('PORT', 5000)),
        use_reloader=debug,
        threaded=True,
    )
