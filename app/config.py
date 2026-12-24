from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .anthropic_provider import AnthropicConfig
from .routing import Endpoint, ModelChoice, endpoint_from_env, parse_models, anthropic_config_from_env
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
    # Questions an agent may put to the user with ask_user in one run
    # (analysis and brainstorming). 0: never ask, record assumptions.
    max_questions: int = 3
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
    # Provider of agents that AGENT_MODELS does not route elsewhere
    # (AI_PROVIDER): "openai", "anthropic" or a name from AGENT_PROVIDER_*.
    default_provider: str = "openai"
    # AGENT_MODELS: agent id (or "*") -> provider and model (app/routing.py).
    models: dict[str, ModelChoice] = field(default_factory=dict)
    # Endpoints other than "openai" (which uses base_url/api_key/model).
    endpoints: dict[str, Endpoint] = field(default_factory=dict)
    anthropic: AnthropicConfig = field(default_factory=AnthropicConfig)
    # JSON file of MCP servers whose tools agents may use (app/mcp.py).
    mcp_config: Path | None = None
    # A .json/.toml file, or a folder of them, with custom workflows
    # (app/custom_workflows.py).
    workflows_path: Path | None = None
    # Run the steps of a parallel group (WorkflowStep.group) at the same time.
    parallel_steps: bool = True
    # A run that writes waits while another run holds the same workspace.
    workspace_lock: bool = True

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

        from .agents import AGENT_BY_ID

        default_provider = (os.getenv("AI_PROVIDER") or "openai").strip().lower()
        models = parse_models(os.getenv("AGENT_MODELS"), default_provider)
        unknown = sorted(a for a in models if a != "*" and a not in AGENT_BY_ID)
        if unknown:
            raise ValueError(
                f"AGENT_MODELS names unknown agents: {', '.join(unknown)} "
                f"(agents: {', '.join(AGENT_BY_ID)})"
            )
        names = {default_provider} | {choice.provider for choice in models.values()}
        endpoints = {name: endpoint_from_env(name) for name in sorted(names) if name != "openai"}

        # Mock mode is the safe default for a first run. It becomes false
        # automatically only when the default provider has its endpoint and
        # key, unless AGENT_MOCK explicitly overrides the choice.
        if default_provider == "openai":
            mock_default = not (base_url and api_key)
        else:
            mock_default = not endpoints[default_provider].configured
        mock = _env_bool("AGENT_MOCK", mock_default)
        request_timeout = int(os.getenv("AGENT_REQUEST_TIMEOUT", "180"))
        stream = _env_bool("AGENT_STREAM", True)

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
            max_questions=max(int(os.getenv("AGENT_MAX_QUESTIONS", "3")), 0),
            request_timeout_seconds=request_timeout,
            max_run_tokens=max(int(os.getenv("AGENT_MAX_RUN_TOKENS", "0")), 0),
            stream=stream,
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
            default_provider=default_provider,
            models=models,
            endpoints=endpoints,
            anthropic=anthropic_config_from_env(stream=stream, timeout=request_timeout),
            mcp_config=_env_path("AGENT_MCP_CONFIG"),
            workflows_path=_env_path("AGENT_WORKFLOWS"),
            parallel_steps=_env_bool("AGENT_PARALLEL", True),
            workspace_lock=_env_bool("AGENT_WORKSPACE_LOCK", True),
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

    def endpoint(self, name: str) -> Endpoint:
        """The endpoint behind provider ``name``."""
        if name in self.endpoints:
            return self.endpoints[name]
        if name == "openai":
            return Endpoint("openai", "openai", self.base_url, self.api_key, self.model)
        if name == "mock":
            return Endpoint("mock", "mock", default_model="mock")
        if name == "anthropic":
            return Endpoint(
                "anthropic", "anthropic", self.anthropic.base_url, self.anthropic.api_key,
                self.anthropic.model, self.anthropic.auth_token,
            )
        raise ValueError(f"unknown provider {name!r}")

    def default_model(self) -> str:
        if self.default_provider == "openai":
            return self.model
        endpoint = self.endpoint(self.default_provider)
        if endpoint.kind == "anthropic" and self.default_provider == "anthropic":
            return endpoint.default_model or self.anthropic.model
        return endpoint.default_model or self.model

    def model_for(self, agent_id: str) -> ModelChoice:
        """The provider and model ``agent_id`` uses (mock: always the mock)."""
        from .routing import resolve

        if self.mock:
            return ModelChoice("mock", "mock")
        return resolve(self, agent_id)

    @property
    def provider_mode(self) -> str:
        if self.replay_path:
            return "replay"
        if self.mock:
            return "mock"
        kind = self.endpoint(self.default_provider).kind
        return "anthropic" if kind == "anthropic" else "openai-compatible"

    def public_dict(self) -> dict:
        """Settings that are safe to expose through the local API."""
        return {
            "host": self.host,
            "port": self.port,
            "provider_mode": self.provider_mode,
            "model": self.model if self.mock else self.default_model(),
            "default_provider": self.default_provider,
            "models": {agent: choice.label() for agent, choice in self.models.items()},
            "providers": [self.endpoint(n).public_dict() for n in sorted({self.default_provider} | {c.provider for c in self.models.values()})],
            "base_url_configured": bool(self.base_url),
            "api_key_configured": bool(self.api_key),
            "workspace": str(self.workspace),
            "max_run_tokens": self.max_run_tokens,
            "max_tool_steps": self.max_tool_steps,
            "max_fix_attempts": self.max_fix_attempts,
            "max_questions": self.max_questions,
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
            "mcp_config": bool(self.mcp_config),
            "custom_workflows": bool(self.workflows_path),
            "parallel_steps": self.parallel_steps,
            "workspace_lock": self.workspace_lock,
            "recording": bool(self.record_path),
            "replay": self.replay_path.name if self.replay_path else None,
        }
