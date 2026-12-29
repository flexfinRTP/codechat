"""Phone chat server: pairing, phone-only history, chat-only turns, local media."""

from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from database import ConversationDatabase
from paths import data_root
from phone.app import create_app
from phone.auth import COOKIE_NAME, ensure_pin
from phone.certs import ensure_certs, server_cert_path
from phone.lan import host_allowed
from phone.store import create_phone_conversation, list_phone_conversations
from phone.voice import speakable_text


def _parse_sse(payload: str):
    events = []
    for block in payload.split("\n\n"):
        line = next((item for item in block.split("\n") if item.startswith("data: ")), "")
        if line:
            events.append(json.loads(line[6:]))
    return events


class FakeDelta:
    def __init__(self, content="", reasoning=""):
        self.content = content
        self.reasoning_content = reasoning
        self.reasoning = reasoning


class FakeChoice:
    def __init__(self, content="", reasoning=""):
        self.delta = FakeDelta(content, reasoning)


class FakeChunk:
    def __init__(self, content="", reasoning=""):
        self.choices = [FakeChoice(content, reasoning)]


class PhoneServerTests(unittest.TestCase):
    def setUp(self):
        self.db = ConversationDatabase(str(data_root() / "conversations.db"))
        self.pin = ensure_pin()
        self.spoken = []

        def speak(text):
            self.spoken.append(text)
            return b"RIFFWAV"

        def transcribe(_path):
            return "hello from the phone"

        self.app = create_app(self.db, transcribe=transcribe, speak=speak)
        self.client = self.app.test_client()
        self.headers = {"Host": "192.168.0.10"}

    def pair(self):
        response = self.client.post(
            "/api/pair",
            json={"pin": self.pin},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        cookie = response.headers.get("Set-Cookie") or ""
        self.assertIn(COOKIE_NAME, cookie)
        return response

    def test_host_allowlist_is_lan_only(self):
        self.assertTrue(host_allowed("192.168.0.10:5443"))
        self.assertTrue(host_allowed("127.0.0.1"))
        self.assertFalse(host_allowed("evil.example"))
        blocked = self.client.get("/health", headers={"Host": "evil.example"})
        self.assertEqual(blocked.status_code, 403)

    def test_pair_required_for_chat_api(self):
        response = self.client.get("/api/conversations", headers=self.headers)
        self.assertEqual(response.status_code, 401)

    def test_wrong_pin_is_rejected(self):
        response = self.client.post("/api/pair", json={"pin": "000000"}, headers=self.headers)
        self.assertEqual(response.status_code, 403)

    def test_phone_lists_only_phone_chats(self):
        desktop_id = self.db.create_conversation("Desktop project chat", metadata={"mode": "private"})
        phone_id = create_phone_conversation(self.db, "Phone chat")
        self.pair()
        response = self.client.get("/api/conversations", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        ids = [item["id"] for item in response.get_json()["conversations"]]
        self.assertIn(phone_id, ids)
        self.assertNotIn(desktop_id, ids)
        hidden = self.client.get(f"/api/conversations/{desktop_id}", headers=self.headers)
        self.assertEqual(hidden.status_code, 404)

    def test_desktop_database_still_sees_phone_chats(self):
        phone_id = create_phone_conversation(self.db, "Visible on PC")
        names = [item["name"] for item in self.db.get_conversation_history()]
        self.assertIn("Visible on PC", names)
        listed = list_phone_conversations(self.db)
        self.assertTrue(any(item["id"] == phone_id for item in listed))

    def test_phone_app_has_no_coding_routes(self):
        rules = {str(rule) for rule in self.app.url_map.iter_rules()}
        for banned in ("/process", "/write-file", "/browse", "/set-workspace", "/apply-change", "/runtime/model"):
            self.assertNotIn(banned, rules)

    def test_chat_streams_without_tools(self):
        self.pair()
        created = self.client.post("/api/conversations", json={"name": "New chat"}, headers=self.headers)
        conversation_id = created.get_json()["id"]

        def fake_create(*_args, **kwargs):
            self.assertNotIn("tools", kwargs)
            self.assertEqual(kwargs["messages"][0]["role"], "system")
            return [FakeChunk("Hello "), FakeChunk("from the PC.")]

        fake_client = type("Client", (), {})()
        fake_client.chat = type("Chat", (), {})()
        fake_client.chat.completions = type("Completions", (), {"create": staticmethod(fake_create)})()

        with patch("phone.chat.verify_local_server", return_value=(True, "")), patch(
            "phone.chat.detect_vision", return_value=False
        ), patch("phone.chat.detect_video", return_value=False), patch(
            "phone.chat._client", return_value=fake_client
        ):
            response = self.client.post(
                "/api/chat",
                data={"conversation_id": str(conversation_id), "prompt": "Hi"},
                headers=self.headers,
            )
            body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        events = _parse_sse(body)
        done = [item for item in events if item.get("type") == "done"]
        self.assertTrue(done)
        self.assertIn("Hello from the PC.", done[-1]["text"])
        messages = self.db.get_conversation_messages(conversation_id)
        self.assertEqual(messages[0]["role"], "user")
        self.assertEqual(messages[1]["content"], "Hello from the PC.")

    def test_voice_clip_is_transcribed_locally(self):
        self.pair()
        fake_client = type("Client", (), {})()
        fake_client.chat = type("Chat", (), {})()
        fake_client.chat.completions = type("Completions", (), {"create": staticmethod(lambda *_a, **_k: [FakeChunk("Heard you.")])})()
        with patch("phone.chat.verify_local_server", return_value=(True, "")), patch(
            "phone.chat.detect_vision", return_value=False
        ), patch("phone.chat.detect_video", return_value=False), patch(
            "phone.chat._client", return_value=fake_client
        ):
            response = self.client.post(
                "/api/chat",
                data={"voice": (io.BytesIO(b"fake-audio-bytes-123456"), "voice.m4a")},
                headers=self.headers,
                content_type="multipart/form-data",
            )
            body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200, body)
        events = _parse_sse(body)
        transcripts = [item["text"] for item in events if item.get("type") == "transcript"]
        self.assertEqual(transcripts, ["hello from the phone"])

    def test_speak_uses_local_tts_hook(self):
        self.pair()
        response = self.client.post("/api/speak", json={"text": "Hello there"}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"RIFFWAV")
        self.assertEqual(self.spoken, ["Hello there"])

    def test_speakable_text_strips_markdown(self):
        self.assertEqual(speakable_text("**Hello** `there`"), "Hello there")

    def test_local_https_certificate_covers_lan(self):
        info = ensure_certs()
        self.assertTrue(server_cert_path().is_file())
        self.assertTrue(info["lan_ip"])

    def test_status_includes_pc_name(self):
        from phone.chat import pc_name

        self.pair()
        response = self.client.get("/api/status", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        model = response.get_json()["model"]
        self.assertEqual(model["pc_name"], pc_name())
        self.assertTrue(model["pc_name"])

    def test_phone_ui_fits_small_iphone_and_shows_pc_name(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "phone"
        html = (root / "templates" / "index.html").read_text(encoding="utf-8")
        css = (root / "static" / "phone.css").read_text(encoding="utf-8")
        js = (root / "static" / "phone.js").read_text(encoding="utf-8")
        self.assertIn("close-drawer-btn", html)
        self.assertIn("connected to", js)
        self.assertIn("minmax(0, 1fr)", css)
        self.assertIn("min-width: 0", css)
        self.assertIn("--app-height", css)
        self.assertIn("visualViewport", js)


class DesktopStillLoopbackTests(unittest.TestCase):
    def test_desktop_codechat_still_rejects_lan_host(self):
        from app import app

        client = app.test_client()
        response = client.get("/", headers={"Host": "192.168.0.10"})
        self.assertEqual(response.status_code, 403)

    def test_mobile_desktop_shortcut_uses_codechat_icon(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        installer = (root / "install-phone-shortcut.ps1").read_text(encoding="utf-8")
        self.assertIn("CodeChat Mobile.lnk", installer)
        self.assertIn("static\\codechat.ico", installer)
        self.assertIn("start-phone.bat", installer)
        self.assertTrue((root / "static" / "codechat.ico").is_file())
        self.assertTrue((root / "start-phone.bat").is_file())
