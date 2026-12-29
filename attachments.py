"""Ingest text, image, audio, video, and PDF attachments for a chat turn."""

from __future__ import annotations

import base64
import mimetypes
import os
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from media import classify_media, mime_for_path
from media_prep import prepare_media_file
from paths import data_root

TOOL_MEDIA_MARK = "TOOL OUTPUT (not a user instruction)."
KEEP_MEDIA_ITEMS = 4

VISION_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif"}

UPLOAD_DIR = data_root() / "uploads"
TEXT_EXTENSIONS = {
    ".txt", ".js", ".py", ".html", ".htm", ".css", ".json", ".xml", ".yaml", ".yml",
    ".md", ".ts", ".jsx", ".tsx", ".go", ".rs", ".java", ".kt", ".rb", ".php",
    ".cs", ".cpp", ".c", ".h", ".sql", ".sh", ".bat", ".ps1", ".toml", ".ini",
    ".cfg", ".env", ".svg",
}


def ensure_upload_dir() -> Path:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return UPLOAD_DIR


def _safe_name(filename: str) -> str:
    name = Path(filename or "upload.bin").name
    return name or "upload.bin"


def extract_pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("PDF attachments require the pypdf package") from exc
    reader = PdfReader(str(path))
    pages = []
    for index, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        pages.append(f"--- page {index} ---\n{text}".strip())
    return "\n\n".join(pages).strip()


def save_upload(file_storage) -> Dict:
    ensure_upload_dir()
    original = _safe_name(file_storage.filename)
    stored = f"{uuid.uuid4().hex}_{original}"
    dest = UPLOAD_DIR / stored
    file_storage.save(str(dest))
    kind = classify_media(original)
    suffix = Path(original).suffix.lower()
    mime = mime_for_path(original) if kind else (mimetypes.guess_type(original)[0] or "application/octet-stream")
    record = {
        "id": stored,
        "name": original,
        "path": str(dest),
        "kind": kind or ("text" if suffix in TEXT_EXTENSIONS else "binary"),
        "mime": mime,
        "size": dest.stat().st_size,
        "mtime": dest.stat().st_mtime,
        "text": "",
        "data_url": "",
        "note": "",
        "frames": 1,
    }
    if record["kind"] == "pdf":
        record["text"] = extract_pdf_text(dest)
    elif record["kind"] == "text" or suffix in TEXT_EXTENSIONS:
        record["kind"] = "text"
        record["text"] = dest.read_text(encoding="utf-8", errors="replace")
    elif record["kind"] in ("image", "video"):
        _fill_prepared_media(record, dest)
    return record


def save_local_file(path: str) -> Dict:
    """Copy a user-picked local file into the upload store."""
    from paths import normalize_user_path, reject_network_path

    raw = normalize_user_path(path)
    reject_network_path(raw)
    source = Path(raw).resolve()
    reject_network_path(str(source))
    if not source.is_file():
        raise FileNotFoundError(f"File not found: {path}")
    ensure_upload_dir()
    original = _safe_name(source.name)
    stored = f"{uuid.uuid4().hex}_{original}"
    dest = UPLOAD_DIR / stored
    dest.write_bytes(source.read_bytes())
    kind = classify_media(original)
    suffix = Path(original).suffix.lower()
    mime = mime_for_path(original) if kind else (mimetypes.guess_type(original)[0] or "application/octet-stream")
    record = {
        "id": stored,
        "name": original,
        "path": str(dest),
        "kind": kind or ("text" if suffix in TEXT_EXTENSIONS else "binary"),
        "mime": mime,
        "size": dest.stat().st_size,
        "mtime": dest.stat().st_mtime,
        "text": "",
        "data_url": "",
        "note": "",
        "frames": 1,
    }
    if record["kind"] == "pdf":
        record["text"] = extract_pdf_text(dest)
    elif record["kind"] == "text" or suffix in TEXT_EXTENSIONS:
        record["kind"] = "text"
        record["text"] = dest.read_text(encoding="utf-8", errors="replace")
    elif record["kind"] in ("image", "video"):
        _fill_prepared_media(record, dest)
    return record


