"""Limits on what run_command may run, and an optional Docker sandbox.

Two layers:

* ``CommandPolicy`` is always on. Before a command is shown for approval it
  checks the program against an allowlist and a denylist, and (when the
  command runs on the host) refuses arguments that point outside the
  workspace. It is a coarse filter: ``python -c ...`` can still do anything
  the user can, so approval stays the main safeguard on the host.
* ``DockerSandbox`` is optional (``AGENT_SANDBOX=docker``). Each run gets one
  container that sees only the workspace, mounted at ``/workspace``, runs as
  a normal user with memory, CPU and process limits, gets no environment
  variables from the server and has no network unless allowed. Commands run
  in it with ``docker exec``; the container is removed when the run ends or
  a command times out. Without Docker, commands run on the host with the
  policy above, unless ``AGENT_SANDBOX_REQUIRE`` is set.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

# Programs run_command may start by default: test, build, lint and package
# tools, plus a few harmless file commands. Matched by program name (see
# program_name), so "/usr/bin/python3.12" and "npm.cmd" count as python/npm.
DEFAULT_ALLOWED_PROGRAMS = (
    "python", "py", "pip", "pytest", "uv", "poetry", "tox", "ruff", "black", "isort",
    "flake8", "mypy", "pylint",
    "node", "npm", "npx", "yarn", "pnpm", "bun", "deno", "tsc", "eslint", "prettier",
    "jest", "vitest",
    "git", "go", "gofmt", "cargo", "rustc", "rustfmt",
    "dotnet", "java", "javac", "mvn", "mvnw", "gradle", "gradlew", "make", "cmake",
    "ls", "cat", "head", "tail", "wc", "grep", "diff", "sort", "uniq", "echo", "pwd",
    "mkdir", "touch", "cp", "mv", "rm",
)

# Always refused, even when the allowlist is "*": shells and wrappers that run
# another command, privilege changes, network clients, and steps that publish
# or change where git sends things. "prog sub" refuses one subcommand only.
DEFAULT_DENIED_COMMANDS = (
    "sudo", "su", "doas", "runas",
    "sh", "bash", "zsh", "fish", "dash", "ksh", "csh", "tcsh", "cmd", "powershell", "pwsh",
    "env", "xargs", "nohup", "setsid", "nice", "timeout", "watch",
    "ssh", "scp", "sftp", "rsync", "curl", "wget", "nc", "ncat", "netcat", "telnet", "ftp",
    "chmod", "chown", "dd", "mkfs", "shutdown", "reboot", "docker", "kubectl",
    "git push", "git remote", "git config", "git credential", "git submodule",
    "npm publish", "npm login", "npm adduser", "npm token", "yarn publish", "pnpm publish",
    "cargo publish", "cargo login", "dotnet nuget", "poetry publish", "uv publish",
)

# git options that change its directory, config or the programs it runs.
_GIT_REFUSED_OPTIONS = ("-c", "-C", "--config-env", "--exec-path", "--git-dir", "--work-tree")

_PROGRAM_SUFFIXES = (".exe", ".cmd", ".bat", ".com", ".ps1")
_VERSIONED = re.compile(r"(python|pip|pytest)\d+(\.\d+)*")
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


class CommandRefused(ValueError):
    """The command policy does not allow this command."""


def program_name(program: str) -> str:
    """Lower-case program name without folder, Windows suffix or version."""
    name = re.split(r"[\\/]", program)[-1].lower()
    for suffix in _PROGRAM_SUFFIXES:
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    match = _VERSIONED.fullmatch(name)
    return match.group(1) if match else name


def _parse_names(value: str | None, defaults: Iterable[str]) -> tuple[str, ...]:
    """A comma-separated list; unset keeps the defaults, "+a,b" adds to them."""
    defaults = tuple(defaults)
    if value is None:
        return defaults
    value = value.strip()
    extra = value.startswith("+")
    if extra:
        value = value[1:]
    names = tuple(" ".join(part.lower().split()) for part in value.split(",") if part.strip())
    return defaults + names if extra else names


@dataclass(frozen=True)
class CommandPolicy:
    # None means any program that is not denied ("*").
    allowed: frozenset[str] | None = frozenset(DEFAULT_ALLOWED_PROGRAMS)
    denied: tuple[str, ...] = DEFAULT_DENIED_COMMANDS

    @classmethod
    def from_env(cls) -> "CommandPolicy":
        return cls.parse(os.getenv("AGENT_COMMAND_ALLOW"), os.getenv("AGENT_COMMAND_DENY"))

    @classmethod
    def parse(cls, allow: str | None, deny: str | None) -> "CommandPolicy":
        """None keeps a default list, "+a,b" adds to it, "a,b" replaces it,
        "*" (allow only) allows any program that is not denied."""
        allowed_names = _parse_names(allow, DEFAULT_ALLOWED_PROGRAMS)
        allowed = None if "*" in allowed_names else frozenset(program_name(n) for n in allowed_names)
        return cls(allowed=allowed, denied=_parse_names(deny, DEFAULT_DENIED_COMMANDS))

    def describe(self) -> dict[str, Any]:
        return {
            "allowed": "*" if self.allowed is None else sorted(self.allowed),
            "denied": list(self.denied),
        }

    def check(self, args: list[str], workspace: Path, check_paths: bool = True) -> None:
        """Raise CommandRefused unless the command may run.

        ``check_paths`` refuses arguments that point outside the workspace;
        it is turned off inside the Docker sandbox, which cannot see them.
        """
        if not args:
            raise CommandRefused("Empty command")
        program = args[0]
        name = program_name(program)
        subcommand = next((a.lower() for a in args[1:] if not a.startswith("-")), None)
        for rule in self.denied:
            parts = rule.split()
            if not parts or program_name(parts[0]) != name:
                continue
            if len(parts) == 1 or (subcommand is not None and parts[1] == subcommand):
                raise CommandRefused(f"'{rule}' is not allowed by the command policy")
        if self.allowed is not None and name not in self.allowed:
            raise CommandRefused(
                f"'{name}' is not in the allowed programs (AGENT_COMMAND_ALLOW)"
            )
        if name == "git":
            for arg in args[1:]:
                if arg in _GIT_REFUSED_OPTIONS or arg.startswith(
                    tuple(f"{option}=" for option in _GIT_REFUSED_OPTIONS if option.startswith("--"))
                ):
                    raise CommandRefused(f"git option {arg.split('=')[0]} is not allowed")
        root = workspace.resolve()
        if _has_folder(program) and not _is_absolute(program):
            if not _inside(root, (root / program).resolve()):
                raise CommandRefused("The program must be inside the workspace")
        for arg in args[1:]:
            values = [arg] + ([arg.split("=", 1)[1]] if arg.startswith("-") and "=" in arg else [])
            if any(".git" in re.split(r"[\\/]", value.lower()) for value in values):
                # Hooks and config under .git make git run programs later,
                # outside any sandbox, so commands may not touch it directly.
                raise CommandRefused(f"Argument {arg!r} points inside .git")
        if check_paths:
            for arg in args[1:]:
                for value in _path_candidates(arg):
                    if not _inside(root, _resolve_argument(root, value)):
                        raise CommandRefused(
                            f"Argument {arg!r} points outside the workspace"
                        )


def _has_folder(program: str) -> bool:
    return "/" in program or "\\" in program


def _is_absolute(value: str) -> bool:
    return value.startswith(("/", "\\")) or bool(_WINDOWS_DRIVE.match(value))


def _inside(root: Path, path: Path) -> bool:
    return path == root or root in path.parents


def _path_candidates(arg: str) -> list[str]:
    """Parts of an argument that look like a path that may leave the workspace."""
    values = [arg]
    if arg.startswith("-") and "=" in arg:
        values.append(arg.split("=", 1)[1])
    result = []
    for value in values:
        if not value or "://" in value:
            continue
        if os.name == "nt" and re.fullmatch(r"/[^/\\]*", value):
            continue  # a Windows switch such as /s or /?
        parts = re.split(r"[\\/]", value)
        if _is_absolute(value) or value.startswith("~") or ".." in parts:
            result.append(value)
    return result


def _resolve_argument(root: Path, value: str) -> Path:
    if value.startswith("~"):
        value = os.path.expanduser(value)
    path = Path(value)
    if not path.is_absolute() and not _is_absolute(value):
        path = root / value
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path


# --- Docker -----------------------------------------------------------------


def _which(program: str) -> str | None:
    # Separate so tests can pretend Docker is (not) installed.
    return shutil.which(program)


class SandboxUnavailable(RuntimeError):
    pass


def _default_user() -> str:
    if hasattr(os, "getuid") and os.getuid() != 0:
        # Files the commands write in the workspace stay owned by the user.
        return f"{os.getuid()}:{os.getgid()}"
    return "1000:1000"


def network_option(value: str | None) -> str:
    """AGENT_SANDBOX_NETWORK: off (default) -> none, on -> bridge, else as given."""
    value = (value or "").strip().lower()
    if value in {"", "0", "off", "false", "no", "none"}:
        return "none"
    if value in {"1", "on", "true", "yes"}:
        return "bridge"
    return value


def database_label(database: Path) -> str:
    """Label value that ties containers to one server's database."""
    return hashlib.sha256(str(Path(database).resolve()).encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class DockerConfig:
    image: str = "python:3.12-slim"
    network: str = "none"
    memory: str = "1g"
    cpus: str = "1"
    pids: int = 256
    user: str = ""
    docker: str = "docker"
    start_timeout_seconds: int = 300


Runner = Callable[..., subprocess.CompletedProcess]
# Returns workspace-relative POSIX paths to hide in the container, each with
# True for a folder (see tools.find_secret_paths).
HiddenPaths = Callable[[], list[tuple[str, bool]]]


class DockerSandbox:
    """One container for one run, started on the first command."""

    LABEL = "agent-team.sandbox"
    LABEL_RUN = "agent-team.run"
    LABEL_DB = "agent-team.db"

    def __init__(
        self,
        workspace: Path,
        config: DockerConfig,
        run_id: str,
        db_label: str = "",
        runner: Runner | None = None,
        hidden_paths: HiddenPaths | None = None,
    ):
        self.workspace = workspace.resolve()
        self.config = config
        self.run_id = run_id
        self.db_label = db_label
        self._run = runner
        self.hidden_paths = hidden_paths
        self.container: str | None = None
        self._lock = threading.Lock()
        self._empty_dir: str | None = None

    def _empty_file(self) -> str:
        """A read-only empty file to mount over secret files."""
        if self._empty_dir is None:
            self._empty_dir = tempfile.mkdtemp(prefix="agent-team-sandbox-")
        path = os.path.join(self._empty_dir, "empty")
        if not os.path.exists(path):
            open(path, "w").close()
            os.chmod(path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        return path

    def extra_mounts(self) -> list[str]:
        """--mount values that protect .git and hide secret files.

        .git is read-only, so commands in the container cannot add hooks or
        config that git on this computer would run later. Secret files and
        folders (.env, keys, .ssh ...) present when the container starts are
        covered by an empty file or an empty folder.
        """
        mounts: list[str] = []
        git_dir = self.workspace / ".git"
        if git_dir.is_dir() and not git_dir.is_symlink():
            mounts.append(f"type=bind,source={git_dir},target=/workspace/.git,readonly")
        for relative, is_dir in (self.hidden_paths() if self.hidden_paths else []):
            if "," in relative or '"' in relative:
                continue  # cannot be written in --mount syntax
            target = f"/workspace/{relative}"
            if is_dir:
                mounts.append(f"type=tmpfs,target={target},tmpfs-size=1m")
            else:
                mounts.append(f"type=bind,source={self._empty_file()},target={target},readonly")
        return mounts

    def _docker(self, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
        return (self._run or subprocess.run)(
            [self.config.docker, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def unavailable_reason(self) -> str | None:
        if not _which(self.config.docker):
            return "Docker is not installed (no 'docker' program on PATH)"
        try:
            probe = self._docker("version", "--format", "{{.Server.Version}}", timeout=20)
        except (OSError, subprocess.SubprocessError) as exc:
            return f"Docker did not answer: {exc}"
        if probe.returncode != 0:
            detail = (probe.stderr or probe.stdout or "").strip().splitlines()
            return "Docker is not running" + (f": {detail[-1]}" if detail else "")
        return None

    def run_arguments(self, name: str) -> list[str]:
        cfg = self.config
        return [
            "run", "-d", "--rm",
            "--name", name,
            "--label", f"{self.LABEL}=1",
            "--label", f"{self.LABEL_RUN}={self.run_id}",
            "--label", f"{self.LABEL_DB}={self.db_label}",
            "--mount", f"type=bind,source={self.workspace},target=/workspace",
            *(item for mount in self.extra_mounts() for item in ("--mount", mount)),
            "--workdir", "/workspace",
            "--user", cfg.user or _default_user(),
            "--network", cfg.network,
            "--memory", cfg.memory,
            "--cpus", cfg.cpus,
            "--pids-limit", str(cfg.pids),
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--env", "HOME=/tmp",
            "--entrypoint", "sleep",
            cfg.image, "infinity",
        ]

    def start(self) -> str:
        with self._lock:
            if self.container:
                return self.container
            name = f"agent-team-{self.run_id[:12]}-{uuid.uuid4().hex[:6]}"
            try:
                started = self._docker(*self.run_arguments(name), timeout=self.config.start_timeout_seconds)
            except subprocess.TimeoutExpired:
                self._remove(name)
                raise SandboxUnavailable("Docker took too long to start the sandbox container")
            except OSError as exc:
                raise SandboxUnavailable(f"Cannot run Docker: {exc}") from exc
            if started.returncode != 0:
                detail = (started.stderr or started.stdout or "").strip()
                raise SandboxUnavailable(f"Cannot start the sandbox container: {detail[-500:]}")
            self.container = name
            return name

    def exec(self, args: list[str], timeout: float) -> subprocess.CompletedProcess:
        container = self.start()
        program = args[0]
        if _has_folder(program) and not _is_absolute(program):
            # A program in the workspace, e.g. ./gradlew or scripts\build.sh.
            relative = (self.workspace / program).resolve().relative_to(self.workspace)
            program = str(PurePosixPath("/workspace", *relative.parts))
        command = ["exec", "--workdir", "/workspace", container, program, *args[1:]]
        try:
            return self._docker(*command, timeout=timeout)
        except subprocess.TimeoutExpired:
            # Killing docker exec does not stop the process in the container,
            # so remove the container; the next command gets a fresh one.
            self.stop()
            raise

    def stop(self) -> bool:
        with self._lock:
            name, self.container = self.container, None
        if self._empty_dir:
            empty = os.path.join(self._empty_dir, "empty")
            if os.path.exists(empty):
                os.chmod(empty, stat.S_IREAD | stat.S_IWRITE)  # Windows will not delete read-only files
            shutil.rmtree(self._empty_dir, ignore_errors=True)
            self._empty_dir = None
        if not name:
            return False
        self._remove(name)
        return True

    def _remove(self, name: str) -> None:
        try:
            self._docker("rm", "-f", name, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass

    @classmethod
    def remove_leftovers(
        cls, config: DockerConfig, db_label: str, runner: Runner | None = None
    ) -> int:
        """Remove containers a stopped server left behind for this database."""
        runner = runner or subprocess.run
        if not _which(config.docker):
            return 0
        try:
            listed = runner(
                [config.docker, "ps", "-aq", "--filter", f"label={cls.LABEL}=1",
                 "--filter", f"label={cls.LABEL_DB}={db_label}"],
                capture_output=True, text=True, timeout=20, check=False, stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return 0
        ids = listed.stdout.split() if listed.returncode == 0 else []
        if ids:
            try:
                runner([config.docker, "rm", "-f", *ids], capture_output=True, text=True,
                       timeout=60, check=False, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                return 0
        return len(ids)


EventCallback = Callable[[str, str, dict[str, Any]], None]


class RunSandbox:
    """Where one run's commands go: its Docker container, or the host.

    With mode "docker" the first command checks Docker and starts the
    container. If Docker cannot be used, commands fall back to the host
    (``SANDBOX_UNAVAILABLE`` event) unless ``require`` is set, in which case
    run_command fails with the reason.
    """

    def __init__(
        self,
        mode: str,
        workspace: Path,
        run_id: str,
        config: DockerConfig | None = None,
        require: bool = False,
        db_label: str = "",
        on_event: EventCallback | None = None,
        runner: Runner | None = None,
        hidden_paths: HiddenPaths | None = None,
    ):
        self.mode = mode
        self.require = require
        self.on_event = on_event or (lambda *_: None)
        self.docker: DockerSandbox | None = None
        if mode == "docker":
            self.docker = DockerSandbox(
                workspace, config or DockerConfig(), run_id, db_label, runner, hidden_paths
            )
        self._resolved = mode != "docker"
        self._lock = threading.Lock()
        self.fallback_reason: str | None = None

    @property
    def kind(self) -> str:
        """"docker" while commands go to the container, else "host"."""
        return "docker" if self.docker is not None else "host"

    def prepare(self) -> str:
        """Make sure the sandbox is usable; returns kind. Raises SandboxUnavailable."""
        with self._lock:
            if self._resolved:
                if self.docker is not None:
                    self.docker.start()
                return self.kind
            assert self.docker is not None
            reason = self.docker.unavailable_reason()
            if reason is None:
                try:
                    self.docker.start()
                except SandboxUnavailable as exc:
                    reason = str(exc)
            if reason is not None:
                if self.require:
                    raise SandboxUnavailable(
                        f"{reason}. AGENT_SANDBOX_REQUIRE is on, so commands are not run on this computer."
                    )
                self.docker = None
                self.fallback_reason = reason
                self._resolved = True
                self.on_event(
                    "SANDBOX_UNAVAILABLE",
                    f"Docker sandbox unavailable, commands run on this computer with the command policy: {reason}",
                    {"reason": reason, "requested": "docker", "using": "host"},
                )
                return self.kind
            self._resolved = True
            cfg = self.docker.config
            self.on_event(
                "SANDBOX_STARTED",
                f"Docker sandbox started from {cfg.image}",
                {"container": self.docker.container, "image": cfg.image, "network": cfg.network,
                 "memory": cfg.memory, "cpus": cfg.cpus, "pids": cfg.pids},
            )
            return self.kind

    def exec(self, args: list[str], timeout: float) -> subprocess.CompletedProcess:
        assert self.docker is not None
        self.prepare()
        try:
            completed = self.docker.exec(args, timeout)
        except subprocess.TimeoutExpired:
            self.on_event(
                "SANDBOX_STOPPED",
                f"Command timed out after {timeout:g} s; Docker sandbox removed",
                {"reason": "timeout"},
            )
            raise
        if completed.returncode != 0 and "No such container" in (completed.stderr or ""):
            # Someone removed the container; start a new one and try once more.
            self.docker.container = None
            completed = self.docker.exec(args, timeout)
        return completed

    def close(self) -> None:
        if self.docker is not None and self.docker.stop():
            self.on_event("SANDBOX_STOPPED", "Docker sandbox removed", {})
