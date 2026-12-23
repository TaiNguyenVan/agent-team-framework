"""Anthropic Messages API provider (Claude), with the standard library only.

The workflow speaks the OpenAI chat format internally. This provider
translates it to ``POST {base_url}/v1/messages`` and back:

- system messages become the top-level ``system`` field;
- an assistant message's ``tool_calls`` become ``tool_use`` blocks, and
  ``tool`` messages become ``tool_result`` blocks in one user message;
- consecutive messages of the same role are merged, as the API expects.

Claude's answer can hold ``thinking`` blocks that have to be sent back
unchanged with the tool results that follow, so ChatResult.extra carries
the answer's raw content blocks as ``anthropic_content``. The workflow keeps
it on the assistant message (and in the step journal, so a resume sends the
same history); the OpenAI-compatible provider never sends it.
"""
from __future__ import annotations

import http.client
import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .provider import ActivityCallback, ChatResult, ProviderError, STREAM_FALLBACK_STATUSES, _sse_events
from .retry import is_retryable_status, parse_retry_after

API_VERSION = "2026-10-21"
DEFAULT_BASE_URL = "https://api.anthropic.com"
DEFAULT_MODEL = "claude-opus-5-6"
# Key of ChatResult.extra / the assistant message that holds Claude's blocks.
CONTENT_KEY = "anthropic_content"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept server-side refusal fallbacks ("fallbacks": "default").
_FALLBACK_MODELS = (
    "claude-fable-5-2", "claude-fable-5-1", "claude-mythos-5-2", "claude-mythos-5-1",
    "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-6", "claude-sonnet-5-5",
)
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class AnthropicConfig:
    api_key: str = ""
    # Sent as "Authorization: Bearer" when there is no api_key.
    auth_token: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    # Output cap per call. Streaming calls can afford a large one.
    max_tokens: int = 64000
    max_tokens_no_stream: int = 16000
    # output_config.effort; empty: the model's default.
    effort: str = "medium"
    # Ask the API to retry a refused request on another model.
    fallbacks: bool = True
    stream: bool = True
    request_timeout_seconds: int = 180

    @property
    def configured(self) -> bool:
        return bool(self.api_key or self.auth_token)


