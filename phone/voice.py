"""Local speech-to-text and spoken replies. CPU only, no cloud APIs."""

from __future__ import annotations

import io
import os
import re
import threading
import wave
from pathlib import Path
from typing import Optional

from phone.paths import kokoro_root, whisper_root

WHISPER_MODEL = os.getenv("CODECHAT_PHONE_WHISPER") or "small"
KOKORO_VOICE = os.getenv("CODECHAT_PHONE_VOICE") or "af_heart"
KOKORO_MODEL = "kokoro-v1.0.onnx"
KOKORO_VOICES = "voices-v1.0.bin"

_whisper = None
_kokoro = None
_whisper_lock = threading.Lock()
_kokoro_lock = threading.Lock()
_SPEAK_LOCK = threading.Lock()

_MARKDOWN = re.compile(r"[#*_`>~]+")
_FENCE = re.compile(r"```[\s\S]*?```")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def whisper_model_dir() -> Optional[Path]:
    matches = sorted(whisper_root().rglob("model.bin"))
    if matches:
        return matches[0].parent
    return None


def whisper_ready() -> bool:
    return whisper_model_dir() is not None


def kokoro_model_path() -> Path:
    return kokoro_root() / KOKORO_MODEL


def kokoro_voices_path() -> Path:
    return kokoro_root() / KOKORO_VOICES


def kokoro_ready() -> bool:
    return kokoro_model_path().is_file() and kokoro_voices_path().is_file()


def _load_whisper():
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            from faster_whisper import WhisperModel

            local_model = whisper_model_dir()
            if local_model is None:
                raise RuntimeError("Local Whisper files are missing. Phone voice stays offline.")
            _whisper = WhisperModel(
                str(local_model),
                device="cpu",
                compute_type="int8",
                local_files_only=True,
            )
        return _whisper


def _load_kokoro():
    global _kokoro
    with _kokoro_lock:
        if _kokoro is None:
            if not kokoro_ready():
                raise RuntimeError("Kokoro voice files are missing from the local voice folder.")
            from kokoro_onnx import Kokoro

            _kokoro = Kokoro(str(kokoro_model_path()), str(kokoro_voices_path()))
        return _kokoro


def transcribe_file(path: Path) -> str:
    model = _load_whisper()
    segments, _info = model.transcribe(
        str(path),
        language="en",
        vad_filter=True,
        condition_on_previous_text=False,
        beam_size=5,
    )
    parts = [segment.text.strip() for segment in segments if segment.text and segment.text.strip()]
    return " ".join(parts).strip()


def speakable_text(text: str) -> str:
    cleaned = _FENCE.sub(" ", text or "")
    cleaned = _LINK.sub(r"\1", cleaned)
    cleaned = _MARKDOWN.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > 1200:
        cleaned = cleaned[:1197].rsplit(" ", 1)[0] + "."
    return cleaned


def synthesize_wav(text: str) -> bytes:
    spoken = speakable_text(text)
    if not spoken:
        raise ValueError("Nothing to speak")
    kokoro = _load_kokoro()
    with _SPEAK_LOCK:
        samples, sample_rate = kokoro.create(
            spoken,
            voice=KOKORO_VOICE,
            speed=1.0,
            lang="en-us",
        )
    return _wav_bytes(samples, int(sample_rate))


def _wav_bytes(samples, sample_rate: int) -> bytes:
    import numpy as np

    audio = np.asarray(samples, dtype=np.float32)
    audio = np.clip(audio, -1.0, 1.0)
    pcm = (audio * 32767.0).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())
    return buffer.getvalue()


def voice_status() -> dict:
    return {
        "whisper": whisper_ready(),
        "kokoro": kokoro_ready(),
        "stt": "faster-whisper",
        "tts": "kokoro",
        "device": "cpu",
    }
