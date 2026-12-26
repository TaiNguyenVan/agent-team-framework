from __future__ import annotations

import http.client
import json
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:  # pragma: no cover
    from .config import Settings
from .retry import is_retryable_status, parse_retry_after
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
    # Provider-specific fields to keep on the assistant message and send back
    # with the next call of the same step, e.g. Claude's thinking blocks
    # (app/anthropic_provider.py). The workflow journals them for a resume.
    extra: dict[str, Any] | None = None


class ProviderError(RuntimeError):
    """A model call failed.

    ``retryable`` says whether trying again may help (network errors,
    timeouts, HTTP 408, 429 and 5xx); ``retry_after`` is the wait in seconds
    the server asked for, if any.
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status: int | None = None,
        retry_after: float | None = None,
    ):
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after


# Called while a model answer arrives: characters of new text (0 for a
# keep-alive or a chunk with no text) and whether the answer is streamed.
ActivityCallback = Callable[[int, bool], None]

# Errors a server may send for a request it cannot stream; the call is then
# made once more without streaming.
STREAM_FALLBACK_STATUSES = frozenset({400, 404, 405, 415, 422, 501})


MOCK_TEST_CASE_REPORT = """## {agent_id} output (mock)

## Summary

- Completed this stage in mock mode; replace mock mode with a real model for real analysis.

## Requirement statements

- R1: (mock) the requirement, split into testable statements.

## Clarifying questions

| ID | Question | Why it matters | Options | Proposed default | Affects |
| --- | --- | --- | --- | --- | --- |
| Q1 | (mock) an open question | changes the expected result | A / B | A | R1 |

## Use cases

- UC-01 (mock): the main flow.

## Test cases

{header}
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| TC-01 | UC-01 | R1 | - | positive | none | `1+2` | 3 | high |
| TC-02 | UC-01 | R1 | Q1 | boundary | none | `-3+4` | 1 (if Q1 = A) | medium |
| TC-03 | UC-01 | R1 | - | error | none | `2 \\| 3` | an error message | low |

## Traceability

- R1: TC-01, TC-02, TC-03

## Open items

