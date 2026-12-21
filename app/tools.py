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
}

APPROVAL_REQUIRED = {"write_file", "run_command"}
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

    def _tool_list_files(self, path: str = ".") -> str:
        root = self._resolve(path)
        if not root.exists():
            return f"Path does not exist: {path}"
        results: list[str] = []
        for item in sorted(root.rglob("*")):
            if any(part in IGNORED_DIRS for part in item.parts):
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
