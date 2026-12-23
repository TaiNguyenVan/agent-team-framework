"""How long each model call, tool call and step took.

Every model call adds a MODEL_CALL_FINISHED event and every tool call a
TOOL_CALL_FINISHED or TOOL_CALL_ERROR event with ``duration_ms``. The
summary is built from those events, so it survives a restart and covers
every attempt of a step, also the time spent before a crash or a resume.
Replayed calls (journal) add no new timing events, so nothing is counted
twice.

Durations are measured with a monotonic clock in whole milliseconds. A model
call's time includes its retries and the waits between them; a tool call's
time leaves out the time spent waiting for the user's approval, which is
counted separately as ``approval_wait_ms``.
"""
from __future__ import annotations

from typing import Any

SLOWEST_LIMIT = 10
TOOL_EVENTS = {"TOOL_CALL_FINISHED", "TOOL_CALL_ERROR"}


def empty_timing() -> dict[str, Any]:
    return {
        "model_ms": 0,
        "model_calls": 0,
        "retry_wait_ms": 0,
        "tool_ms": 0,
        "tool_calls": 0,
        "approval_wait_ms": 0,
        "active_ms": 0,
        "replayed_model_calls": 0,
        "replayed_tool_calls": 0,
    }


def _int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(int(value), 0)


def add_model_call(total: dict[str, Any], call: dict[str, Any]) -> dict[str, Any]:
    """Add one model call (``duration_ms``, ``retry_wait_ms``) in place."""
    total["model_ms"] += _int(call.get("duration_ms"))
    total["retry_wait_ms"] += _int(call.get("retry_wait_ms"))
    total["model_calls"] += 1
    total["active_ms"] = total["model_ms"] + total["tool_ms"]
    return total


def add_tool_call(total: dict[str, Any], call: dict[str, Any]) -> dict[str, Any]:
    """Add one tool call (``duration_ms``, ``approval_wait_ms``) in place."""
    total["tool_ms"] += _int(call.get("duration_ms"))
    total["approval_wait_ms"] += _int(call.get("approval_wait_ms"))
    total["tool_calls"] += 1
    total["active_ms"] = total["model_ms"] + total["tool_ms"]
    return total


def summarize(events: list[dict[str, Any]], limit: int = SLOWEST_LIMIT) -> dict[str, Any]:
    """Time per agent, for the whole run, and the slowest calls.

    ``agents`` and ``total`` hold ``model_ms``/``model_calls``,
    ``tool_ms``/``tool_calls``, ``retry_wait_ms``, ``approval_wait_ms`` and
    ``active_ms`` (model + tool time, without waiting for the user).
    ``agents`` also has ``step_ms``: the wall time of the agent's last
    finished attempt, from its AGENT_FINISHED event (None while it runs).
    ``slowest`` lists the ``limit`` longest calls, longest first.
    """
    agents: dict[str, dict[str, Any]] = {}
    calls: list[dict[str, Any]] = []

    def agent(agent_id: str) -> dict[str, Any]:
        if agent_id not in agents:
            agents[agent_id] = {**empty_timing(), "step_ms": None}
        return agents[agent_id]

    for event in events:
        agent_id = event.get("agent_id")
        data = event.get("data") or {}
        kind = event.get("type")
        if not agent_id or ("duration_ms" not in data and kind != "AGENT_FINISHED"):
            continue
        if kind == "MODEL_CALL_FINISHED":
            add_model_call(agent(agent_id), data)
            calls.append({
                "kind": "model",
                "agent_id": agent_id,
                "turn": data.get("turn"),
                "duration_ms": _int(data.get("duration_ms")),
                "attempts": data.get("attempts"),
                "first_data_ms": data.get("first_data_ms"),
                "event_id": event.get("id"),
                "at": event.get("created_at"),
            })
        elif kind in TOOL_EVENTS:
            add_tool_call(agent(agent_id), data)
            calls.append({
                "kind": "tool",
                "agent_id": agent_id,
                "tool": data.get("tool"),
                "turn": data.get("turn"),
                "duration_ms": _int(data.get("duration_ms")),
                "error": kind == "TOOL_CALL_ERROR",
                "event_id": event.get("id"),
                "at": event.get("created_at"),
            })
        elif kind == "AGENT_FINISHED":
            step = data.get("timing")
            if isinstance(step, dict) and "wall_ms" in step:
                agent(agent_id)["step_ms"] = _int(step.get("wall_ms"))

    total = empty_timing()
    for item in agents.values():
        for key in ("model_ms", "model_calls", "retry_wait_ms", "tool_ms", "tool_calls",
                    "approval_wait_ms", "active_ms"):
            total[key] += item[key]
    del total["replayed_model_calls"], total["replayed_tool_calls"]
    for item in agents.values():
        del item["replayed_model_calls"], item["replayed_tool_calls"]
    calls.sort(key=lambda call: call["duration_ms"], reverse=True)
    return {"agents": agents, "total": total, "slowest": calls[:limit]}
