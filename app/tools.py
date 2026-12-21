from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable

ApprovalCallback = Callable[[str, str, dict[str, Any]], bool]

TOOL_SCHEMAS: dict[str, dict] = {
    "list_files": {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files under a workspace-relative directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "default": "."}},
            },
        },
    },
    "read_file": {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    "search_text": {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "Search text files in the workspace for a literal string.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "path": {"type": "string", "default": "."},
                },
                "required": ["query"],
            },
        },
    },
    "write_file": {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write a UTF-8 text file inside the workspace. Requires user approval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    "run_command": {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a command in the workspace. Requires user approval.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    "git_diff": {
        "type": "function",
        "function": {
            "name": "git_diff",
            "description": (
                "Show the diff for a git target in the workspace repository, e.g. 'main...dev', "
                "'HEAD~1..HEAD' or a single commit. Optionally limit it to one path. Read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["target"],
            },
        },
    },
    "git_log": {
        "type": "function",
        "function": {
            "name": "git_log",
            "description": (
                "Show recent commits (hash, date, author, subject, changed files), optionally only "
                "those touching a path. Read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
    },
    "git_show": {
        "type": "function",
        "function": {
            "name": "git_show",
            "description": (
                "Show one commit with its diff, or a file as it was at a ref when path is given. "
                "Read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["ref"],
            },
        },
    },
}

APPROVAL_REQUIRED = {"write_file", "run_command"}

# A ref or a range such as "main...dev" or "HEAD~1..HEAD". The first
# character may not be "-", so a target can never be read as a git option.
GIT_TARGET_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/~^@{}-]{0,199}")
GIT_OUTPUT_LIMIT = 20_000


def is_valid_git_target(target: str) -> bool:
    return bool(GIT_TARGET_RE.fullmatch(target))
IGNORED_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"}


class ToolError(RuntimeError):
    pass


class ToolExecutor:
    """Workspace-sandboxed tools with approval gates for side effects."""

    def __init__(self, workspace: Path, approval_callback: ApprovalCallback):
        self.workspace = workspace.resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.approval_callback = approval_callback

    def schemas_for(self, names: tuple[str, ...]) -> list[dict]:
        return [TOOL_SCHEMAS[name] for name in names if name in TOOL_SCHEMAS]

    def execute(self, agent_id: str, name: str, arguments: dict[str, Any]) -> str:
        if name not in TOOL_SCHEMAS:
            raise ToolError(f"Unknown tool: {name}")

        if name in APPROVAL_REQUIRED:
            approved = self.approval_callback(agent_id, name, arguments)
            if not approved:
                return f"User rejected {name}. Do not retry the same action without a new plan."

        method = getattr(self, f"_tool_{name}")
        return method(**arguments)

    def _resolve(self, relative_path: str) -> Path:
        candidate = (self.workspace / relative_path).resolve()
        if candidate != self.workspace and self.workspace not in candidate.parents:
            raise ToolError("Path escapes the configured workspace")
        return candidate

    def _inside_workspace(self, item: Path) -> bool:
        """True if item, after following symlinks, is inside the workspace.

        rglob() yields symlinks as they are, so a link inside the workspace
        can point at a file anywhere on disk.
        """
        try:
            real = item.resolve()
        except OSError:
            return False
        return real == self.workspace or self.workspace in real.parents

    def _tool_list_files(self, path: str = ".") -> str:
        root = self._resolve(path)
        if not root.exists():
            return f"Path does not exist: {path}"
        results: list[str] = []
        for item in sorted(root.rglob("*")):
            if any(part in IGNORED_DIRS for part in item.parts):
                continue
            if not self._inside_workspace(item):
                continue
            if item.is_file():
                results.append(str(item.relative_to(self.workspace)))
            if len(results) >= 200:
                results.append("... truncated at 200 files")
                break
        return "\n".join(results) if results else "(no files)"

    def _tool_read_file(self, path: str) -> str:
        target = self._resolve(path)
        if not target.is_file():
            raise ToolError(f"File does not exist: {path}")
        data = target.read_bytes()[:200_000]
        return data.decode("utf-8", errors="replace")

    def _tool_search_text(self, query: str, path: str = ".") -> str:
        root = self._resolve(path)
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        hits: list[str] = []
        files = [root] if root.is_file() else sorted(root.rglob("*"))
        for item in files:
            if not item.is_file() or any(part in IGNORED_DIRS for part in item.parts):
                continue
            if not self._inside_workspace(item):
                continue
            try:
                text = item.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for line_no, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    rel = item.relative_to(self.workspace)
                    hits.append(f"{rel}:{line_no}: {line.strip()[:300]}")
                    if len(hits) >= 100:
                        return "\n".join(hits + ["... truncated at 100 hits"])
        return "\n".join(hits) if hits else "(no matches)"

    def _tool_write_file(self, path: str, content: str) -> str:
        target = self._resolve(path)
        # Files under .git (hooks, config) can make git run programs later,
        # outside any approval.
        # Compared in lower case because Windows paths ignore case.
        if ".git" in (part.lower() for part in target.relative_to(self.workspace).parts):
            raise ToolError("Writing inside .git is not allowed")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} characters to {path}"

    def _tool_run_command(self, command: str) -> str:
        # Approval has already happened in execute(). shell=False avoids a
        # second shell interpretation layer; the command is still powerful,
        # so the approval UI must show it exactly.
        args = shlex.split(command, posix=(os.name != "nt"))
        if not args:
            raise ToolError("Empty command")
        completed = subprocess.run(
            args,
            cwd=self.workspace,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        output = (completed.stdout + "\n" + completed.stderr).strip()
        return f"exit_code={completed.returncode}\n{output[:20000]}"

    # --- Read-only git tools -------------------------------------------------

    def _git(self, *args: str) -> str:
        # Fixed argument list, shell=False. Repository config must not be able
        # to start programs: fsmonitor is disabled here, and diff/show callers
        # pass --no-ext-diff and --no-textconv.
        try:
            completed = subprocess.run(
                ["git", "-c", "core.fsmonitor=false", *args],
                cwd=self.workspace,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=60,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ToolError("git is not installed") from exc
        if completed.returncode != 0:
            raise ToolError(f"git {args[0]} failed: {completed.stderr.strip()[:2000]}")
        output = completed.stdout
        if len(output) > GIT_OUTPUT_LIMIT:
            output = output[:GIT_OUTPUT_LIMIT] + "\n... truncated"
        return output or "(no output)"

    def require_git_root(self) -> None:
        """Refuse git tools unless the workspace itself is the repository root.

        Otherwise git would find a parent repository and show files outside
        the workspace boundary.
        """
        try:
            top = self._git("rev-parse", "--show-toplevel").strip()
        except ToolError as exc:
            raise ToolError("Workspace is not a git repository") from exc
        if Path(top).resolve() != self.workspace:
            raise ToolError("Workspace is not the root of a git repository")

    def _git_ref(self, ref: str) -> str:
        if not is_valid_git_target(ref):
            raise ToolError(f"Invalid git ref or range: {ref!r}")
        return ref

    def _git_path(self, path: str | None) -> list[str]:
        if not path:
            return []
        resolved = self._resolve(path)
        return ["--", resolved.relative_to(self.workspace).as_posix() or "."]

    def _tool_git_diff(self, target: str, path: str | None = None) -> str:
        self.require_git_root()
        return self._git(
            "diff", "--no-ext-diff", "--no-textconv", "--stat", "--patch",
            self._git_ref(target), *self._git_path(path),
        )

    def _tool_git_log(self, path: str | None = None, limit: int = 20) -> str:
        self.require_git_root()
        limit = max(1, min(int(limit), 100))
        return self._git(
            "log", f"--max-count={limit}", "--date=short",
            "--format=%h %ad %an%n    %s", "--name-status",
            *self._git_path(path),
        )

    def _tool_git_show(self, ref: str, path: str | None = None) -> str:
        self.require_git_root()
        ref = self._git_ref(ref)
        if path:
            relative = self._git_path(path)[1]
            return self._git("show", "--no-textconv", f"{ref}:{relative}")
        return self._git("show", "--no-ext-diff", "--no-textconv", "--stat", "--patch", ref)
