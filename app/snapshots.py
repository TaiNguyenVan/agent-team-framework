"""Git snapshots of the workspace, taken between workflow steps.

A snapshot is a commit object written with a temporary index, so the
user's own branch, index and working files are never touched. Each run's
snapshots form a chain under ``refs/agent-team/runs/<run_id>``: refs there
are not branches, so ``git push`` and ``git branch`` leave them alone.

Snapshots include every file git would add (``.gitignore`` is respected)
except secret files (see ``tools.is_secret_path``), which are neither saved
nor restored. Restoring a snapshot changes only the files that differ from
it: files changed or deleted since are written back, files added since are
deleted. Ignored and secret files are left as they are.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from .tools import GIT_SECRET_EXCLUDES, ToolError, ToolExecutor

SNAPSHOT_REF_PREFIX = "refs/agent-team/runs/"

# The same globs as GIT_SECRET_EXCLUDES, as pathspecs that match secrets
# instead of leaving them out.
GIT_SECRET_INCLUDES = [spec.replace(":(exclude,", ":(", 1) for spec in GIT_SECRET_EXCLUDES]


class SnapshotError(RuntimeError):
    """A snapshot could not be taken or restored."""


class WorkspaceSnapshots:
    def __init__(self, workspace: Path):
        self.workspace = workspace.resolve()

    def unavailable_reason(self) -> str | None:
        """Why snapshots cannot be used here, or None if they can."""
        try:
            ToolExecutor(self.workspace, lambda *_: False).require_git_root()
        except ToolError as exc:
            return str(exc)
        except OSError as exc:
            return f"git could not run: {exc}"
        return None

    @staticmethod
    def ref_for(run_id: str) -> str:
        return SNAPSHOT_REF_PREFIX + run_id

    def _git(
        self,
        *args: str,
        index: Path | None = None,
        stdin: str | None = None,
        check: bool = True,
    ) -> str:
        env = dict(os.environ)
        env.update(
            GIT_TERMINAL_PROMPT="0",
            GIT_AUTHOR_NAME="agent-team",
            GIT_AUTHOR_EMAIL="agent-team@localhost",
            GIT_COMMITTER_NAME="agent-team",
            GIT_COMMITTER_EMAIL="agent-team@localhost",
        )
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        try:
            completed = subprocess.run(
                ["git", "-c", "core.fsmonitor=false", "-c", "core.quotepath=false", *args],
                cwd=self.workspace,
                env=env,
                input=stdin,
                text=True,
                encoding="utf-8",
                errors="surrogateescape",
                capture_output=True,
                timeout=300,
                check=False,
            )
        except FileNotFoundError as exc:
            raise SnapshotError("git is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise SnapshotError(f"git {args[0]} timed out") from exc
        if check and completed.returncode != 0:
            raise SnapshotError(f"git {args[0]} failed: {completed.stderr.strip()[:2000]}")
        return completed.stdout

    def delete_ref(self, run_id: str) -> bool:
        """Delete the run's snapshot ref; True if there was one.

        The commits stay until git's own garbage collection removes them.
        """
        ref = self.ref_for(run_id)
        if self._rev(ref) is None:
            return False
        self._git("update-ref", "-d", ref)
        return True

    def _rev(self, name: str) -> str | None:
        out = self._git("rev-parse", "-q", "--verify", name + "^{commit}", check=False).strip()
        return out or None

    def _workspace_tree(self, index: Path) -> str:
        """Write the workspace as git would commit it into a tree object."""
        if self._rev("HEAD"):
            # Start from HEAD so files that are tracked but now ignored stay.
            self._git("read-tree", "HEAD", index=index)
            self._git(
                "rm", "--cached", "-r", "-q", "--ignore-unmatch", "--", *GIT_SECRET_INCLUDES,
                index=index,
            )
        self._git("add", "-A", "--", ".", *GIT_SECRET_EXCLUDES, index=index)
        return self._git("write-tree", index=index).strip()

    def snapshot(self, run_id: str, message: str) -> str:
        """Commit the workspace onto the run's snapshot chain; return the commit id."""
        ref = self.ref_for(run_id)
        with tempfile.TemporaryDirectory(prefix="agent-snapshot-") as tmp:
            tree = self._workspace_tree(Path(tmp) / "index")
        parent = self._rev(ref)
        args = ["commit-tree", tree, "-m", message]
        if parent:
            args[2:2] = ["-p", parent]
        commit = self._git(*args).strip()
        self._git("update-ref", ref, commit, *([parent] if parent else []))
        return commit

    def restore(self, commit: str) -> dict[str, int]:
        """Make the workspace match the snapshot; return counts of files changed."""
        if not self._rev(commit):
            raise SnapshotError(f"snapshot {commit} no longer exists")
        target = self._git("rev-parse", commit + "^{tree}").strip()
        with tempfile.TemporaryDirectory(prefix="agent-restore-") as tmp:
            current = self._workspace_tree(Path(tmp) / "current")
            raw = self._git("diff-tree", "-r", "-z", "--no-renames", "--name-status", target, current)
            parts = [part for part in raw.split("\0") if part]
            to_delete: list[str] = []
            to_restore: list[str] = []
            for status, name in zip(parts[0::2], parts[1::2]):
                (to_delete if status == "A" else to_restore).append(name)
            for name in to_delete:
                self._delete(name)
            if to_restore:
                index = Path(tmp) / "target"
                self._git("read-tree", target, index=index)
                self._git(
                    "checkout-index", "-f", "-z", "--stdin",
                    index=index, stdin="\0".join(to_restore) + "\0",
                )
        return {"restored": len(to_restore), "deleted": len(to_delete)}

    def _delete(self, name: str) -> None:
        path = self.workspace / name
        parent = path.parent.resolve()
        # Never follow a link out of the workspace.
        if parent != self.workspace and self.workspace not in parent.parents:
            return
        if path.is_symlink() or path.is_file():
            path.unlink()
        directory = path.parent
        while directory != self.workspace and directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
            directory = directory.parent
