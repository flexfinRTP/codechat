import os
import tempfile
import unittest
from pathlib import Path

from media import classify_media, mime_for_path, resolve_media_path
from paths import is_network_path


class MediaClassificationTests(unittest.TestCase):
    def test_classifies_common_output_types(self):
        self.assertEqual(classify_media("shot.PNG"), "image")
        self.assertEqual(classify_media("clip.mp4"), "video")
        self.assertEqual(classify_media("track.mp3"), "audio")
        self.assertEqual(classify_media("notes.pdf"), "pdf")
        self.assertIsNone(classify_media("app.py"))
        self.assertIsNone(classify_media("archive.zip"))

    def test_classifies_query_strings_and_urls(self):
        self.assertEqual(classify_media("https://cdn.example/demo.webm?download=1"), "video")
        self.assertEqual(classify_media("folder/pic.jpeg#preview"), "image")

    def test_mime_types(self):
        self.assertEqual(mime_for_path("a.mp4"), "video/mp4")
        self.assertEqual(mime_for_path("a.svg"), "image/svg+xml")
        self.assertEqual(mime_for_path("a.pdf"), "application/pdf")
        self.assertEqual(mime_for_path("a.mp3"), "audio/mpeg")


class MediaPathTests(unittest.TestCase):
    def test_resolves_relative_path_against_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            media_file = Path(tmp) / "assets" / "demo.mp4"
            media_file.parent.mkdir()
            media_file.write_bytes(b"fake-mp4")
            resolved = resolve_media_path("assets/demo.mp4", tmp)
            self.assertEqual(resolved, media_file.resolve())

    def test_resolves_file_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            media_file = Path(tmp) / "still.png"
            media_file.write_bytes(b"png")
            file_url = media_file.resolve().as_uri()
            resolved = resolve_media_path(file_url)
            self.assertEqual(resolved, media_file.resolve())
            self.assertFalse(is_network_path(file_url))
            self.assertFalse(is_network_path("file:///tmp/still.png"))
            self.assertTrue(is_network_path("file://example.invalid/share/pic.png"))

    def test_rejects_empty_path(self):
        with self.assertRaises(ValueError):
            resolve_media_path("")


class PromptContractTests(unittest.TestCase):
    def test_system_prompt_describes_rich_output(self):
        from app import build_agent_system_prompt

        prompt = build_agent_system_prompt()
        self.assertIn("![caption](path/to/clip.mp4)", prompt)
        self.assertIn("```mermaid", prompt)
        self.assertIn("```html", prompt)
        self.assertIn("```markdown", prompt)


if __name__ == "__main__":
    unittest.main()
