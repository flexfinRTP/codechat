"""Poll a workspace tree and expose a revision the UI can watch."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Dict, Optional

IGNORE_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".env",
    "env", ".idea", ".vscode", ".cursor", "dist", "build",
}


class WorkspaceWatcher:
    def __init__(self, interval_sec: float = 1.5):
        self.interval_sec = interval_sec
        self._lock = threading.Lock()
        self._workspace: Optional[str] = None
        self._revision = 0
        self._fingerprint = ""
        self._changed_paths = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def set_workspace(self, workspace: Optional[str]) -> None:
        with self._lock:
            resolved = str(Path(workspace).resolve()) if workspace else None
            if resolved != self._workspace:
                self._workspace = resolved
                self._fingerprint = ""
                self._changed_paths = []
                self._revision += 1
        self.start()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def snapshot(self) -> Dict:
        with self._lock:
            return {
                "workspace": self._workspace,
                "revision": self._revision,
                "changed_paths": list(self._changed_paths),
            }

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._scan()
            self._stop.wait(self.interval_sec)

    def _scan(self) -> None:
        with self._lock:
            workspace = self._workspace
        if not workspace or not os.path.isdir(workspace):
            return
        entries = []
        changed = []
        previous = {}
        if self._fingerprint:
            for item in self._fingerprint.split("\n"):
                if "\t" in item:
                    path, stamp = item.split("\t", 1)
                    previous[path] = stamp
        try:
            for root, dirs, files in os.walk(workspace):
                dirs[:] = [name for name in dirs if name not in IGNORE_DIRS and not name.startswith(".")]
                for name in files:
                    lowered = name.lower()
                    if lowered.endswith(("-shm", "-wal", "-journal")):
                        continue
                    path = Path(root) / name
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    stamp = f"{stat.st_mtime_ns}:{stat.st_size}"
                    rel = str(path)
                    entries.append(f"{rel}\t{stamp}")
                    if previous and previous.get(rel) != stamp:
                        changed.append(rel)
            current_paths = {entry.split("\t", 1)[0] for entry in entries}
            for old_path in previous:
                if old_path not in current_paths:
                    changed.append(old_path)
        except OSError:
            return
        fingerprint = "\n".join(sorted(entries))
        with self._lock:
            if self._fingerprint and fingerprint != self._fingerprint:
                self._revision += 1
                self._changed_paths = changed[:200]
            elif not self._fingerprint:
                self._changed_paths = []
            self._fingerprint = fingerprint