- Q1
"""


class MockProvider:
    """Deterministic provider for demos and tests.

    It lets the whole framework run before the company endpoint is connected.
    It reports no token usage, so the workflow estimates it.
    The Developer agent emits one write_file tool call so the approval flow can
    be tested end to end.
    """

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict] | None = None,
        on_activity: ActivityCallback | None = None,
    ) -> ChatResult:
        if on_activity:
            on_activity(0, False)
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

        user = next((m.get("content", "") for m in messages if m.get("role") == "user"), "")
        from .workflows import TEST_CASE_HEADER

        # The last step of requirement-analysis is asked for a test case
        # table; the mock writes a small one so the CSV export has data.
        if TEST_CASE_HEADER in user:
            return ChatResult(content=MOCK_TEST_CASE_REPORT.format(agent_id=agent_id, header=TEST_CASE_HEADER))
        # A test or QA step of a fix loop is asked for a verdict; the mock passes.
        verdict = "\n\nVERDICT: PASS" if "# Verdict\n" in user else ""
        return ChatResult(
            content=(
                f"## {agent_id} output (mock)\n\n"
                "- Completed this stage in mock mode.\n"
                "- Replace mock mode with the company endpoint for real model output.\n"
                "- Handoff is ready for the next agent."
                + verdict
            )
        )


class OpenAICompatibleProvider:
    """Minimal OpenAI-compatible chat-completions client.

    Expected endpoint shape:
        POST {base_url}/chat/completions
        Authorization: Bearer <key>

    With ``settings.stream`` the answer is requested as Server-Sent Events.
    The socket timeout then limits the time between two pieces of data, not
    the whole answer, so a long answer that keeps arriving never times out.
    If the endpoint refuses to stream, the call is repeated without streaming
    and streaming stays off for this provider.
    """

    def __init__(self, settings: "Settings"):
        self.settings = settings
        self._stream = settings.stream

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict] | None = None,
        on_activity: ActivityCallback | None = None,
    ) -> ChatResult:
        if not self.settings.base_url:
            raise ProviderError("AI base URL is not configured")
        if not self.settings.api_key:
            raise ProviderError("AI API key is not configured")

        if self._stream:
            try:
                return self._call(messages, tools, on_activity, stream=True)
            except ProviderError as exc:
                if exc.status not in STREAM_FALLBACK_STATUSES:
                    raise
            result = self._call(messages, tools, on_activity, stream=False)
            # Only now is it clear the error was about streaming.
            self._stream = False
            return result
        return self._call(messages, tools, on_activity, stream=False)

    def _call(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict] | None,
        on_activity: ActivityCallback | None,
        *,
        stream: bool,
    ) -> ChatResult:
        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": [_openai_message(m) for m in messages],
            "temperature": 0.2,
            "stream": stream,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        request = urllib.request.Request(
            f"{self.settings.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.settings.api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream" if stream else "application/json",
            },
            method="POST",
        )
        timeout = self.settings.request_timeout_seconds
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                headers = getattr(response, "headers", None) or {}
                content_type = (headers.get("Content-Type") or "").lower()
                if stream and "text/event-stream" in content_type:
                    if on_activity:
                        on_activity(0, True)
                    return _read_stream(response, on_activity)
                # Not streamed, or the server ignored "stream": read it whole.
                body = response.read()
                if on_activity:
                    on_activity(len(body), False)
        except ProviderError:
            raise
        except urllib.error.HTTPError as exc:
            body_text = exc.read().decode("utf-8", errors="replace")[:1000]
            raise ProviderError(
                f"AI endpoint returned HTTP {exc.code}: {body_text}",
                retryable=is_retryable_status(exc.code),
                status=exc.code,
                retry_after=parse_retry_after(exc.headers.get("Retry-After") if exc.headers else None),
            ) from exc
        except (socket.timeout, TimeoutError) as exc:
            what = "No data from AI endpoint" if stream else "No answer from AI endpoint"
            raise ProviderError(
                f"{what} for {timeout} seconds (AGENT_REQUEST_TIMEOUT)", retryable=True
            ) from exc
        except (urllib.error.URLError, ConnectionError, http.client.HTTPException, OSError) as exc:
            raise ProviderError(f"Could not call AI endpoint: {exc}", retryable=True) from exc

        try:
            raw = json.loads(body.decode("utf-8"))
            message = raw["choices"][0]["message"]
        except Exception as exc:
            raise ProviderError(f"Unexpected AI endpoint response: {body[:1000]!r}") from exc

        return ChatResult(
            content=message.get("content") or "",
            # Tool calls are kept exactly as received, extra fields included
            # (Gemini's extra_content.google.thought_signature must go back).
            tool_calls=message.get("tool_calls") or None,
            raw=raw,
            usage=usage_from_response(raw),
            extra=_message_extra(message),
        )


# Fields an OpenAI-compatible endpoint may put on an assistant message that
# must be sent back unchanged with the next call. Gemini's OpenAI endpoint puts
# its thought signature in extra_content.google.thought_signature, on tool
# calls and sometimes on the message itself; an endpoint that sends none gets
# none back.
OPENAI_PASSTHROUGH_KEYS = ("extra_content",)

# Keys of an OpenAI chat message; anything else on a message (another
# provider's extra fields, such as Claude's raw content blocks) is not sent.
_OPENAI_MESSAGE_KEYS = frozenset(
    {"role", "content", "name", "tool_calls", "tool_call_id", *OPENAI_PASSTHROUGH_KEYS}
)


def _openai_message(message: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in message.items() if k in _OPENAI_MESSAGE_KEYS}


def _message_extra(message: dict[str, Any]) -> dict[str, Any] | None:
    """The passthrough fields of an assistant message, for ChatResult.extra."""
    extra = {k: message[k] for k in OPENAI_PASSTHROUGH_KEYS if message.get(k) is not None}
    return extra or None


def _merge_field(target: dict[str, Any], key: str, value: Any) -> None:
    """Add a streamed field to an assembled one: objects are merged key by
    key, anything else replaces what came before (a signature arrives whole)."""
    current = target.get(key)
    if isinstance(current, dict) and isinstance(value, dict):
        for inner_key, inner_value in value.items():
            _merge_field(current, inner_key, inner_value)
    elif isinstance(value, dict):
        target[key] = {}
        _merge_field(target, key, value)
    else:
        target[key] = value


def _sse_events(lines):
    """Yield (data, raw_line) from SSE lines; data is None for non-event lines."""
    data_lines: list[str] = []
    for raw_line in lines:
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data_lines:
                yield "\n".join(data_lines), raw_line
                data_lines = []
            else:
                yield None, raw_line
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
        else:
            # Comments (": keep-alive"), event names, ids: activity only.
            yield None, raw_line
    if data_lines:
        yield "\n".join(data_lines), b""


def _read_stream(response, on_activity: ActivityCallback | None) -> ChatResult:
    """Assemble a streamed chat completion into one ChatResult."""
    content: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    message_extra: dict[str, Any] = {}
    usage = None
    finish_reason = None
    done = False
    for data, _line in _sse_events(response):
        if data is None:
            if on_activity:
                on_activity(0, True)
            continue
        if data.strip() == "[DONE]":
            done = True
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"Invalid chunk in AI endpoint stream: {data[:300]!r}") from exc
        if isinstance(chunk, dict) and chunk.get("error"):
            raise ProviderError(f"AI endpoint stream error: {str(chunk['error'])[:1000]}")
        usage = usage_from_response(chunk) or usage
        received = 0
        for choice in (chunk.get("choices") or []) if isinstance(chunk, dict) else []:
            delta = choice.get("delta") or {}
            for key in OPENAI_PASSTHROUGH_KEYS:
                if delta.get(key) is not None:
                    _merge_field(message_extra, key, delta[key])
            text = delta.get("content") or ""
            if text:
                content.append(text)
                received += len(text)
            # Reasoning models stream their thinking separately; it shows the
            # model is working but is not part of the answer.
            reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
            if isinstance(reasoning, str):
                received += len(reasoning)
            for part in delta.get("tool_calls") or []:
                index = part.get("index", len(calls))
                slot = calls.setdefault(
                    index,
                    {"id": None, "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if part.get("id"):
                    slot["id"] = part["id"]
                function = part.get("function") or {}
                if function.get("name"):
                    slot["function"]["name"] += function["name"]
                if function.get("arguments"):
                    slot["function"]["arguments"] += function["arguments"]
                    received += len(function["arguments"])
                # Anything else on the call (Gemini's extra_content with its
                # thought signature) is kept as received, to be sent back.
                for key, value in part.items():
                    if key not in ("index", "id", "function") and value is not None:
                        _merge_field(slot, key, value)
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]
        if on_activity:
            on_activity(received, True)

    if not done and finish_reason is None:
        raise ProviderError(
            "AI endpoint stream ended before the answer was complete", retryable=True
        )
    tool_calls = []
    for index in sorted(calls):
        call = calls[index]
        call["id"] = call["id"] or f"call_{index}"
        tool_calls.append(call)
    message = {"role": "assistant", "content": "".join(content)}
    if tool_calls:
        message["tool_calls"] = tool_calls
    message.update(message_extra)
    raw = {
        "choices": [{"message": message, "finish_reason": finish_reason}],
        "streamed": True,
    }
    return ChatResult(
        content=message["content"],
        tool_calls=tool_calls or None,
        raw=raw,
        usage=usage,
        extra=dict(message_extra) or None,
    )


def build_provider(settings: "Settings"):
    """The default provider (see app/routing.py for per-agent providers)."""
    from .routing import build_default

    return build_default(settings)
