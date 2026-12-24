"""How fast the models produce tokens: tokens per second.

Built only from MODEL_CALL_FINISHED events, like ``app/timing.py``, so it
survives a restart and covers time from before a resume. Replayed calls add
no such event and are not counted.

For each model call:

- ``call_ms`` is the time of the attempt that answered (``attempt_ms``). The
  waits between retries and the failed attempts are left out. Events written
  before ``attempt_ms`` existed fall back to ``duration_ms - retry_wait_ms``,
  which still holds the time of failed attempts.
- ``tokens_per_second`` is output tokens / ``call_ms``. It includes the time
  the model takes before its first token (reading the prompt, queueing).
- When the call was streamed and the first data arrived (``first_data_ms``),
  ``first_token_ms`` is that wait and ``generation_tokens_per_second`` is
  output tokens / (``call_ms`` - ``first_token_ms``): how fast the answer
  itself was written.

Totals divide summed tokens by summed time, so a long call weighs more than a
short one. A rate over less than ``MIN_MEASURED_MS`` of time is ``None``: the
clock is too coarse there (mock calls take about 0 ms). When the endpoint
reported no usage, the token counts are estimates (``app/usage.py``) and so is
every rate built from them: ``estimated`` is true.
"""
from __future__ import annotations

from typing import Any

MIN_MEASURED_MS = 50


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(int(value), 0)


def _rate(tokens: int, ms: int) -> float | None:
    if ms < MIN_MEASURED_MS:
        return None
    return round(tokens * 1000 / ms, 1)


def call_speed(data: dict[str, Any]) -> dict[str, Any]:
    """Speed of one model call, from a MODEL_CALL_FINISHED event's data."""
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    output = _int(usage.get("output_tokens")) or 0
    call_ms = _int(data.get("attempt_ms"))
    if call_ms is None:
        call_ms = max((_int(data.get("duration_ms")) or 0) - (_int(data.get("retry_wait_ms")) or 0), 0)
    first = _int(data.get("first_data_ms"))
    if first is not None and (data.get("streaming") is not True or first > call_ms):
        first = None
    speed: dict[str, Any] = {
        "output_tokens": output,
        "call_ms": call_ms,
        "tokens_per_second": _rate(output, call_ms),
        "first_token_ms": first,
        "generation_tokens_per_second": None,
        "estimated": bool(usage.get("estimated")),
    }
    if first is not None:
        speed["generation_tokens_per_second"] = _rate(output, call_ms - first)
    return speed


def empty_speed() -> dict[str, Any]:
    return {
        "output_tokens": 0,
        "model_ms": 0,
        "model_calls": 0,
        "tokens_per_second": None,
        "streamed_calls": 0,
        "first_token_ms": None,
        "generation_tokens_per_second": None,
        "estimated": False,
        # Sums for the rates above; dropped by summarize().
        "_first_ms": 0,
        "_generation_tokens": 0,
        "_generation_ms": 0,
    }


def _add(total: dict[str, Any], call: dict[str, Any]) -> None:
    total["output_tokens"] += call["output_tokens"]
    total["model_ms"] += call["call_ms"]
    total["model_calls"] += 1
    total["estimated"] = bool(total["estimated"] or call["estimated"])
    first = call["first_token_ms"]
    if first is not None:
        total["streamed_calls"] += 1
        total["_first_ms"] += first
        total["_generation_tokens"] += call["output_tokens"]
        total["_generation_ms"] += call["call_ms"] - first


def _finish(total: dict[str, Any]) -> dict[str, Any]:
    total["tokens_per_second"] = _rate(total["output_tokens"], total["model_ms"])
    if total["streamed_calls"]:
        total["first_token_ms"] = round(total["_first_ms"] / total["streamed_calls"])
        total["generation_tokens_per_second"] = _rate(
            total["_generation_tokens"], total["_generation_ms"]
        )
    for key in ("_first_ms", "_generation_tokens", "_generation_ms"):
        del total[key]
    return total


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Tokens per second per agent, per ``provider:model`` and for the run.

    Each entry has ``output_tokens``, ``model_ms`` (time of the answering
    attempts), ``model_calls``, ``tokens_per_second``, ``streamed_calls``,
    ``first_token_ms`` (average wait for the first token of streamed calls),
    ``generation_tokens_per_second`` and ``estimated``. Rates are ``None``
    when there is too little time to measure.
    """
    agents: dict[str, dict[str, Any]] = {}
    models: dict[str, dict[str, Any]] = {}
    total = empty_speed()
    for event in events:
        if event.get("type") != "MODEL_CALL_FINISHED" or not event.get("agent_id"):
            continue
        data = event.get("data") or {}
        call = call_speed(data)
        _add(agents.setdefault(event["agent_id"], empty_speed()), call)
        _add(models.setdefault(data.get("model") or "unknown", empty_speed()), call)
        _add(total, call)
    return {
        "agents": {key: _finish(value) for key, value in agents.items()},
        "by_model": {key: _finish(value) for key, value in models.items()},
        "total": _finish(total),
    }
