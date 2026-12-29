"""Score that CodeChat UI assets and launch files stay local."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from paths import isolate_test_data

isolate_test_data()

html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
failures = []

for token in ("cdnjs.cloudflare.com", "fonts.googleapis.com", "cdn.jsdelivr.net"):
    if token in html:
        failures.append(f"index.html still references {token}")

for relative in (
    "static/vendor/fontawesome/css/all.min.css",
    "static/vendor/fonts/fonts.css",
    "static/vendor/prism/prism.min.js",
    "static/vendor/marked/marked.min.js",
    "static/vendor/dompurify/purify.min.js",
    "static/vendor/mermaid/mermaid.min.js",
    "launcher.py",
    "start-codechat.bat",
    "CodeChat.exe",
):
    path = ROOT / relative
    if not path.is_file() or path.stat().st_size == 0:
        failures.append(f"missing {relative}")

if failures:
    for item in failures:
        print(f"FAIL {item}")
    sys.exit(1)

print("PASS offline UI assets and Windows launcher files")
