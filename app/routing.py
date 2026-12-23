"""Which provider and model each agent uses.

``AGENT_MODELS`` maps agents to models, comma separated:

    AGENT_MODELS="po=gpt-4o-mini,scrum-master=gpt-4o-mini,developer=anthropic:claude-opus-5-6"

An entry is ``<agent id>=<model>`` (the default provider) or
``<agent id>=<provider>:<model>``; ``*=...`` sets the model of every agent
not listed. Providers:

- ``openai``: the OpenAI-compatible endpoint (``AI_BASE_URL``, ``AI_API_KEY``);
- ``anthropic``: the Anthropic Messages API (``ANTHROPIC_API_KEY``);
- ``mock``: the mock provider;
- any other name ``x``: another endpoint, read from ``AGENT_PROVIDER_X_KIND``
  (``openai`` or ``anthropic``), ``AGENT_PROVIDER_X_BASE_URL`` and
  ``AGENT_PROVIDER_X_API_KEY``.

``AI_PROVIDER`` picks the default provider (``openai`` unless set).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from .anthropic_provider import AnthropicConfig, AnthropicProvider

if TYPE_CHECKING:  # pragma: no cover
    from .config import Settings

BUILTIN_KINDS = ("openai", "anthropic", "mock")
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class ModelChoice:
    provider: str
    model: str

    def label(self) -> str:
        return f"{self.provider}:{self.model}"


@dataclass(frozen=True)
class Endpoint:
    """A provider name and how to reach it. Never shown with its key."""

    name: str
    kind: str  # openai | anthropic | mock
    base_url: str = ""
    api_key: str = ""
    default_model: str = ""
    # Anthropic only: a bearer token used when there is no API key.
    auth_token: str = ""

    @property
    def configured(self) -> bool:
        if self.kind == "mock":
            return True
        if self.kind == "anthropic":
            return bool(self.api_key or self.auth_token)
        return bool(self.base_url and self.api_key)

    def public_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "base_url_configured": bool(self.base_url),
            "api_key_configured": bool(self.api_key or self.auth_token),
        }


def parse_models(text: str | None, default_provider: str) -> dict[str, ModelChoice]:
    """Parse AGENT_MODELS into {agent id or "*": choice}."""
    choices: dict[str, ModelChoice] = {}
    for raw in (text or "").split(","):
        entry = raw.strip()
        if not entry:
            continue
        agent, sep, value = entry.partition("=")
        agent, value = agent.strip(), value.strip()
        if not sep or not agent or not value:
            raise ValueError(f"AGENT_MODELS entry {entry!r} must look like agent=model or agent=provider:model")
        provider, colon, model = value.partition(":")
        if not colon:
            provider, model = default_provider, value
        provider, model = provider.strip().lower(), model.strip()
        if not _NAME.match(provider) or not model:
            raise ValueError(f"AGENT_MODELS entry {entry!r}: bad provider or model")
        if agent in choices:
            raise ValueError(f"AGENT_MODELS lists {agent!r} twice")
        choices[agent] = ModelChoice(provider, model)
    return choices


def endpoint_from_env(name: str, env=os.environ) -> Endpoint:
    """The endpoint behind provider ``name``, from environment variables."""
    if name == "mock":
        return Endpoint("mock", "mock", default_model="mock")
    if name == "openai":
        base = (env.get("COMPANY_AI_BASE_URL") or env.get("AI_BASE_URL") or "").strip().rstrip("/")
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")]
        return Endpoint(
            "openai",
            "openai",
            base,
            env.get("COMPANY_AI_API_KEY") or env.get("AI_API_KEY") or "",
            env.get("COMPANY_AI_MODEL") or env.get("AI_MODEL") or "deepseek-coder",
        )
    if name == "anthropic":
        return Endpoint(
            "anthropic",
            "anthropic",
            (env.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").strip().rstrip("/"),
            env.get("ANTHROPIC_API_KEY") or "",
            env.get("ANTHROPIC_MODEL") or "claude-opus-5-6",
            env.get("ANTHROPIC_AUTH_TOKEN") or "",
        )
    prefix = f"AGENT_PROVIDER_{name.upper()}_"
    kind = (env.get(prefix + "KIND") or "openai").strip().lower()
    if kind not in ("openai", "anthropic"):
        raise ValueError(f"{prefix}KIND must be 'openai' or 'anthropic', not {kind!r}")
    base = (env.get(prefix + "BASE_URL") or "").strip().rstrip("/")
    if kind == "openai" and base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    if kind == "anthropic" and not base:
        base = "https://api.anthropic.com"
    return Endpoint(name, kind, base, env.get(prefix + "API_KEY") or "", env.get(prefix + "MODEL") or "")


def resolve(settings: "Settings", agent_id: str) -> ModelChoice:
    """The provider and model ``agent_id`` uses."""
    choice = settings.models.get(agent_id) or settings.models.get("*")
    if choice is not None:
        return choice
    return ModelChoice(settings.default_provider, settings.default_model())


def build(settings: "Settings", choice: ModelChoice):
    """A provider object for ``choice``."""
    from .provider import MockProvider, OpenAICompatibleProvider

    if settings.mock:
        return MockProvider()
    endpoint = settings.endpoint(choice.provider)
    if endpoint.kind == "mock":
        return MockProvider()
    if not endpoint.configured:
        raise ValueError(
            f"provider {choice.provider!r} (used for model {choice.model}) is not configured"
        )
    if endpoint.kind == "anthropic":
        config = replace(
            settings.anthropic,
            base_url=endpoint.base_url,
            api_key=endpoint.api_key,
            auth_token=endpoint.auth_token,
        )
        return AnthropicProvider(config, model=choice.model)
    return OpenAICompatibleProvider(
        replace(settings, base_url=endpoint.base_url, api_key=endpoint.api_key, model=choice.model)
    )


def anthropic_config_from_env(env=os.environ, *, stream: bool, timeout: int) -> AnthropicConfig:
    effort = (env.get("ANTHROPIC_EFFORT", "medium") or "").strip().lower()
    if effort in {"off", "none", "default"}:
        effort = ""
    from .anthropic_provider import EFFORT_LEVELS

    if effort and effort not in EFFORT_LEVELS:
        raise ValueError(f"ANTHROPIC_EFFORT must be one of {', '.join(EFFORT_LEVELS)}, not {effort!r}")
    return AnthropicConfig(
        model=env.get("ANTHROPIC_MODEL") or "claude-opus-5-6",
        max_tokens=max(int(env.get("ANTHROPIC_MAX_TOKENS", "64000")), 1),
        max_tokens_no_stream=max(int(env.get("ANTHROPIC_MAX_TOKENS_NO_STREAM", "16000")), 1),
        effort=effort,
        fallbacks=(env.get("ANTHROPIC_FALLBACKS", "1").strip().lower() not in {"0", "false", "no", "off"}),
        stream=stream,
        request_timeout_seconds=timeout,
    )


def default_choice(settings: "Settings") -> ModelChoice:
    return ModelChoice(settings.default_provider, settings.default_model())


def _wrap(settings: "Settings", provider, choice: ModelChoice):
    from .replay import RecordingProvider

    if settings.record_path:
        label = "mock" if settings.mock else choice.label()
        return RecordingProvider(provider, settings.record_path, label=label)
    return provider


def build_default(settings: "Settings"):
    """The provider of every agent that AGENT_MODELS does not route elsewhere."""
    from .replay import ReplayProvider

    if settings.replay_path:
        return ReplayProvider(settings.replay_path)
    choice = default_choice(settings)
    return _wrap(settings, build(settings, choice), choice)


def build_roles(settings: "Settings", agent_ids) -> dict[str, tuple[Any, ModelChoice]]:
    """Providers for agents whose model differs from the default.

    Agents with the same choice share one provider object. Empty in mock
    and replay mode, where one provider answers every agent.
    """
    if settings.mock or settings.replay_path:
        return {}
    default = default_choice(settings)
    shared: dict[ModelChoice, Any] = {}
    roles: dict[str, tuple[Any, ModelChoice]] = {}
    for agent_id in agent_ids:
        choice = resolve(settings, agent_id)
        if choice == default:
            continue
        if choice not in shared:
            shared[choice] = _wrap(settings, build(settings, choice), choice)
        roles[agent_id] = (shared[choice], choice)
    return roles
