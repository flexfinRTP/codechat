"""Workspace media classification, path resolution, and MIME helpers."""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path
from typing import Optional
from urllib.parse import quote, unquote, urlparse

IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".webm", ".ogv", ".mov", ".m4v", ".mkv",
}
AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".ogg", ".oga", ".flac", ".m4a", ".aac", ".opus", ".wma",
}
PDF_EXTENSIONS = {".pdf"}

MEDIA_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | PDF_EXTENSIONS

MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".avif": "image/avif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".mov": "video/quicktime",
    ".m4v": "video/x-m4v",
    ".mkv": "video/x-matroska",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".opus": "audio/opus",
    ".wma": "audio/x-ms-wma",
    ".pdf": "application/pdf",
}


def _suffix(path: str) -> str:
    cleaned = unquote(str(path or "")).split("?", 1)[0].split("#", 1)[0]
    return Path(cleaned).suffix.lower()


def classify_media(path: str) -> Optional[str]:
    """Return image, video, audio, pdf, or None."""
    ext = _suffix(path)
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in PDF_EXTENSIONS:
        return "pdf"
    return None


def mime_for_path(path: str) -> str:
    ext = _suffix(path)
    if ext in MIME_BY_EXT:
        return MIME_BY_EXT[ext]
    guessed = mimetypes.guess_type(str(path))[0]
    return guessed or "application/octet-stream"


def _strip_file_url(raw: str) -> str:
    value = raw.strip().strip('"').strip("'")
    if value.lower().startswith("file:"):
        parsed = urlparse(value)
        path = unquote(parsed.path or "")
        if os.name == "nt" and path.startswith("/") and len(path) > 2 and path[2] == ":":
            path = path[1:]
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            path = f"//{parsed.netloc}{path}"
        return path
    return unquote(value)


def resolve_media_path(path: str, workspace: Optional[str] = None) -> Path:
    """Resolve a user-supplied media path against an optional workspace."""
    raw = _strip_file_url(path or "")
    if not raw:
        raise ValueError("Path is required")

    candidate = Path(raw)
    if not candidate.is_absolute() and workspace:
        candidate = Path(workspace) / raw
    return candidate.resolve()


def media_payload(path: Path, kind: Optional[str] = None) -> dict:
    kind = kind or classify_media(str(path))
    encoded = quote(str(path), safe="")
    return {
        "path": str(path),
        "name": path.name,
        "media_kind": kind,
        "is_image": kind == "image",
        "is_video": kind == "video",
        "is_audio": kind == "audio",
        "is_pdf": kind == "pdf",
        "media_url": f"/workspace-media?path={encoded}",
        "image_url": f"/workspace-image?path={encoded}" if kind == "image" else None,
        "mime": mime_for_path(str(path)),
        "size": path.stat().st_size if path.is_file() else 0,
    }
