from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from .diffs import write_diff
from .sandbox import CommandPolicy, CommandRefused, RunSandbox, SandboxUnavailable

ApprovalCallback = Callable[[str, str, dict[str, Any]], bool]
QuestionCallback = Callable[[str, dict[str, Any]], "str | None"]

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
    "ask_user": {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": (
                "Ask the user one short question and wait for the answer. Use it only when "
                "something unclear would change your result and the task, the prior analysis "
                "and the workspace cannot settle it. Otherwise state an assumption. The user "
                "may skip the question; then record an assumption and continue."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "One question, plain words."},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Up to 6 short answers the user can pick; optional.",
                    },
                },
                "required": ["question"],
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
# ask_user waits for the user like an approval, but changes nothing.
QUESTION_MAX_CHARS = 1000
QUESTION_MAX_OPTIONS = 6
ANSWER_MAX_CHARS = 10_000

# A ref or a range such as "main...dev" or "HEAD~1..HEAD". The first
# character may not be "-", so a target can never be read as a git option.
GIT_TARGET_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/~^@{}-]{0,199}")
GIT_OUTPUT_LIMIT = 20_000


def is_valid_git_target(target: str) -> bool:
    return bool(GIT_TARGET_RE.fullmatch(target))


IGNORED_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"}

# Files and folders that usually hold secrets. File tools refuse to read them
# and leave them out of listings, searches and git output, so their contents
# never reach the model, the database or the dashboard. Compared in lower
# case because Windows paths ignore case.
SECRET_DIRS = {".ssh", ".aws", ".azure", ".gnupg", ".kube"}
SECRET_FILE_NAMES = {
    ".env", ".netrc", "_netrc", ".pgpass", ".pypirc", ".npmrc", ".git-credentials",
    ".htpasswd", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
}
SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx"}
# Templates that are meant to be shared and hold no real values.
ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template", ".env.dist"}


def is_secret_path(parts: tuple[str, ...] | list[str]) -> bool:
    """True if a workspace-relative path looks like a secret file or folder."""
    lowered = [part.lower() for part in parts]
    if not lowered:
        return False
    if any(part in SECRET_DIRS for part in lowered[:-1]):
        return True
    name = lowered[-1]
    if name in SECRET_DIRS or name in SECRET_FILE_NAMES:
        return True
    if name.startswith(".env.") and name not in ENV_TEMPLATES:
        return True
    return any(name.endswith(suffix) for suffix in SECRET_SUFFIXES)


def find_secret_paths(workspace: Path, limit: int = 500) -> list[tuple[str, bool]]:
    """Secret files and folders in the workspace, as (POSIX path, is_folder).

    Used to hide them inside the Docker sandbox. Ignored folders such as
    node_modules are not searched; secret folders are not entered.
    """
    root = workspace.resolve()
    found: list[tuple[str, bool]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        keep = []
        for name in dirnames:
            relative = (current / name).relative_to(root)
            if is_secret_path(relative.parts):
                found.append((relative.as_posix(), True))
            elif name not in IGNORED_DIRS:
                keep.append(name)
        dirnames[:] = keep
        for name in filenames:
            relative = (current / name).relative_to(root)
            if is_secret_path(relative.parts) and not (current / name).is_symlink():
                found.append((relative.as_posix(), False))
        if len(found) >= limit:
            break
    return sorted(found[:limit])


# git pathspecs that keep the same files out of git_diff and git_show.
GIT_SECRET_EXCLUDES = [
    *(f":(exclude,glob,icase)**/{name}" for name in sorted(SECRET_FILE_NAMES)),
    ":(exclude,glob,icase)**/.env.*",
    *(f":(exclude,glob,icase)**/*{suffix}" for suffix in sorted(SECRET_SUFFIXES)),
    *(f":(exclude,glob,icase)**/{name}/**" for name in sorted(SECRET_DIRS)),
]

# Environment variables that are not passed to run_command, so an approved
# command cannot read the AI key or other credentials of the server process.
_SECRET_ENV_WORDS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "APIKEY", "API_KEY")


def is_secret_env_name(name: str) -> bool:
    upper = name.upper()
    if upper.startswith(("COMPANY_AI_", "AI_")):
        return True
    if upper == "KEY" or upper.endswith("_KEY"):
        return True
    return any(word in upper for word in _SECRET_ENV_WORDS)


def command_env() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if not is_secret_env_name(name)}


