"""A lock per workspace, so two runs never write the same files at once.

The lock is an operating-system file lock on a file in the temp folder,
named after a hash of the workspace's real path. It works across server
processes on the same computer, two runs in one process exclude each other
too, and the system frees it when the process holding it dies, so a crash
never leaves a stale lock. Nothing is written into the workspace.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import tempfile
from pathlib import Path
from typing import Any

if os.name == "nt":  # pragma: no cover - exercised on Windows CI
    import msvcrt

    def _try_lock(handle) -> bool:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(handle) -> None:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _try_lock(handle) -> bool:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(handle) -> None:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


def lock_dir() -> Path:
    return Path(tempfile.gettempdir()) / "agent-team-locks"


def workspace_key(workspace: Path) -> str:
    real = os.path.normcase(str(Path(workspace).resolve()))
    return hashlib.sha256(real.encode("utf-8")).hexdigest()[:24]


class WorkspaceLock:
    """Exclusive lock on one workspace. ``acquire`` never blocks."""

    def __init__(self, workspace: Path, directory: Path | None = None):
        self.workspace = Path(workspace)
        directory = directory or lock_dir()
        directory.mkdir(parents=True, exist_ok=True)
        key = workspace_key(self.workspace)
        self.path = directory / f"{key}.lock"
        self.info_path = directory / f"{key}.json"
        self._handle = None

    @property
    def held(self) -> bool:
        return self._handle is not None

    def acquire(self, owner: dict[str, Any]) -> bool:
        """Take the lock for ``owner`` (e.g. the run id); False if taken."""
        if self._handle is not None:
            return True
        handle = open(self.path, "a+b")
        if not _try_lock(handle):
            handle.close()
            return False
        self._handle = handle
        info = {**owner, "pid": os.getpid(), "host": socket.gethostname(), "workspace": str(self.workspace)}
        try:
            self.info_path.write_text(json.dumps(info), encoding="utf-8")
        except OSError:
            pass
        return True

    def holder(self) -> dict[str, Any] | None:
        """Who holds the lock, as its holder wrote it (may be stale)."""
        try:
            return json.loads(self.info_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            self.info_path.unlink()
        except OSError:
            pass
        _unlock(handle)
        handle.close()
