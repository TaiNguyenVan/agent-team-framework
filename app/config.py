from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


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
    max_tool_steps: int = 8
    request_timeout_seconds: int = 180
    # Tokens one run may use across all agents; 0 means no limit.
    max_run_tokens: int = 0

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
            max_tool_steps=int(os.getenv("AGENT_MAX_TOOL_STEPS", "8")),
            request_timeout_seconds=int(os.getenv("AGENT_REQUEST_TIMEOUT", "180")),
            max_run_tokens=max(int(os.getenv("AGENT_MAX_RUN_TOKENS", "0")), 0),
        )

    @property
    def provider_mode(self) -> str:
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
        }
