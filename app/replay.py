"""Record real model answers to a file and play them back later.

A recording ("cassette") is a JSON Lines file with one model answer per
line. Answers are matched to requests by agent and order: the third call of
the Developer gets the Developer's third recorded answer, whatever the other
agents did in between. Only answers are stored, never the prompts, so a
recording does not copy workspace files; each line keeps a fingerprint of
its request so a replay can tell when the prompts have changed since.

Used by the quality eval (app/evals.py) and by ``AGENT_RECORD`` /
``AGENT_REPLAY`` (app/config.py).
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .jsonfiles import read_json_text
from .provider import ChatResult, ProviderError

CASSETTE_VERSION = 1
_AGENT_TAG = re.compile(r"\[agent:([a-z0-9-]+)\]")
# Several RecordingProviders (one per model in AGENT_MODELS) may write the
# same file: they share its lock and per-agent counters.
_FILES: dict[str, tuple[threading.Lock, dict[str, int]]] = {}
_FILES_LOCK = threading.Lock()


def agent_of(messages: list[dict[str, Any]]) -> str:
    """The agent id from the ``[agent:<id>]`` tag of the system prompt."""
    system = next((m.get("content") or "" for m in messages if m.get("role") == "system"), "")
    match = _AGENT_TAG.search(system if isinstance(system, str) else "")
    return match.group(1) if match else "agent"


def request_fingerprint(messages: list[dict[str, Any]], tools: list[dict] | None) -> str:
    """Short hash of a request: its messages and the names of its tools."""
    names = sorted(t.get("function", {}).get("name", "") for t in tools or [])
    blob = json.dumps({"messages": messages, "tools": names}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _accepts_on_activity(provider) -> bool:
    try:
        return "on_activity" in inspect.signature(provider.chat).parameters
    except (TypeError, ValueError):
        return False


def _call(provider, messages, tools, on_activity) -> ChatResult:
    if on_activity is not None and _accepts_on_activity(provider):
        return provider.chat(messages, tools=tools, on_activity=on_activity)
    return provider.chat(messages, tools=tools)


class RecordingProvider:
    """Pass calls to ``inner`` and append every answer to ``path``.

    Failed calls are not recorded; the workflow retries them and the answer
    that finally arrives is. ``label`` (e.g. the model name) is stored on
    each line so a recording says what produced it.
    """

    def __init__(self, inner, path: Path | str, label: str | None = None):
        self.inner = inner
        self.path = Path(path)
        self.label = label
        self.path.parent.mkdir(parents=True, exist_ok=True)
        key = str(self.path.resolve())
        with _FILES_LOCK:
            if key not in _FILES:
                _FILES[key] = (threading.Lock(), _existing_counts(self.path))
            self._lock, self._seq = _FILES[key]

    def chat(self, messages, tools=None, on_activity=None) -> ChatResult:
        result = _call(self.inner, messages, tools, on_activity)
        agent = agent_of(messages)
        entry = {
            "v": CASSETTE_VERSION,
            "agent": agent,
            "fingerprint": request_fingerprint(messages, tools),
            "model": self.label,
            "content": result.content or "",
            "tool_calls": result.tool_calls,
            "usage": result.usage,
            "extra": getattr(result, "extra", None),
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with self._lock:
            entry["seq"] = self._seq.get(agent, 0)
            self._seq[agent] = entry["seq"] + 1
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return result


def _existing_counts(path: Path) -> dict[str, int]:
    """Answers per agent already in ``path``, so appending keeps ``seq`` going."""
    try:
        return {agent: len(entries) for agent, entries in load_cassette(path).items()}
    except (OSError, ValueError):
        return {}


def forget_recording(path: Path | str) -> None:
    """Drop the shared counters of ``path`` (after the file is deleted)."""
    with _FILES_LOCK:
        _FILES.pop(str(Path(path).resolve()), None)


def load_cassette(path: Path | str) -> dict[str, list[dict[str, Any]]]:
    """Recorded answers of ``path`` by agent, in the order they were recorded."""
    by_agent: dict[str, list[dict[str, Any]]] = {}
    for number, line in enumerate(read_json_text(path).splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{number}: not JSON: {exc}") from exc
        if not isinstance(entry, dict) or "agent" not in entry:
            raise ValueError(f"{path}:{number}: a recorded answer needs an 'agent'")
        if entry.get("v", CASSETTE_VERSION) > CASSETTE_VERSION:
            raise ValueError(f"{path}:{number}: made by a newer version (v{entry['v']})")
        by_agent.setdefault(entry["agent"], []).append(entry)
    return by_agent


class ReplayProvider:
    """Answer every call from a recording instead of a model.

    A call with no recorded answer left raises a ProviderError that is not
    retried, so the run fails and says why. ``drift`` lists the calls whose
    request differs from the recorded one: the answer is still used, but
    the prompts or tools changed after the recording was made.
    """

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._answers = load_cassette(self.path)
        self._next: dict[str, int] = {}
        self._lock = threading.Lock()
        self.drift: list[dict[str, Any]] = []
        self.calls = 0

    @property
    def models(self) -> list[str]:
        return sorted(
            {e["model"] for entries in self._answers.values() for e in entries if e.get("model")}
        )

    def unused(self) -> int:
        """Recorded answers no call asked for."""
        with self._lock:
            return sum(
                len(entries) - self._next.get(agent, 0) for agent, entries in self._answers.items()
            )

    def chat(self, messages, tools=None, on_activity=None) -> ChatResult:
        agent = agent_of(messages)
        with self._lock:
            index = self._next.get(agent, 0)
            entries = self._answers.get(agent, [])
            if index >= len(entries):
                raise ProviderError(
                    f"Recording {self.path.name} has no answer {index + 1} for {agent}",
                    retryable=False,
                )
            self._next[agent] = index + 1
            self.calls += 1
            entry = entries[index]
            fingerprint = request_fingerprint(messages, tools)
            if entry.get("fingerprint") and entry["fingerprint"] != fingerprint:
                self.drift.append({"agent": agent, "seq": index})
        content = entry.get("content") or ""
        if on_activity is not None:
            on_activity(len(content), False)
        return ChatResult(
            content=content,
            tool_calls=entry.get("tool_calls") or None,
            usage=entry.get("usage") or None,
            extra=entry.get("extra") or None,
        )