def _text_of(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "") if isinstance(part, dict) else str(part) for part in content
        )
    return str(content)


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def to_anthropic(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Translate OpenAI-format messages to (system, Anthropic messages)."""
    system: list[str] = []
    out: list[dict[str, Any]] = []

    def add(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for message in messages:
        role = message.get("role")
        if role == "system":
            text = _text_of(message.get("content"))
            if text:
                system.append(text)
        elif role == "user":
            text = _text_of(message.get("content"))
            if text:
                add("user", [{"type": "text", "text": text}])
        elif role == "assistant":
            raw = message.get(CONTENT_KEY)
            if isinstance(raw, list) and raw:
                # Claude's own blocks, thinking included, exactly as received.
                add("assistant", [dict(block) for block in raw])
                continue
            blocks: list[dict[str, Any]] = []
            text = _text_of(message.get("content"))
            if text:
                blocks.append({"type": "text", "text": text})
            for index, call in enumerate(message.get("tool_calls") or []):
                function = call.get("function") or {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.get("id") or f"call_{index}",
                        "name": function.get("name", ""),
                        "input": _arguments(function.get("arguments")),
                    }
                )
            add("assistant", blocks)
        elif role == "tool":
            add(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": message.get("tool_call_id") or "",
                        "content": _text_of(message.get("content")) or "(no output)",
                    }
                ],
            )
    return "\n\n".join(system), out


def to_anthropic_tools(tools: list[dict] | None) -> list[dict[str, Any]]:
    result = []
    for tool in tools or []:
        function = tool.get("function") or {}
        result.append(
            {
                "name": function.get("name", ""),
                "description": function.get("description", ""),
                "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return result


def _usage(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Anthropic usage as the framework counts it: cache reads and writes are
    input tokens too."""
    if not isinstance(raw, dict):
        return None
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    if not any(isinstance(raw.get(k), int) for k in keys + ("output_tokens",)):
        return None
    return {
        "input_tokens": sum(int(raw.get(k) or 0) for k in keys),
        "output_tokens": int(raw.get("output_tokens") or 0),
        "estimated": False,
    }


def from_anthropic(blocks: list[dict[str, Any]], stop_reason: str | None, usage, raw) -> ChatResult:
    """Build a ChatResult from Claude's content blocks."""
    if stop_reason == "refusal":
        raise ProviderError("Claude declined this request (stop_reason: refusal)")
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    tool_calls = [
        {
            "id": b.get("id"),
            "type": "function",
            "function": {"name": b.get("name", ""), "arguments": json.dumps(b.get("input") or {})},
        }
        for b in blocks
        if b.get("type") == "tool_use"
    ]
    # Tool calls only count when Claude stopped to wait for them; an answer
    # cut off at max_tokens may hold a half-written one.
    if stop_reason != "tool_use":
        tool_calls = []
    return ChatResult(
        content=text,
        tool_calls=tool_calls or None,
        raw=raw,
        usage=_usage(usage),
        extra={CONTENT_KEY: blocks} if blocks else None,
    )


class AnthropicProvider:
    """Calls Claude through the Messages API; see the module docstring."""

    def __init__(self, config: AnthropicConfig, model: str | None = None):
        self.config = config
        self.model = model or config.model
        self._stream = config.stream

    def _fallbacks(self) -> bool:
        return self.config.fallbacks and self.model in _FALLBACK_MODELS

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict] | None = None,
        on_activity: ActivityCallback | None = None,
    ) -> ChatResult:
        if not self.config.configured:
            raise ProviderError("Anthropic API key is not configured (ANTHROPIC_API_KEY)")
        if self._stream:
            try:
                return self._call(messages, tools, on_activity, stream=True)
            except ProviderError as exc:
                if exc.status not in STREAM_FALLBACK_STATUSES or exc.status == 400:
                    # A 400 from Claude is about the request, not streaming.
                    raise
            result = self._call(messages, tools, on_activity, stream=False)
            self._stream = False
            return result
        return self._call(messages, tools, on_activity, stream=False)

    def build_payload(self, messages, tools, *, stream: bool) -> dict[str, Any]:
        system, converted = to_anthropic(messages)
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.config.max_tokens if stream else self.config.max_tokens_no_stream,
            "messages": converted,
        }
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = to_anthropic_tools(tools)
        if self.config.effort:
            payload["output_config"] = {"effort": self.config.effort}
        if self._fallbacks():
            payload["fallbacks"] = "default"
        if stream:
            payload["stream"] = True
        return payload

    def _headers(self, stream: bool) -> dict[str, str]:
        headers = {
            "anthropic-version": API_VERSION,
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
        }
        if self.config.api_key:
            headers["x-api-key"] = self.config.api_key
        else:
            headers["Authorization"] = f"Bearer {self.config.auth_token}"
        if self._fallbacks():
            headers["anthropic-beta"] = FALLBACK_BETA
        return headers

    def _call(self, messages, tools, on_activity, *, stream: bool) -> ChatResult:
        payload = self.build_payload(messages, tools, stream=stream)
        base = self.config.base_url.rstrip("/")
        url = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(stream),
            method="POST",
        )
        timeout = self.config.request_timeout_seconds
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                headers = getattr(response, "headers", None) or {}
                content_type = (headers.get("Content-Type") or "").lower()
                if stream and "text/event-stream" in content_type:
                    if on_activity:
                        on_activity(0, True)
                    return _read_stream(response, on_activity)
                body = response.read()
                if on_activity:
                    on_activity(len(body), False)
        except ProviderError:
            raise
        except urllib.error.HTTPError as exc:
            body_text = exc.read().decode("utf-8", errors="replace")[:1000]
            raise ProviderError(
                f"Anthropic API returned HTTP {exc.code}: {body_text}",
                retryable=is_retryable_status(exc.code),
                status=exc.code,
                retry_after=parse_retry_after(exc.headers.get("retry-after") if exc.headers else None),
            ) from exc
        except (socket.timeout, TimeoutError) as exc:
            what = "No data from the Anthropic API" if stream else "No answer from the Anthropic API"
            raise ProviderError(
                f"{what} for {timeout} seconds (AGENT_REQUEST_TIMEOUT)", retryable=True
            ) from exc
        except (urllib.error.URLError, ConnectionError, http.client.HTTPException, OSError) as exc:
            raise ProviderError(f"Could not call the Anthropic API: {exc}", retryable=True) from exc

        try:
            raw = json.loads(body.decode("utf-8"))
            blocks = raw["content"]
        except Exception as exc:
            raise ProviderError(f"Unexpected Anthropic API response: {body[:1000]!r}") from exc
        return from_anthropic(blocks, raw.get("stop_reason"), raw.get("usage"), raw)


