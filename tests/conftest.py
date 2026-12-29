"""Pytest entry when the tests folder is the rootdir."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from paths import isolate_test_data

isolate_test_data()