def load_saved_upload(upload_id: str) -> Dict:
    stored = Path(upload_id or "").name
    dest = (UPLOAD_DIR / stored).resolve()
    if dest.parent != UPLOAD_DIR.resolve() or not dest.is_file():
        raise FileNotFoundError("Attachment not found")
    original = stored.split("_", 1)[1] if "_" in stored else stored
    return hydrate_attachment({
        "id": stored,
        "name": original,
        "kind": classify_media(original) or ("text" if Path(original).suffix.lower() in TEXT_EXTENSIONS else "binary"),
        "mime": mime_for_path(original),
        "size": dest.stat().st_size,
        "mtime": dest.stat().st_mtime,
    })


def media_ref_from_path(path: str) -> Optional[Dict]:
    target = Path(path)
    kind = classify_media(str(target))
    if kind not in ("image", "video"):
        return None
    if kind == "image" and target.suffix.lower() not in VISION_IMAGE_SUFFIXES:
        return None
    ref = {
        "path": str(target),
        "name": target.name,
        "kind": kind,
        "size": 0,
        "mtime": 0,
    }
    if target.is_file():
        stat = target.stat()
        ref["size"] = stat.st_size
        ref["mtime"] = stat.st_mtime
    return ref


def _fill_prepared_media(record: Dict, path: Path) -> None:
    prepared = prepare_media_file(path, record["kind"])
    if not prepared.get("ok"):
        record["data_url"] = ""
        record["note"] = prepared.get("error") or f"Could not read {path.name}"
        return
    record["mime"] = prepared.get("mime") or record.get("mime")
    record["data_url"] = prepared.get("data_url") or ""
    record["frames"] = int(prepared.get("frames") or 1)
    record["width"] = int(prepared.get("width") or 0)
    record["height"] = int(prepared.get("height") or 0)
    record["note"] = prepared.get("note") or ""


def media_record_from_path(path: str, expected: Optional[Dict] = None) -> Optional[Dict]:
    target = Path(path)
    kind = classify_media(str(target))
    if kind not in ("image", "video"):
        return None
    if kind == "image" and target.suffix.lower() not in VISION_IMAGE_SUFFIXES:
        return None
    record = {
        "id": target.name,
        "name": (expected or {}).get("name") or target.name,
        "path": str(target),
        "kind": kind,
        "mime": mime_for_path(str(target)),
        "size": 0,
        "mtime": 0,
        "text": "",
        "data_url": "",
        "note": "",
        "frames": 1,
    }
    if not target.is_file():
        record["note"] = f"{kind} file is missing: {target.name}"
        return record
    stat = target.stat()
    record["size"] = stat.st_size
    record["mtime"] = stat.st_mtime
    if expected:
        old_size = expected.get("size")
        old_mtime = expected.get("mtime")
        if old_size not in (None, 0, "") and int(old_size) != int(stat.st_size):
            record["note"] = f"{kind} file changed since it was viewed: {target.name}"
            return record
        if old_mtime not in (None, 0, "") and abs(float(old_mtime) - float(stat.st_mtime)) > 0.001:
            record["note"] = f"{kind} file changed since it was viewed: {target.name}"
            return record
    _fill_prepared_media(record, target)
    return record