def _split_windows(command: str) -> list[str]:
    """Split a command line the way Windows programs parse it (CommandLineToArgvW).

    Backslashes are literal unless they come before a double quote; quotes
    group words and are removed; "" inside quotes is a literal quote.
    """
    args: list[str] = []
    current: list[str] = []
    in_quotes = False
    has_arg = False
    i, n = 0, len(command)
    while i < n:
        char = command[i]
        if char == "\\":
            start = i
            while i < n and command[i] == "\\":
                i += 1
            count = i - start
            if i < n and command[i] == '"':
                current.append("\\" * (count // 2))
                if count % 2:
                    current.append('"')
                    i += 1
                has_arg = True
            else:
                current.append("\\" * count)
                has_arg = True
            continue
        if char == '"':
            if in_quotes and i + 1 < n and command[i + 1] == '"':
                current.append('"')
                i += 2
                continue
            in_quotes = not in_quotes
            has_arg = True
            i += 1
            continue
        if char in " \t" and not in_quotes:
            if has_arg:
                args.append("".join(current))
                current, has_arg = [], False
            i += 1
            continue
        current.append(char)
        has_arg = True
        i += 1
    if has_arg:
        args.append("".join(current))
    return args


def split_command(command: str, windows: bool | None = None) -> list[str]:
    """Split a run_command string into arguments for subprocess (shell=False)."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return _split_windows(command)
    return shlex.split(command)


class ToolError(RuntimeError):
    pass


class ToolExecutor:
    """Workspace-sandboxed tools with approval gates for side effects."""

    def __init__(
        self,
        workspace: Path,
        approval_callback: ApprovalCallback,
        policy: CommandPolicy | None = None,
        sandbox: RunSandbox | None = None,
        command_timeout_seconds: int = 120,
        mcp=None,
        mcp_tools: dict | None = None,
        sandbox_require: bool = False,
        read_only: bool = False,
        question_callback: QuestionCallback | None = None,
    ):
        self.workspace = workspace.resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.approval_callback = approval_callback
        self.policy = policy or CommandPolicy()
        # None: commands run on this computer (the host).
        self.sandbox = sandbox
        self.command_timeout_seconds = command_timeout_seconds
        # MCP tools granted to this step (app/mcp.py): name -> McpTool.
        self.mcp = mcp
        self.mcp_tools = dict(mcp_tools or {})
        # AGENT_SANDBOX=docker with AGENT_SANDBOX_REQUIRE=1: nothing with side
        # effects may run outside the sandbox.
        self.sandbox_require = sandbox_require
        # A read-only workflow (code-review, analysis, brainstorming): refuse
        # every tool that needs approval, even one granted by mistake, before
        # the user is asked. The step's tool grant already leaves them out.
        self.read_only = read_only
        # ask_user: (agent_id, {"question", "options"}) -> the answer, or None
        # when the user skipped it or it timed out. None: no one to ask.
        self.question_callback = question_callback

    def schemas_for(self, names: tuple[str, ...]) -> list[dict]:
        return [
            TOOL_SCHEMAS[name] if name in TOOL_SCHEMAS else self.mcp_tools[name].schema()
            for name in names
            if name in TOOL_SCHEMAS or name in self.mcp_tools
        ]

    def needs_approval(self, name: str) -> bool:
        tool = self.mcp_tools.get(name)
        return tool.needs_approval if tool is not None else name in APPROVAL_REQUIRED

    def _execute_mcp(self, agent_id: str, name: str, arguments: dict[str, Any]) -> str:
        tool = self.mcp_tools[name]
        if not isinstance(arguments, dict):
            raise ToolError(f"{name} needs an object of arguments")
        if tool.needs_approval:
            config = self.mcp.server_config(tool.server)
            if self.sandbox_require and not config.allow_unsandboxed:
                raise ToolError(
                    f"{name} would run outside the Docker sandbox (MCP server {tool.server}), and "
                    "AGENT_SANDBOX_REQUIRE=1 refuses that. Set \"allow_unsandboxed\": true for this "
                    "server in AGENT_MCP_CONFIG to allow it."
                )
            payload = {
                "mcp_server": tool.server,
                "mcp_tool": tool.tool,
                "transport": config.transport,
                "arguments": arguments,
            }
            if not self.approval_callback(agent_id, name, payload):
                return f"User rejected {name}. Do not retry the same action without a new plan."
        try:
            return self.mcp.call(tool, arguments)
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    def execute(self, agent_id: str, name: str, arguments: dict[str, Any]) -> str:
        if self.read_only and (name in self.mcp_tools or name in TOOL_SCHEMAS) and self.needs_approval(name):
            raise ToolError(
                f"{name} is not allowed in a read-only workflow: nothing may be changed. "
                "Describe the change in your answer instead."
            )
        if name in self.mcp_tools:
            return self._execute_mcp(agent_id, name, arguments)
        if name not in TOOL_SCHEMAS:
            raise ToolError(f"Unknown tool: {name}")

        payload = arguments
        if name == "write_file":
            # Check the path before asking, so the user is never asked to
            # approve a write that would be refused anyway, and show what
            # changes compared with the file as it is now.
            path = arguments.get("path", "")
            content = arguments.get("content", "")
            if not isinstance(path, str) or not isinstance(content, str):
                raise ToolError("write_file needs a text path and text content")
            target = self._check_write_path(path)
            payload = {
                **arguments,
                "diff": write_diff(
                    target,
                    str(target.relative_to(self.workspace)),
                    content,
                    secret=self._is_secret(target),
                ),
            }
        elif name == "run_command":
            # Refuse a command the policy does not allow before asking the
            # user, and tell them where an approved command will run.
            self._command_args(arguments.get("command", ""))
            payload = {**arguments, "sandbox": self._sandbox_kind()}

        if name in APPROVAL_REQUIRED:
            approved = self.approval_callback(agent_id, name, payload)
            if not approved:
                return f"User rejected {name}. Do not retry the same action without a new plan."

        if name == "ask_user":
            return self._ask_user(agent_id, **arguments)
        method = getattr(self, f"_tool_{name}")
        return method(**arguments)

    def _ask_user(self, agent_id: str, question: str = "", options: list | None = None) -> str:
        if self.question_callback is None:
            raise ToolError("ask_user is not available here; state an assumption instead")
        if not isinstance(question, str) or not question.strip():
            raise ToolError("ask_user needs a question")
        if len(question) > QUESTION_MAX_CHARS:
            raise ToolError(f"ask_user: keep the question under {QUESTION_MAX_CHARS} characters")
        if options is None:
            options = []
        if not isinstance(options, list) or not all(isinstance(o, str) for o in options):
            raise ToolError("ask_user: options must be a list of strings")
        options = [o.strip()[:200] for o in options if o.strip()][:QUESTION_MAX_OPTIONS]
        answer = self.question_callback(agent_id, {"question": question.strip(), "options": options})
        if answer is None:
            return (
                "The user did not answer this question. Record a reasonable assumption, "
                "say in your output that it is an assumption, and continue."
            )
        return f"The user answered: {answer}"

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

    def _is_secret(self, item: Path) -> bool:
        """True if item, or the file it links to, looks like a secret."""
        try:
            relative = item.relative_to(self.workspace)
        except ValueError:
            return True
        if is_secret_path(relative.parts):
            return True
        try:
            real = item.resolve().relative_to(self.workspace)
        except (OSError, ValueError):
            return True
        return is_secret_path(real.parts)

    def _refuse_secret(self, item: Path, path: str) -> None:
        if self._is_secret(item):
            raise ToolError(f"Access to secret files is blocked: {path}")

    def _walk_files(self, root: Path) -> list[Path]:
        """Files under root, sorted, without ignored folders or secrets.

        Ignored folders are matched against the path inside the workspace
        only, so a workspace that itself sits under a folder named build,
        dist or venv still works, and they are pruned instead of walked.
        """
        if root.is_file():
            return [root]
        found: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root):
            current = Path(dirpath)
            dirnames[:] = [
                name for name in dirnames
                if name not in IGNORED_DIRS
                and not is_secret_path((current / name).relative_to(self.workspace).parts)
            ]
            for name in filenames:
                item = current / name
                if self._is_secret(item) or not self._inside_workspace(item):
                    continue
                found.append(item)
        return sorted(found)

    def _tool_list_files(self, path: str = ".") -> str:
        root = self._resolve(path)
        if not root.exists():
            return f"Path does not exist: {path}"
        results: list[str] = []
        for item in self._walk_files(root):
            if any(part in IGNORED_DIRS for part in item.relative_to(self.workspace).parts):
                continue
            results.append(str(item.relative_to(self.workspace)))
            if len(results) >= 200:
                results.append("... truncated at 200 files")
                break
        return "\n".join(results) if results else "(no files)"

    def _tool_read_file(self, path: str) -> str:
        target = self._resolve(path)
        self._refuse_secret(target, path)
        if not target.is_file():
            raise ToolError(f"File does not exist: {path}")
        data = target.read_bytes()[:200_000]
        return data.decode("utf-8", errors="replace")

    def _tool_search_text(self, query: str, path: str = ".") -> str:
        root = self._resolve(path)
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        if root.is_file():
            self._refuse_secret(root, path)
        hits: list[str] = []
        for item in self._walk_files(root) if root.exists() else []:
            if any(part in IGNORED_DIRS for part in item.relative_to(self.workspace).parts):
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

    def _check_write_path(self, path: str) -> Path:
        """The file write_file would write, or ToolError if it may not."""
        target = self._resolve(path)
        relative = target.relative_to(self.workspace)
        # Files under .git (hooks, config) can make git run programs later,
        # outside any approval.
        # Compared in lower case because Windows paths ignore case.
        if ".git" in (part.lower() for part in relative.parts):
            raise ToolError("Writing inside .git is not allowed")
        if target == self.workspace or target.is_dir():
            raise ToolError(f"Path is a folder, not a file: {path}")
        for parent in relative.parents:
            folder = self.workspace / parent
            if parent.parts and folder.exists() and not folder.is_dir():
                raise ToolError(f"Cannot create {path}: {parent} is a file")
        return target

    def _tool_write_file(self, path: str, content: str) -> str:
        target = self._check_write_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} characters to {path}"

    def _sandbox_kind(self) -> str:
        """Where the next command runs: "docker" or "host"; starts the sandbox."""
        if self.sandbox is None:
            return "host"
        try:
            return self.sandbox.prepare()
        except SandboxUnavailable as exc:
            raise ToolError(str(exc)) from exc

    def _command_args(self, command: str) -> list[str]:
        """Split the command and check it against the command policy."""
        try:
            args = split_command(command)
        except ValueError as exc:
            raise ToolError(f"Cannot parse command: {exc}") from exc
        if not args:
            raise ToolError("Empty command")
        in_docker = self._sandbox_kind() == "docker"
        try:
            self.policy.check(args, self.workspace, check_paths=not in_docker)
        except CommandRefused as exc:
            raise ToolError(f"Command refused: {exc}") from exc
        return args

    def _tool_run_command(self, command: str) -> str:
        # Approval has already happened in execute(). shell=False avoids a
        # second shell interpretation layer; the command is still powerful,
        # so the approval UI must show it exactly.
        args = self._command_args(command)
        timeout = self.command_timeout_seconds
        try:
            if self._sandbox_kind() == "docker":
                completed = self.sandbox.exec(args, timeout)
            else:
                env = command_env()
                args[0] = self._find_program(args[0], env)
                completed = subprocess.run(
                    args,
                    cwd=self.workspace,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=timeout,
                    check=False,
                    stdin=subprocess.DEVNULL,
                )
        except subprocess.TimeoutExpired as exc:
            raise ToolError(f"Command timed out after {timeout} seconds") from exc
        output = ((completed.stdout or "") + "\n" + (completed.stderr or "")).strip()
        return f"exit_code={completed.returncode}\n{output[:20000]}"

    def _find_program(self, program: str, env: dict[str, str]) -> str:
        """Full path of the program, so Windows finds npm.cmd or gradlew.bat.

        A program given with a folder is looked up relative to the workspace,
        because Windows would otherwise resolve it against the server's own
        current directory.
        """
        if os.path.dirname(program):
            candidate = Path(program)
            if not candidate.is_absolute():
                candidate = self.workspace / candidate
            return shutil.which(candidate.name, path=str(candidate.parent)) or str(candidate)
        return shutil.which(program, path=env.get("PATH")) or program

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
        relative = resolved.relative_to(self.workspace)
        if is_secret_path(relative.parts):
            raise ToolError(f"Access to secret files is blocked: {path}")
        return ["--", relative.as_posix() or "."]

    def _git_pathspec(self, path: str | None) -> list[str]:
        """The path, if any, followed by pathspecs that leave out secret files."""
        spec = self._git_path(path) or ["--"]
        return [*spec, *GIT_SECRET_EXCLUDES]

    def _tool_git_diff(self, target: str, path: str | None = None) -> str:
        self.require_git_root()
        return self._git(
            "diff", "--no-ext-diff", "--no-textconv", "--stat", "--patch",
            self._git_ref(target), *self._git_pathspec(path),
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
        return self._git(
            "show", "--no-ext-diff", "--no-textconv", "--stat", "--patch", ref,
            *self._git_pathspec(None),
        )
