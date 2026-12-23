from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .sandbox import CommandPolicy, DockerConfig, network_option

SANDBOX_MODES = {"host", "docker"}


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return max(float(value), 0.0)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_path(name: str) -> Path | None:
    value = (os.getenv(name) or "").strip()
    return Path(value) if value else None


def _sandbox_mode(value: str | None) -> str:
    mode = (value or "").strip().lower()
    if mode in {"", "off", "none", "0", "false", "no"}:
        return "host"
    if mode not in SANDBOX_MODES:
        raise ValueError(f"AGENT_SANDBOX must be 'docker' or 'host', not {value!r}")
    return mode


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables.

    Secrets are read from the environment only. They are never written to
    the database, event log, or dashboard.
    """

    host: str = "127.0.0.1"
    port: int = 8765
    base_url: str = ""
    api_key: str = ""
    model: str = "deepseek-coder"
    mock: bool = True
    workspace: Path = Path("workspace-demo")
    database: Path = Path("data/agent-team.db")
    approval_timeout_seconds: int = 3600
    # Tool rounds per step. The model call after the last round gets no
    # tools to run, so its answer always sees every tool result.
    max_tool_steps: int = 8
    # How many times a run goes back to the Developer when a test or QA step
    # reports VERDICT: FAIL (workflows with a fix loop). 0: a FAIL ends the
    # run as failed at once.
    max_fix_attempts: int = 3
    # With streaming: seconds with no data at all from the endpoint before a
    # call counts as timed out. Without streaming the whole answer must
    # arrive within it.
    request_timeout_seconds: int = 180
    # Ask the endpoint to stream its answer, so a long answer is not a timeout
    # and the dashboard can tell a working agent from a stuck one.
    stream: bool = True
    # Retries after a failed model call (network error, timeout, HTTP 408,
    # 429 or 5xx); 0 turns retries off.
    max_retries: int = 3
    retry_base_delay_seconds: float = 2.0
    retry_max_delay_seconds: float = 60.0
    # The dashboard warns that an agent may be stuck after this many seconds
    # without data from the model.
    stuck_after_seconds: int = 90
    # Tokens one run may use across all agents; 0 means no limit.
    max_run_tokens: int = 0
    # Snapshot the workspace with git before a run and after each step
    # (only when the workspace is the root of a git repository).
    snapshots: bool = True
    # Resume runs that a stopped server left interrupted when it starts again.
    auto_resume: bool = False
    # Stop resuming a run automatically after this many automatic resumes,
    # so a step that crashes the server cannot loop forever.
    auto_resume_max: int = 3
    # Where run_command runs: "host" (this computer, with the command
    # policy) or "docker" (one container per run; see app/sandbox.py).
    sandbox: str = "host"
    # With sandbox "docker": refuse commands when Docker cannot be used
    # instead of running them on this computer.
    sandbox_require: bool = False
    sandbox_image: str = "python:3.12-slim"
    # "none" (no network), "bridge", or another Docker network name.
    sandbox_network: str = "none"
    sandbox_memory: str = "1g"
    sandbox_cpus: str = "1"
    sandbox_pids: int = 256
    # Docker --user; empty means the user's own uid:gid on Linux/macOS, else 1000:1000.
    sandbox_user: str = ""
    # Command policy lists (AGENT_COMMAND_ALLOW/DENY); None keeps the defaults.
    command_allow: str | None = None
    command_deny: str | None = None
    command_timeout_seconds: int = 120
    # Append every model answer to this JSON Lines file (app/replay.py).
    record_path: Path | None = None
    # Answer every model call from this recording instead of a model.
    replay_path: Path | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        base_url = (
            os.getenv("COMPANY_AI_BASE_URL")
            or os.getenv("AI_BASE_URL")
            or ""
        ).strip().rstrip("/")
        if base_url.endswith("/chat/completions"):
            base_url = base_url[: -len("/chat/completions")]

        api_key = os.getenv("COMPANY_AI_API_KEY") or os.getenv("AI_API_KEY") or ""
        model = os.getenv("COMPANY_AI_MODEL") or os.getenv("AI_MODEL") or "deepseek-coder"

        # Mock mode is the safe default for a first run. It becomes false
        # automatically only when both endpoint and key are present, unless
        # AGENT_MOCK explicitly overrides the choice.
        mock_default = not (base_url and api_key)
        mock = _env_bool("AGENT_MOCK", mock_default)

        return cls(
            host=os.getenv("AGENT_HOST", "127.0.0.1"),
            port=int(os.getenv("AGENT_PORT", "8765")),
            base_url=base_url,
            api_key=api_key,
            model=model,
            mock=mock,
            workspace=Path(os.getenv("AGENT_WORKSPACE", "workspace-demo")),
            database=Path(os.getenv("AGENT_DB", "data/agent-team.db")),
            approval_timeout_seconds=int(os.getenv("AGENT_APPROVAL_TIMEOUT", "3600")),
            max_tool_steps=max(int(os.getenv("AGENT_MAX_TOOL_STEPS", "8")), 0),
            max_fix_attempts=max(int(os.getenv("AGENT_MAX_FIX_ATTEMPTS", "3")), 0),
            request_timeout_seconds=int(os.getenv("AGENT_REQUEST_TIMEOUT", "180")),
            max_run_tokens=max(int(os.getenv("AGENT_MAX_RUN_TOKENS", "0")), 0),
            stream=_env_bool("AGENT_STREAM", True),
            max_retries=max(int(os.getenv("AGENT_MAX_RETRIES", "3")), 0),
            retry_base_delay_seconds=_env_float("AGENT_RETRY_BASE_DELAY", 2.0),
            retry_max_delay_seconds=_env_float("AGENT_RETRY_MAX_DELAY", 60.0),
            stuck_after_seconds=max(int(os.getenv("AGENT_STUCK_AFTER", "90")), 1),
            snapshots=_env_bool("AGENT_SNAPSHOTS", True),
            auto_resume=_env_bool("AGENT_AUTO_RESUME", False),
            auto_resume_max=max(int(os.getenv("AGENT_AUTO_RESUME_MAX", "3")), 0),
            sandbox=_sandbox_mode(os.getenv("AGENT_SANDBOX")),
            sandbox_require=_env_bool("AGENT_SANDBOX_REQUIRE", False),
            sandbox_image=(os.getenv("AGENT_SANDBOX_IMAGE") or "python:3.12-slim").strip(),
            sandbox_network=network_option(os.getenv("AGENT_SANDBOX_NETWORK")),
            sandbox_memory=(os.getenv("AGENT_SANDBOX_MEMORY") or "1g").strip(),
            sandbox_cpus=(os.getenv("AGENT_SANDBOX_CPUS") or "1").strip(),
            sandbox_pids=max(int(os.getenv("AGENT_SANDBOX_PIDS", "256")), 1),
            sandbox_user=(os.getenv("AGENT_SANDBOX_USER") or "").strip(),
            command_allow=os.getenv("AGENT_COMMAND_ALLOW"),
            command_deny=os.getenv("AGENT_COMMAND_DENY"),
            command_timeout_seconds=max(int(os.getenv("AGENT_COMMAND_TIMEOUT", "120")), 1),
            record_path=_env_path("AGENT_RECORD"),
            replay_path=_env_path("AGENT_REPLAY"),
        )

    def command_policy(self) -> CommandPolicy:
        return CommandPolicy.parse(self.command_allow, self.command_deny)

    def docker_config(self) -> DockerConfig:
        return DockerConfig(
            image=self.sandbox_image,
            network=self.sandbox_network,
            memory=self.sandbox_memory,
            cpus=self.sandbox_cpus,
            pids=self.sandbox_pids,
            user=self.sandbox_user,
        )

    @property
    def provider_mode(self) -> str:
        if self.replay_path:
            return "replay"
        return "mock" if self.mock else "openai-compatible"

    def public_dict(self) -> dict:
        """Settings that are safe to expose through the local API."""
        return {
            "host": self.host,
            "port": self.port,
            "provider_mode": self.provider_mode,
            "model": self.model,
            "base_url_configured": bool(self.base_url),
            "api_key_configured": bool(self.api_key),
            "workspace": str(self.workspace),
            "max_run_tokens": self.max_run_tokens,
            "max_tool_steps": self.max_tool_steps,
            "max_fix_attempts": self.max_fix_attempts,
            "stream": self.stream,
            "request_timeout_seconds": self.request_timeout_seconds,
            "max_retries": self.max_retries,
            "stuck_after_seconds": self.stuck_after_seconds,
            "snapshots": self.snapshots,
            "auto_resume": self.auto_resume,
            "sandbox": self.sandbox,
            "sandbox_require": self.sandbox_require,
            "sandbox_image": self.sandbox_image if self.sandbox == "docker" else None,
            "sandbox_network": self.sandbox_network if self.sandbox == "docker" else None,
            "command_timeout_seconds": self.command_timeout_seconds,
            "recording": bool(self.record_path),
            "replay": self.replay_path.name if self.replay_path else None,
        }
