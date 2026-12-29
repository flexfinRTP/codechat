"""HTTPS LAN chat server for phones. No tools, workspace, or shell."""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any, Dict, Optional

import json

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    make_response,
    request,
    send_file,
    send_from_directory,
    stream_with_context,
)

from attachments import UPLOAD_DIR, ensure_upload_dir, save_upload
from database import ConversationDatabase
from paths import data_root, resource_root
from phone.auth import (
    COOKIE_NAME,
    device_ok,
    ensure_pin,
    issue_device,
    verify_pin,
)
from phone.certs import ca_cert_path
from phone.chat import model_status, request_stop, stream_phone_chat
from phone.lan import host_allowed
from phone.paths import package_root
from phone.store import (
    attachment_belongs_to_phone,
    create_phone_conversation,
    delete_phone_conversation,
    list_phone_conversations,
    maybe_autotitle,
    phone_messages,
    rename_phone_conversation,
    require_phone_conversation,
)
from phone.voice import synthesize_wav, transcribe_file, voice_status

MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_AUDIO_BYTES = 8 * 1024 * 1024
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
AUDIO_TYPES = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".oga", ".webm", ".mp4", ".flac"}


def _json_error(message: str, status: int = 400):
    return jsonify({"error": message}), status


def create_app(
    db: Optional[ConversationDatabase] = None,
    *,
    transcribe=None,
    speak=None,
) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(package_root() / "templates"),
        static_folder=str(package_root() / "static"),
        static_url_path="/static",
    )
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
    conversation_db = db or ConversationDatabase(str(data_root() / "conversations.db"))
    ensure_upload_dir()
    transcribe_fn = transcribe or transcribe_file
    speak_fn = speak or synthesize_wav

    def paired() -> bool:
        return device_ok(request.cookies.get(COOKIE_NAME))

    @app.before_request
    def _guard():
        if not host_allowed(request.host or request.headers.get("Host") or ""):
            return _json_error("Host is not allowed", 403)
        if request.path.startswith("/setup") or request.path in {"/ca.crt", "/health"}:
            return None
        if request.path.startswith("/static/") or request.path.startswith("/fonts/") or request.path.startswith("/vendor/"):
            return None
        if request.path in {"/", "/manifest.webmanifest", "/sw.js", "/apple-touch-icon.png"}:
            return None
        if request.path == "/api/pair" and request.method == "POST":
            return None
        if request.path.startswith("/api/") or request.path.startswith("/uploads/"):
            if not paired():
                return _json_error("Pair this phone first", 401)
        origin = (request.headers.get("Origin") or "").strip()
        if origin and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            from urllib.parse import urlparse

            parsed = urlparse(origin)
            if parsed.netloc and parsed.netloc != (request.host or ""):
                return _json_error("Origin does not match Host", 403)
        return None

    @app.after_request
    def _headers(response: Response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
            "font-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
        return response

    @app.route("/health")
    def health():
        return jsonify({"ok": True, "app": "codechat-phone"})

    @app.route("/ca.crt")
    def ca_cert():
        path = ca_cert_path()
        if not path.is_file():
            abort(404)
        return send_file(path, mimetype="application/x-x509-ca-cert", download_name="codechat-phone-ca.crt")

    @app.route("/setup")
    def setup_page():
        return send_from_directory(package_root() / "templates", "setup.html")

    @app.route("/")
    def index():
        return send_from_directory(package_root() / "templates", "index.html")

    @app.route("/manifest.webmanifest")
    def manifest():
        return send_from_directory(package_root() / "static", "manifest.webmanifest")

    @app.route("/sw.js")
    def service_worker():
        response = send_from_directory(package_root() / "static", "sw.js")
        response.headers["Service-Worker-Allowed"] = "/"
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.route("/apple-touch-icon.png")
    @app.route("/apple-touch-icon-precomposed.png")
    def apple_icon():
        icon = package_root() / "static" / "apple-touch-icon.png"
        return send_file(icon, mimetype="image/png")

    @app.route("/icon-192.png")
    def icon_192():
        return send_file(package_root() / "static" / "icon-192.png", mimetype="image/png")

    @app.route("/icon-512.png")
    def icon_512():
        return send_file(package_root() / "static" / "icon-512.png", mimetype="image/png")

    @app.route("/fonts/<path:name>")
    def fonts(name: str):
        return send_from_directory(resource_root() / "static" / "vendor" / "fonts", name)

    @app.route("/vendor/<path:name>")
    def vendor(name: str):
        allowed = {
            "marked/marked.min.js",
            "dompurify/purify.min.js",
        }
        if name.replace("\\", "/") not in allowed:
            abort(404)
        return send_from_directory(resource_root() / "static" / "vendor", name)

    @app.route("/api/pair", methods=["POST"])
    def pair():
        payload = request.get_json(silent=True) or {}
        pin = payload.get("pin") or request.form.get("pin") or ""
        ok, detail = verify_pin(str(pin))
        if not ok:
            return _json_error(detail, 403)
        token = issue_device()
        response = make_response(jsonify({"ok": True}))
        response.set_cookie(
            COOKIE_NAME,
            token,
            httponly=True,
            secure=request.is_secure,
            samesite="Strict",
            max_age=60 * 60 * 24 * 365,
            path="/",
        )
        return response

    @app.route("/api/session")
    def session_state():
        return jsonify({"paired": True, "voice": voice_status(), "model": model_status(conversation_db)})

    @app.route("/api/status")
    def status():
        return jsonify({"voice": voice_status(), "model": model_status(conversation_db)})

    @app.route("/api/conversations")
    def conversations():
        return jsonify({"conversations": list_phone_conversations(conversation_db)})

    @app.route("/api/conversations", methods=["POST"])
    def new_conversation():
        payload = request.get_json(silent=True) or {}
        conversation_id = create_phone_conversation(conversation_db, payload.get("name") or "New chat")
        return jsonify({"id": conversation_id, "name": conversation_db.get_conversation_name(conversation_id)})

    @app.route("/api/conversations/<int:conversation_id>")
    def load_conversation(conversation_id: int):
        try:
            require_phone_conversation(conversation_db, conversation_id)
        except KeyError:
            return _json_error("Phone chat not found", 404)
        return jsonify(
            {
                "id": conversation_id,
                "name": conversation_db.get_conversation_name(conversation_id),
                "messages": phone_messages(conversation_db, conversation_id),
            }
        )

    @app.route("/api/conversations/<int:conversation_id>/rename", methods=["POST"])
    def rename_conversation(conversation_id: int):
        payload = request.get_json(silent=True) or {}
        try:
            rename_phone_conversation(conversation_db, conversation_id, payload.get("name") or "")
        except KeyError:
            return _json_error("Phone chat not found", 404)
        except ValueError as exc:
            return _json_error(str(exc), 400)
        return jsonify({"ok": True, "name": conversation_db.get_conversation_name(conversation_id)})

    @app.route("/api/conversations/<int:conversation_id>/delete", methods=["POST"])
    def delete_conversation(conversation_id: int):
        try:
            delete_phone_conversation(conversation_db, conversation_id)
        except KeyError:
            return _json_error("Phone chat not found", 404)
        return jsonify({"ok": True})

    def _upload_bytes(upload) -> bytes:
        data = upload.read()
        if not isinstance(data, bytes):
            data = bytes(data or b"")
        try:
            upload.close()
        except Exception:
            pass
        upload.stream = io.BytesIO(data)
        return data

    def _save_image(upload) -> Dict[str, Any]:
        suffix = Path(upload.filename or "").suffix.lower()
        if suffix not in IMAGE_TYPES:
            raise ValueError("Attach a photo (png, jpg, webp, gif).")
        data = _upload_bytes(upload)
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("That photo is too large.")
        record = save_upload(upload)
        if record.get("kind") != "image":
            raise ValueError("Attach a photo.")
        return record

    def _save_voice(upload) -> Path:
        suffix = Path(upload.filename or "voice.m4a").suffix.lower() or ".m4a"
        if suffix not in AUDIO_TYPES:
            suffix = ".m4a"
        upload.filename = f"voice{suffix}"
        data = _upload_bytes(upload)
        if len(data) > MAX_AUDIO_BYTES:
            raise ValueError("That voice clip is too long.")
        if len(data) < 16:
            raise ValueError("The voice clip was empty.")
        record = save_upload(upload)
        return Path(record["path"])

    @app.route("/api/chat", methods=["POST"])
    def chat():
        conversation_id = request.form.get("conversation_id") or (request.get_json(silent=True) or {}).get("conversation_id")
        prompt = (request.form.get("prompt") or (request.get_json(silent=True) or {}).get("prompt") or "").strip()
        created = False
        if not conversation_id:
            conversation_id = create_phone_conversation(conversation_db)
            created = True
        try:
            conversation_id = int(conversation_id)
            require_phone_conversation(conversation_db, conversation_id)
        except (TypeError, ValueError, KeyError):
            return _json_error("Phone chat not found", 404)

        attachments = []
        transcript = ""
        voice = False
        try:
            for upload in request.files.getlist("image"):
                if upload and upload.filename:
                    attachments.append(_save_image(upload))
            audio = request.files.get("voice")
            if audio and audio.filename:
                voice = True
                path = _save_voice(audio)
                transcript = transcribe_fn(path)
                if not transcript:
                    return _json_error("Could not hear any speech in that clip.", 400)
                if prompt:
                    prompt = f"{prompt}\n\n{transcript}"
                else:
                    prompt = transcript
        except ValueError as exc:
            return _json_error(str(exc), 400)
        except Exception as exc:
            return _json_error(str(exc), 400)

        if not prompt and not attachments:
            return _json_error("Type a message, add a photo, or talk.", 400)

        maybe_autotitle(conversation_db, conversation_id, prompt or "Photo")
        public = []
        for item in attachments:
            public.append(item)

        def generate():
            if created:
                yield f"data: {{\"type\": \"conversation\", \"id\": {conversation_id}}}\n\n"
            if transcript:
                yield f"data: {json.dumps({'type': 'transcript', 'text': transcript}, ensure_ascii=False)}\n\n"
            yield from stream_phone_chat(
                conversation_db,
                conversation_id,
                prompt,
                public,
                voice=voice,
                transcript=transcript,
            )

        return Response(stream_with_context(generate()), mimetype="text/event-stream")

    @app.route("/api/stop", methods=["POST"])
    def stop():
        payload = request.get_json(silent=True) or {}
        try:
            conversation_id = int(payload.get("conversation_id"))
            require_phone_conversation(conversation_db, conversation_id)
        except (TypeError, ValueError, KeyError):
            return _json_error("Phone chat not found", 404)
        request_stop(conversation_id)
        return jsonify({"ok": True})

    @app.route("/api/speak", methods=["POST"])
    def speak():
        payload = request.get_json(silent=True) or {}
        text = str(payload.get("text") or "").strip()
        if not text:
            return _json_error("Nothing to speak", 400)
        try:
            wav = speak_fn(text)
        except Exception as exc:
            return _json_error(str(exc), 500)
        return Response(wav, mimetype="audio/wav")

    @app.route("/uploads/<upload_id>")
    def uploads(upload_id: str):
        stored = Path(upload_id).name
        if not attachment_belongs_to_phone(conversation_db, stored):
            abort(404)
        path = (UPLOAD_DIR / stored).resolve()
        if path.parent != UPLOAD_DIR.resolve() or not path.is_file():
            abort(404)
        return send_file(path)

    ensure_pin()
    app.conversation_db = conversation_db  # type: ignore[attr-defined]
    return app


def create_setup_app() -> Flask:
    setup = Flask(__name__)

    @setup.before_request
    def _guard():
        if not host_allowed(request.host or request.headers.get("Host") or ""):
            return _json_error("Host is not allowed", 403)
        return None

    @setup.route("/")
    @setup.route("/setup")
    def setup_page():
        return send_from_directory(package_root() / "templates", "setup.html")

    @setup.route("/ca.crt")
    def ca_cert():
        path = ca_cert_path()
        if not path.is_file():
            abort(404)
        return send_file(path, mimetype="application/x-x509-ca-cert", download_name="codechat-phone-ca.crt")

    @setup.route("/health")
    def health():
        return jsonify({"ok": True, "setup": True})

    @setup.route("/static/<path:name>")
    def setup_static(name: str):
        return send_from_directory(package_root() / "static", name)

    @setup.route("/apple-touch-icon.png")
    def apple_icon():
        icon = package_root() / "static" / "apple-touch-icon.png"
        return send_file(icon, mimetype="image/png")

    return setup