def _read_stream(response, on_activity: ActivityCallback | None) -> ChatResult:
    """Assemble Claude's streamed answer (Messages API SSE events)."""
    blocks: dict[int, dict[str, Any]] = {}
    partial_json: dict[int, list[str]] = {}
    usage: dict[str, Any] = {}
    stop_reason = None
    done = False
    for data, _line in _sse_events(response):
        if data is None:
            if on_activity:
                on_activity(0, True)
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"Invalid event in Anthropic stream: {data[:300]!r}") from exc
        kind = event.get("type") if isinstance(event, dict) else None
        received = 0
        if kind == "message_start":
            usage.update((event.get("message") or {}).get("usage") or {})
        elif kind == "content_block_start":
            index = int(event.get("index", len(blocks)))
            block = dict(event.get("content_block") or {})
            if block.get("type") == "tool_use":
                block["input"] = {}
                partial_json[index] = []
            blocks[index] = block
        elif kind == "content_block_delta":
            index = int(event.get("index", 0))
            block = blocks.setdefault(index, {"type": "text", "text": ""})
            delta = event.get("delta") or {}
            dtype = delta.get("type")
            if dtype == "text_delta":
                block["text"] = block.get("text", "") + delta.get("text", "")
                received = len(delta.get("text", ""))
            elif dtype == "input_json_delta":
                partial_json.setdefault(index, []).append(delta.get("partial_json", ""))
                received = len(delta.get("partial_json", ""))
            elif dtype == "thinking_delta":
                block["thinking"] = block.get("thinking", "") + delta.get("thinking", "")
                received = len(delta.get("thinking", ""))
            elif dtype == "signature_delta":
                block["signature"] = block.get("signature", "") + delta.get("signature", "")
            elif dtype == "citations_delta":
                block.setdefault("citations", []).append(delta.get("citation"))
        elif kind == "content_block_stop":
            index = int(event.get("index", 0))
            if index in partial_json:
                text = "".join(partial_json.pop(index))
                try:
                    blocks[index]["input"] = json.loads(text) if text.strip() else {}
                except json.JSONDecodeError:
                    blocks[index]["input"] = {}
        elif kind == "message_delta":
            delta = event.get("delta") or {}
            stop_reason = delta.get("stop_reason") or stop_reason
            usage.update(event.get("usage") or {})
        elif kind == "message_stop":
            done = True
            break
        elif kind == "error":
            error = event.get("error") or {}
            retryable = error.get("type") in {"overloaded_error", "api_error", "rate_limit_error"}
            raise ProviderError(
                f"Anthropic stream error: {str(error)[:1000]}", retryable=retryable
            )
        if on_activity:
            on_activity(received, True)

    if not done and stop_reason is None:
        raise ProviderError("Anthropic stream ended before the answer was complete", retryable=True)
    ordered = [blocks[i] for i in sorted(blocks)]
    raw = {"content": ordered, "stop_reason": stop_reason, "usage": usage, "streamed": True}
    return from_anthropic(ordered, stop_reason, usage, raw)
