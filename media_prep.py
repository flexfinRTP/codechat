"""Prepare image and video files for model input using ffmpeg when needed."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from media import mime_for_path

IMAGE_MAX_SIDE = 1280
IMAGE_MAX_BYTES = 1_500_000
VIDEO_MAX_SECONDS = 4.0
VIDEO_FPS = 4.0
VIDEO_MAX_FRAMES = 8
VIDEO_MAX_SIDE = 768
VIDEO_MAX_BYTES = 4_000_000
_PREP_CACHE: Dict[Tuple[str, int, int, str], Dict[str, Any]] = {}


def ffmpeg_bin() -> Optional[str]:
    return shutil.which("ffmpeg")


def ffprobe_bin() -> Optional[str]:
    return shutil.which("ffprobe")


def _run(args: list, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _cache_key(path: Path, kind: str) -> Tuple[str, int, int, str]:
    stat = path.stat()
    return (str(path.resolve()), int(stat.st_mtime), int(stat.st_size), kind)


def probe_media(path: Path) -> Dict[str, Any]:
    probe = ffprobe_bin()
    if not probe:
        return {}
    result = _run([
        probe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ])
    if result.returncode != 0:
        raise ValueError((result.stderr or b"ffprobe failed").decode("utf-8", "replace")[:240])
    try:
        payload = json.loads(result.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("ffprobe returned invalid JSON") from exc
    stream = next((item for item in payload.get("streams") or [] if item.get("codec_type") == "video"), {})
    duration = 0.0
    for raw in (stream.get("duration"), (payload.get("format") or {}).get("duration")):
        try:
            duration = float(raw)
            break
        except (TypeError, ValueError):
            continue
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    return {"duration": duration, "width": width, "height": height}


def _data_url(raw: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _prepare_image(path: Path) -> Dict[str, Any]:
    raw = path.read_bytes()
    if not raw:
        return {"ok": False, "error": f"Image file is empty: {path.name}"}
    mime = mime_for_path(str(path))
    info = {}
    try:
        info = probe_media(path)
    except ValueError as exc:
        if ffmpeg_bin() or ffprobe_bin():
            return {"ok": False, "error": f"Corrupt or unreadable image {path.name}: {exc}"}
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    if (ffprobe_bin() and (width <= 0 or height <= 0)) or (not info and not _looks_like_image(raw)):
        return {"ok": False, "error": f"Corrupt or unreadable image: {path.name}"}
    oversized = (
        path.stat().st_size > IMAGE_MAX_BYTES
        or width > IMAGE_MAX_SIDE
        or height > IMAGE_MAX_SIDE
    )
    if not oversized:
        return {
            "ok": True,
            "mime": mime,
            "data_url": _data_url(raw, mime),
            "width": width,
            "height": height,
            "frames": 1,
        }
    ffmpeg = ffmpeg_bin()
    if not ffmpeg:
        return {"ok": False, "error": f"Image {path.name} is too large to send and ffmpeg is not installed."}
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "scaled.jpg"
        scale = f"scale='min({IMAGE_MAX_SIDE},iw)':-2"
        result = _run([ffmpeg, "-y", "-i", str(path), "-vf", scale, "-frames:v", "1", str(out)])
        if result.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
            err = (result.stderr or b"ffmpeg failed").decode("utf-8", "replace")[:240]
            return {"ok": False, "error": f"Could not downscale image {path.name}: {err}"}
        scaled = out.read_bytes()
        scaled_info = {}
        try:
            scaled_info = probe_media(out)
        except ValueError:
            scaled_info = {}
        return {
            "ok": True,
            "mime": "image/jpeg",
            "data_url": _data_url(scaled, "image/jpeg"),
            "width": int(scaled_info.get("width") or 0),
            "height": int(scaled_info.get("height") or 0),
            "frames": 1,
            "note": f"Downscaled {path.name} to fit the vision input limit.",
        }


def _looks_like_image(raw: bytes) -> bool:
    return raw.startswith((
        b"\x89PNG\r\n\x1a\n",
        b"\xff\xd8\xff",
        b"GIF87a",
        b"GIF89a",
        b"BM",
        b"RIFF",
    )) or raw[4:12] == b"ftypavif"


def _prepare_video(path: Path) -> Dict[str, Any]:
    ffmpeg = ffmpeg_bin()
    if not ffmpeg:
        return {"ok": False, "error": f"Video {path.name} cannot be sent because ffmpeg is not installed."}
    try:
        info = probe_media(path)
    except ValueError as exc:
        return {"ok": False, "error": f"Corrupt or unreadable video {path.name}: {exc}"}
    duration = float(info.get("duration") or 0.0)
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    size = path.stat().st_size
    needs_prep = (
        duration > VIDEO_MAX_SECONDS
        or size > VIDEO_MAX_BYTES
        or width > VIDEO_MAX_SIDE
        or height > VIDEO_MAX_SIDE
        or duration <= 0
    )
    frames = max(1, min(VIDEO_MAX_FRAMES, int(round(min(duration or VIDEO_MAX_SECONDS, VIDEO_MAX_SECONDS) * VIDEO_FPS))))
    if not needs_prep:
        raw = path.read_bytes()
        if not raw:
            return {"ok": False, "error": f"Video file is empty: {path.name}"}
        mime = mime_for_path(str(path))
        return {
            "ok": True,
            "mime": mime,
            "data_url": _data_url(raw, mime),
            "width": width,
            "height": height,
            "duration": duration,
            "frames": frames,
        }
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "clip.mp4"
        vf = f"fps={VIDEO_FPS},scale='min({VIDEO_MAX_SIDE},iw)':-2"
        result = _run([
            ffmpeg, "-y", "-i", str(path), "-t", str(VIDEO_MAX_SECONDS),
            "-vf", vf, "-an", "-pix_fmt", "yuv420p", str(out),
        ], timeout=45)
        if result.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
            err = (result.stderr or b"ffmpeg failed").decode("utf-8", "replace")[:240]
            return {"ok": False, "error": f"Could not prepare video {path.name}: {err}"}
        prepared = out.read_bytes()
        out_info = {}
        try:
            out_info = probe_media(out)
        except ValueError:
            out_info = {}
        out_duration = float(out_info.get("duration") or min(duration or VIDEO_MAX_SECONDS, VIDEO_MAX_SECONDS))
        frames = max(1, min(VIDEO_MAX_FRAMES, int(round(out_duration * VIDEO_FPS))))
        return {
            "ok": True,
            "mime": "video/mp4",
            "data_url": _data_url(prepared, "video/mp4"),
            "width": int(out_info.get("width") or 0),
            "height": int(out_info.get("height") or 0),
            "duration": out_duration,
            "frames": frames,
            "note": f"Trimmed or downsampled {path.name} to {VIDEO_MAX_SECONDS:.0f}s at {VIDEO_FPS:.0f} fps.",
        }


def prepare_media_file(path: Path, kind: str) -> Dict[str, Any]:
    """Return a prepared data URL or a clear error for one image or video file."""
    if not path.is_file():
        return {"ok": False, "error": f"Media file is missing: {path}"}
    key = _cache_key(path, kind)
    cached = _PREP_CACHE.get(key)
    if cached:
        return dict(cached)
    try:
        if kind == "image":
            result = _prepare_image(path)
        elif kind == "video":
            result = _prepare_video(path)
        else:
            result = {"ok": False, "error": f"Unsupported media kind: {kind}"}
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        result = {"ok": False, "error": f"Could not read media {path.name}: {exc}"}
    if len(_PREP_CACHE) >= 64:
        _PREP_CACHE.clear()
    _PREP_CACHE[key] = dict(result)
    return result
