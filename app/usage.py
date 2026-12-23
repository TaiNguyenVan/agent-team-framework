from __future__ import annotations

import json
import math
from typing import Any

# Rough rule of thumb for English text and code with BPE tokenizers. Used only
# when the endpoint reports no usage (always the case in mock mode), and every
# count built from it is marked "estimated".
CHARS_PER_TOKEN = 4


def empty_usage() -> dict[str, Any]:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "model_calls": 0,
        "estimated": False,
    }


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def estimate_call_usage(
    messages: list[dict[str, Any]],
    tools: list[dict] | None,
    content: str,
    tool_calls: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Estimate one model call from the text sent and received."""
    sent = _as_text(messages) + _as_text(tools)
    received = (content or "") + _as_text(tool_calls)
    return {
        "input_tokens": estimate_tokens(sent),
        "output_tokens": estimate_tokens(received),
        "estimated": True,
    }


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, float) and value >= 0:
        return int(value)
    return None


def usage_from_response(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Read token usage from an endpoint response, or None if it has none.

    Accepts the OpenAI shape (prompt_tokens / completion_tokens) and the
    input_tokens / output_tokens names some compatible servers use.
    """
    if not isinstance(raw, dict):
        return None
    usage = raw.get("usage")
    if not isinstance(usage, dict):
        return None
    input_tokens = _int(usage.get("prompt_tokens"))
    if input_tokens is None:
        input_tokens = _int(usage.get("input_tokens"))
    output_tokens = _int(usage.get("completion_tokens"))
    if output_tokens is None:
        output_tokens = _int(usage.get("output_tokens"))
    if input_tokens is None and output_tokens is None:
        return None
    return {
        "input_tokens": input_tokens or 0,
        "output_tokens": output_tokens or 0,
        "estimated": False,
    }


def add_call(total: dict[str, Any], call: dict[str, Any]) -> dict[str, Any]:
    """Add one model call's usage to a running total, in place."""
    total["input_tokens"] += int(call.get("input_tokens", 0))
    total["output_tokens"] += int(call.get("output_tokens", 0))
    total["total_tokens"] = total["input_tokens"] + total["output_tokens"]
    total["model_calls"] += 1
    total["estimated"] = bool(total["estimated"] or call.get("estimated"))
    return total


def merge(total: dict[str, Any], part: dict[str, Any]) -> dict[str, Any]:
    """Add an aggregated usage (several calls) to a running total, in place."""
    total["input_tokens"] += int(part.get("input_tokens", 0))
    total["output_tokens"] += int(part.get("output_tokens", 0))
    total["total_tokens"] = total["input_tokens"] + total["output_tokens"]
    total["model_calls"] += int(part.get("model_calls", 0))
    total["estimated"] = bool(total["estimated"] or part.get("estimated"))
    return total


def summarize(
    events: list[dict[str, Any]], live: dict[str, dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Token usage per agent and for the whole run.

    Finished agents are read from their AGENT_FINISHED events, so totals
    survive a server restart. ``live`` holds in-memory counts, which also
    cover the agent that is still running or stopped by an error.
    """
    agents: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("type") != "AGENT_FINISHED" or not event.get("agent_id"):
            continue
        usage = (event.get("data") or {}).get("usage")
        if isinstance(usage, dict):
            agents[event["agent_id"]] = merge(empty_usage(), usage)
    for agent_id, usage in (live or {}).items():
        agents[agent_id] = merge(empty_usage(), usage)
    total = empty_usage()
    for usage in agents.values():
        merge(total, usage)
    return {"agents": agents, "total": total}


def by_model(summary: dict[str, Any], models: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Token usage per ``provider:model``, from a summarize() result."""
    totals: dict[str, dict[str, Any]] = {}
    for agent_id, usage in (summary.get("agents") or {}).items():
        model = models.get(agent_id) or "unknown"
        merge(totals.setdefault(model, empty_usage()), usage)
    return totals