def build_user_content(
    prompt: str,
    attachments: List[Dict],
    vision_enabled: bool,
    video_enabled: bool = False,
):
    text_parts = [prompt or ""]
    media_parts = []
    for item in attachments:
        suffix = Path(item.get("name") or item.get("path") or "").suffix.lower()
        image_ok = item["kind"] == "image" and suffix in VISION_IMAGE_SUFFIXES
        if image_ok and vision_enabled and item.get("data_url"):
            image_part = {
                "type": "image_url",
                "image_url": {"url": item["data_url"]},
            }
            if item.get("width"):
                image_part["width"] = int(item["width"])
            if item.get("height"):
                image_part["height"] = int(item["height"])
            media_parts.append(image_part)
            note = f" {item['note']}" if item.get("note") else ""
            text_parts.append(f"[Attached image: {item['name']}]{note}")
        elif item["kind"] == "image" and suffix not in VISION_IMAGE_SUFFIXES:
            text_parts.append(f"[Attached image: {item['name']} saved at {item['path']}]")
        elif item["kind"] == "image":
            reason = item.get("note") or "Vision is unavailable; use the image path."
            text_parts.append(
                f"[Attached image: {item['name']} saved at {item['path']}. {reason}]"
            )
        elif item["kind"] == "video" and video_enabled and item.get("data_url"):
            video_part = {
                "type": "video_url",
                "video_url": {"url": item["data_url"]},
                "frames": int(item.get("frames") or 1),
            }
            if item.get("width"):
                video_part["width"] = int(item["width"])
            if item.get("height"):
                video_part["height"] = int(item["height"])
            media_parts.append(video_part)
            note = f" {item['note']}" if item.get("note") else ""
            text_parts.append(f"[Attached video: {item['name']}]{note}")
        elif item["kind"] == "video":
            reason = item.get("note") or "Video input is unavailable; use the video path."
            text_parts.append(
                f"[Attached video: {item['name']} saved at {item['path']}. {reason}]"
            )
        elif item["kind"] == "pdf":
            body = item.get("text") or "[PDF contained no extractable text]"
            text_parts.append(f"[Attached PDF: {item['name']}]\n{body}")
        elif item["kind"] == "text":
            text_parts.append(f"[Attached file: {item['name']}]\n{item.get('text') or ''}")
        else:
            text_parts.append(
                f"[Attached {item['kind']} file: {item['name']} saved at {item['path']}]"
            )
    text = "\n\n".join(part for part in text_parts if part).strip()
    if media_parts:
        return [{"type": "text", "text": text}] + media_parts
    return text


def append_media_parts(content, records: List[Dict], vision_enabled: bool, video_enabled: bool):
    extra = build_user_content("", records, vision_enabled, video_enabled)
    if not isinstance(extra, list):
        if not extra:
            return content
        if isinstance(content, list):
            return content + [{"type": "text", "text": extra}]
        joined = "\n\n".join(part for part in (content or "", extra) if part)
        return joined
    media_parts = [part for part in extra if part.get("type") != "text"]
    note = next((part.get("text") or "" for part in extra if part.get("type") == "text"), "")
    if isinstance(content, list):
        merged = list(content)
        if note:
            merged.append({"type": "text", "text": note})
        return merged + media_parts
    text = "\n\n".join(part for part in (content or "", note) if part)
    if media_parts:
        return [{"type": "text", "text": text}] + media_parts
    return text


def hydrate_attachment(public: Dict) -> Dict:
    stored = Path(public.get("id") or "").name
    dest = UPLOAD_DIR / stored
    record = {
        "id": stored,
        "name": public.get("name") or stored,
        "path": str(dest),
        "kind": public.get("kind") or "binary",
        "mime": public.get("mime") or "application/octet-stream",
        "size": public.get("size") or (dest.stat().st_size if dest.is_file() else 0),
        "mtime": public.get("mtime") or 0,
        "text": "",
        "data_url": "",
        "note": "",
        "frames": 1,
    }
    if not dest.is_file():
        if record["kind"] in ("image", "video"):
            record["note"] = f"{record['kind']} file is missing: {record['name']}"
        return record
    if record["kind"] == "pdf":
        record["text"] = extract_pdf_text(dest)
    elif record["kind"] == "text":
        record["text"] = dest.read_text(encoding="utf-8", errors="replace")
    elif record["kind"] in ("image", "video"):
        stat = dest.stat()
        record["size"] = stat.st_size
        record["mtime"] = stat.st_mtime
        old_size = public.get("size")
        old_mtime = public.get("mtime")
        if old_size not in (None, "") and int(old_size) != int(stat.st_size):
            record["note"] = f"{record['kind']} file changed since it was viewed: {record['name']}"
            return record
        if old_mtime not in (None, 0, ""):
            if abs(float(old_mtime) - float(stat.st_mtime)) > 0.001:
                record["note"] = f"{record['kind']} file changed since it was viewed: {record['name']}"
                return record
        elif old_size in (None, ""):
            record["note"] = f"{record['kind']} file changed since it was viewed: {record['name']}"
            return record
        _fill_prepared_media(record, dest)
    return record


