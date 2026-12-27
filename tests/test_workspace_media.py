import tempfile
import unittest
from pathlib import Path

from app import app
from security import flask_test_client, register_workspace


PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class WorkspaceMediaRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = flask_test_client(app)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        register_workspace(str(self.root))
        self.image = self.root / "still.png"
        self.video = self.root / "clip.mp4"
        self.audio = self.root / "track.mp3"
        self.pdf = self.root / "doc.pdf"
        self.image.write_bytes(PNG_1X1)
        self.video.write_bytes(b"0123456789abcdef")
        self.audio.write_bytes(b"ID3fake-audio")
        self.pdf.write_bytes(b"%PDF-1.4 fake")

    def tearDown(self):
        self.tmp.cleanup()

    def test_serves_image_video_audio_and_pdf(self):
        cases = [
            (self.image, "image/png"),
            (self.video, "video/mp4"),
            (self.audio, "audio/mpeg"),
            (self.pdf, "application/pdf"),
        ]
        for path, mime in cases:
            response = self.client.get("/workspace-media", query_string={"path": str(path)})
            self.assertEqual(response.status_code, 200, path.name)
            self.assertEqual(response.mimetype, mime)
            self.assertGreater(len(response.data), 0)

    def test_resolves_relative_path_with_workspace(self):
        response = self.client.get(
            "/workspace-media",
            query_string={"path": "clip.mp4", "workspace": str(self.root)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"0123456789abcdef")

    def test_supports_range_requests_for_video(self):
        response = self.client.get(
            "/workspace-media",
            query_string={"path": str(self.video)},
            headers={"Range": "bytes=0-3"},
        )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.data, b"0123")

    def test_workspace_image_rejects_video(self):
        response = self.client.get("/workspace-image", query_string={"path": str(self.video)})
        self.assertEqual(response.status_code, 400)

    def test_read_file_returns_media_payload(self):
        response = self.client.get("/read-file", query_string={"path": str(self.video)})
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["media_kind"], "video")
        self.assertIn("/workspace-media?path=", payload["media_url"])

    def test_browse_marks_media_kind(self):
        response = self.client.get("/browse", query_string={"path": str(self.root)})
        self.assertEqual(response.status_code, 200)
        items = {item["name"]: item for item in response.get_json()["items"]}
        self.assertEqual(items["clip.mp4"]["media_kind"], "video")
        self.assertEqual(items["still.png"]["media_kind"], "image")
        self.assertFalse(items["clip.mp4"]["is_binary"])

    def test_browse_skips_sqlite_sidecars_and_missing_files(self):
        sidecar = self.root / "conversations.db-shm"
        sidecar.write_bytes(b"wal-index")
        response = self.client.get("/browse", query_string={"path": str(self.root)})
        self.assertEqual(response.status_code, 200)
        names = [item["name"] for item in response.get_json()["items"]]
        self.assertNotIn("conversations.db-shm", names)
        sidecar.unlink()
        gone = self.client.get("/browse", query_string={"path": str(self.root)})
        self.assertEqual(gone.status_code, 200)


if __name__ == "__main__":
    unittest.main()
