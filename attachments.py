"""Ingest text, image, audio, video, and PDF attachments for a chat turn."""

from __future__ import annotations

import base64
import mimetypes
import os
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from media import classify_media, mime_for_path
from paths import data_root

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
        "text": "",
        "data_url": "",
    }
    if record["kind"] == "pdf":
        record["text"] = extract_pdf_text(dest)
    elif record["kind"] == "text" or suffix in TEXT_EXTENSIONS:
        record["kind"] = "text"
        record["text"] = dest.read_text(encoding="utf-8", errors="replace")
    elif record["kind"] == "image":
        encoded = base64.b64encode(dest.read_bytes()).decode("ascii")
        record["data_url"] = f"data:{mime};base64,{encoded}"
    elif record["kind"] == "video":
        encoded = base64.b64encode(dest.read_bytes()).decode("ascii")
        record["data_url"] = f"data:{mime};base64,{encoded}"
    return record


def media_record_from_path(path: str) -> Optional[Dict]:
    target = Path(path)
    if not target.is_file():
        return None
    kind = classify_media(str(target))
    if kind not in ("image", "video"):
        return None
    if kind == "image" and target.suffix.lower() not in VISION_IMAGE_SUFFIXES:
        return None
    mime = mime_for_path(str(target))
    encoded = base64.b64encode(target.read_bytes()).decode("ascii")
    return {
        "id": target.name,
        "name": target.name,
        "path": str(target),
        "kind": kind,
        "mime": mime,
        "size": target.stat().st_size,
        "text": "",
        "data_url": f"data:{mime};base64,{encoded}",
    }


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
            media_parts.append({
                "type": "image_url",
                "image_url": {"url": item["data_url"]},
            })
            text_parts.append(f"[Attached image: {item['name']}]")
        elif item["kind"] == "image" and suffix not in VISION_IMAGE_SUFFIXES:
            text_parts.append(f"[Attached image: {item['name']} saved at {item['path']}]")
        elif item["kind"] == "image":
            text_parts.append(
                f"[Attached image: {item['name']} saved at {item['path']}. Vision is unavailable; use the image path.]"
            )
        elif item["kind"] == "video" and video_enabled and item.get("data_url"):
            media_parts.append({
                "type": "video_url",
                "video_url": {"url": item["data_url"]},
            })
            text_parts.append(f"[Attached video: {item['name']}]")
        elif item["kind"] == "video":
            text_parts.append(
                f"[Attached video: {item['name']} saved at {item['path']}. Video input is unavailable; use the video path.]"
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
        "text": "",
        "data_url": "",
    }
    if not dest.is_file():
        return record
    if record["kind"] == "pdf":
        record["text"] = extract_pdf_text(dest)
    elif record["kind"] == "text":
        record["text"] = dest.read_text(encoding="utf-8", errors="replace")
    elif record["kind"] in ("image", "video"):
        encoded = base64.b64encode(dest.read_bytes()).decode("ascii")
        record["data_url"] = f"data:{record['mime']};base64,{encoded}"
    return record


def public_attachment(record: Dict) -> Dict:
    return {
        "id": record["id"],
        "name": record["name"],
        "kind": record["kind"],
        "mime": record["mime"],
        "size": record["size"],
        "url": f"/uploads/{record['id']}" if record["kind"] in ("image", "pdf", "video", "audio") else "",
    }