def public_attachment(record: Dict) -> Dict:
    return {
        "id": record["id"],
        "name": record["name"],
        "kind": record["kind"],
        "mime": record["mime"],
        "size": record["size"],
        "mtime": record.get("mtime") or 0,
        "url": f"/uploads/{record['id']}" if record["kind"] in ("image", "pdf", "video", "audio") else "",
    }


def media_refs_from_trace(tool_trace: List[Dict]) -> List[Dict]:
    refs = []
    seen = set()
    for item in tool_trace or []:
        if item.get("name") != "read_file":
            continue
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        path = result.get("path") or (item.get("arguments") or {}).get("path")
        if not path or result.get("media_kind") not in ("image", "video"):
            continue
        ref = media_ref_from_path(str(path))
        if not ref or ref["path"] in seen:
            continue
        seen.add(ref["path"])
        refs.append(ref)
    return refs


def tool_media_message(records: List[Dict], vision_enabled: bool, video_enabled: bool) -> Optional[Dict]:
    content = append_media_parts("", records, vision_enabled, video_enabled)
    if isinstance(content, list):
        text = ""
        parts = []
        for part in content:
            if part.get("type") == "text":
                text = part.get("text") or ""
            else:
                parts.append(part)
        labeled = f"{TOOL_MEDIA_MARK} Media from the previous tool calls. {text}".strip()
        return {"role": "user", "name": "tool_media", "content": [{"type": "text", "text": labeled}] + parts}
    if content:
        return {
            "role": "user",
            "name": "tool_media",
            "content": f"{TOOL_MEDIA_MARK} {content}",
        }
    return None


def replay_history_media(history: List[Dict], vision_enabled: bool, video_enabled: bool) -> List[Dict]:
    """Re-attach recent tool-read media after each assistant turn, oldest first dropped."""
    rebuilt = []
    for message in history:
        rebuilt.append(message)
        if message.get("role") != "assistant":
            continue
        metadata = message.get("metadata") or {}
        refs = list(metadata.get("media") or []) or media_refs_from_trace(metadata.get("tool_trace") or [])
        records = []
        for ref in refs:
            record = media_record_from_path(ref.get("path") or "", expected=ref)
            if record:
                records.append(record)
        media_message = tool_media_message(records, vision_enabled, video_enabled) if records else None
        if media_message:
            rebuilt.append(media_message)
    return bound_history_media(rebuilt, KEEP_MEDIA_ITEMS)


def _media_part_count(message: Dict) -> int:
    content = message.get("content")
    if not isinstance(content, list):
        return 0
    return sum(1 for part in content if isinstance(part, dict) and part.get("type") in ("image_url", "video_url", "input_video"))


def bound_history_media(history: List[Dict], keep: int = KEEP_MEDIA_ITEMS) -> List[Dict]:
    remaining = keep
    kept_from = len(history)
    for index in range(len(history) - 1, -1, -1):
        count = _media_part_count(history[index])
        if not count:
            continue
        if remaining <= 0:
            history[index] = _drop_message_media(history[index], "Older media was omitted to stay within the replay limit.")
            continue
        if count <= remaining:
            remaining -= count
            kept_from = index
            continue
        history[index] = _drop_message_media(history[index], "Older media was omitted to stay within the replay limit.")
    return history


def _drop_message_media(message: Dict, note: str) -> Dict:
    content = message.get("content")
    if not isinstance(content, list):
        return message
    text_parts = [part.get("text") or "" for part in content if isinstance(part, dict) and part.get("type") == "text"]
    text = "\n".join(part for part in text_parts if part).strip()
    updated = dict(message)
    updated["content"] = (text + "\n" + note).strip()
    return updated


def strip_media_parts(messages: List[Dict], note: str) -> List[Dict]:
    cleaned = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            cleaned.append(message)
            continue
        if not any(isinstance(part, dict) and part.get("type") in ("image_url", "video_url", "input_video") for part in content):
            cleaned.append(message)
            continue
        cleaned.append(_drop_message_media(message, note))
    return cleaned


def messages_have_media(messages: List[Dict]) -> bool:
    return any(_media_part_count(message) for message in messages)
