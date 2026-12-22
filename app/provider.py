from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .config import Settings
from .usage import usage_from_response


@dataclass
class ChatResult:
    content: str = ""
    tool_calls: list[dict[str, Any]] | None = None
    raw: dict[str, Any] | None = None
    # Token usage reported by the endpoint: input_tokens, output_tokens and
    # estimated=False. None when the endpoint reports none; the workflow then
    # estimates it.
    usage: dict[str, Any] | None = None


class ProviderError(RuntimeError):
    pass


class MockProvider:
    """Deterministic provider for demos and tests.

    It lets the whole framework run before the company endpoint is connected.
    It reports no token usage, so the workflow estimates it.
    The Developer agent emits one write_file tool call so the approval flow can
    be tested end to end.
    """

    def chat(self, messages: list[dict[str, Any]], tools: list[dict] | None = None) -> ChatResult:
        system = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
        match = re.search(r"\[agent:([a-z0-9-]+)\]", system)
        agent_id = match.group(1) if match else "agent"
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        tool_names = {t.get("function", {}).get("name") for t in tools or []}

        # In a review, the first agent with git tools reads the diff, so the
        # mock exercises the git tool path end to end.
        if agent_id == "analyzer" and "git_diff" in tool_names and not has_tool_result:
            user = next((m.get("content", "") for m in messages if m.get("role") == "user"), "")
            target = re.search(r"# Review target\n(\S+)", user)
            if target:
                return ChatResult(
                    content="I will read the diff of the review target.",
                    tool_calls=[
                        {
                            "id": "mock-call-git-diff",
                            "type": "function",
                            "function": {
                                "name": "git_diff",
                                "arguments": json.dumps({"target": target.group(1)}),
                            },
                        }
                    ],
                )

        if agent_id == "developer" and tools and not has_tool_result:
            return ChatResult(
                content="I will create a small demo output file after approval.",
                tool_calls=[
                    {
                        "id": "mock-call-1",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps(
                                {
                                    "path": "AGENT_DEMO_OUTPUT.md",
                                    "content": (
                                        "# Agent demo output\n\n"
                                        "This file was created by the Developer agent "
                                        "after user approval.\n"
                                    ),
                                }
                            ),
                        },
                    }
                ],
            )

        if agent_id == "developer" and has_tool_result:
            tool_text = "\n".join(
                str(m.get("content", "")) for m in messages if m.get("role") == "tool"
            )
            return ChatResult(
                content=(
                    "## Developer handoff\n\n"
                    "- Implemented the demo increment through the approved tool flow.\n"
                    f"- Tool evidence: `{tool_text[:500]}`\n"
                    "- Next: Tester and QA should verify the output."
                )
            )

        return ChatResult(
            content=(
                f"## {agent_id} output (mock)\n\n"
                "- Completed this stage in mock mode.\n"
                "- Replace mock mode with the company endpoint for real model output.\n"
                "- Handoff is ready for the next agent."
            )
        )


class OpenAICompatibleProvider:
    """Minimal OpenAI-compatible chat-completions client.

    Expected endpoint shape:
        POST {base_url}/chat/completions
        Authorization: Bearer <key>
    """

    def __init__(self, settings: Settings):
        self.settings = settings

    def chat(self, messages: list[dict[str, Any]], tools: list[dict] | None = None) -> ChatResult:
        if not self.settings.base_url:
            raise ProviderError("AI base URL is not configured")
        if not self.settings.api_key:
            raise ProviderError("AI API key is not configured")

        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": 0.2,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        request = urllib.request.Request(
            f"{self.settings.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.settings.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(
                request, timeout=self.settings.request_timeout_seconds
            ) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:1000]
            raise ProviderError(f"AI endpoint returned HTTP {exc.code}: {body}") from exc
        except Exception as exc:  # network, DNS, timeout, invalid JSON, etc.
            raise ProviderError(f"Could not call AI endpoint: {exc}") from exc

        try:
            message = raw["choices"][0]["message"]
        except Exception as exc:
            raise ProviderError(f"Unexpected AI endpoint response shape: {str(raw)[:1000]}") from exc

        return ChatResult(
            content=message.get("content") or "",
            tool_calls=message.get("tool_calls") or None,
            raw=raw,
            usage=usage_from_response(raw),
        )


def build_provider(settings: Settings):
    if settings.mock:
        return MockProvider()
    return OpenAICompatibleProvider(settings)
