"""MCP client: give agents tools from MCP servers, configured in a file.

``AGENT_MCP_CONFIG`` points to a JSON file in the shape many MCP clients use:

    {
      "mcpServers": {
        "github": {
          "command": "npx",
          "args": ["-y", "@modelcontextprotocol/server-github"],
          "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"},
          "agents": ["researcher", "analyzer"],
          "read_only": ["search_code", "get_file_contents"]
        },
        "docs": {"url": "https://mcp.example.com/mcp", "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"}}
      }
    }

A server is started with ``command`` (stdio) or reached at ``url``
(Streamable HTTP). Its tools appear to the model as
``mcp__<server>__<tool>``. Every MCP tool asks for approval unless it is
listed in ``read_only``: what a tool does is only what its server says, so
only the user's own config can mark it safe. Read-only workflows get only
the ``read_only`` tools.

Other keys: ``agents`` (agent ids or ``"*"``, the default), ``tools`` (only
these tools), ``cwd`` (default: the workspace), ``timeout_seconds`` (60),
``enabled`` (true), ``allow_unsandboxed`` (see AGENT_SANDBOX_REQUIRE).
``${VAR}`` in ``env`` and ``headers`` is read from the server's environment,
so secrets need not be written in the file. A stdio server gets the
environment run_command gets (variables that look like secrets removed),
plus its ``env``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .jsonfiles import read_json_text

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "agent-team-framework", "version": "0.2"}
TOOL_PREFIX = "mcp__"
MAX_OUTPUT_CHARS = 20000
# A server that failed to start is tried again after this many seconds.
RETRY_AFTER_SECONDS = 60.0
_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class McpError(RuntimeError):
    pass


@dataclass(frozen=True)
class McpServerConfig:
    name: str
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    agents: tuple[str, ...] = ("*",)
    read_only: tuple[str, ...] = ()
    tools: tuple[str, ...] | None = None
    timeout_seconds: float = 60.0
    enabled: bool = True
    allow_unsandboxed: bool = False

    @property
    def transport(self) -> str:
        return "http" if self.url else "stdio"

    def serves(self, agent_id: str) -> bool:
        return "*" in self.agents or agent_id in self.agents


def _strings(value: Any, what: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{what} must be a list of strings")
    return tuple(value)


def _mapping(value: Any, what: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise ValueError(f"{what} must be an object of strings")
    return {str(k): v for k, v in value.items()}


def load_config(path: Path | str, known_agents=None) -> list[McpServerConfig]:
    """Read AGENT_MCP_CONFIG. Raises ValueError with the problem."""
    path = Path(path)
    try:
        data = json.loads(read_json_text(path))
    except OSError as exc:
        raise ValueError(f"AGENT_MCP_CONFIG: cannot read {path}: {exc}") from exc
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            raise ValueError(f"AGENT_MCP_CONFIG: {path} is not JSON: {exc}") from exc
        raise ValueError(f"AGENT_MCP_CONFIG: {exc}") from exc
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise ValueError("AGENT_MCP_CONFIG: the file needs an object 'mcpServers'")
    result = []
    for name, raw in servers.items():
        where = f"AGENT_MCP_CONFIG server {name!r}"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name):
            raise ValueError(f"{where}: use 1-32 letters, digits, '_' or '-' in the name")
        if not isinstance(raw, dict):
            raise ValueError(f"{where}: must be an object")
        command, url = raw.get("command") or "", raw.get("url") or ""
        if bool(command) == bool(url):
            raise ValueError(f"{where}: give either 'command' or 'url'")
        if url and not re.match(r"^https?://", url):
            raise ValueError(f"{where}: 'url' must start with http:// or https://")
        agents = _strings(raw.get("agents", ["*"]), f"{where}: 'agents'")
        unknown = [a for a in agents if a != "*" and known_agents is not None and a not in known_agents]
        if unknown:
            raise ValueError(f"{where}: unknown agents {', '.join(unknown)}")
        tools = raw.get("tools")
        result.append(
            McpServerConfig(
                name=name,
                command=str(command),
                args=_strings(raw.get("args"), f"{where}: 'args'"),
                env=_mapping(raw.get("env"), f"{where}: 'env'"),
                url=str(url),
                headers=_mapping(raw.get("headers"), f"{where}: 'headers'"),
                cwd=str(raw.get("cwd") or ""),
                agents=agents,
                read_only=_strings(raw.get("read_only"), f"{where}: 'read_only'"),
                tools=_strings(tools, f"{where}: 'tools'") if tools is not None else None,
                timeout_seconds=float(raw.get("timeout_seconds") or 60),
                enabled=bool(raw.get("enabled", True)),
                allow_unsandboxed=bool(raw.get("allow_unsandboxed", False)),
            )
        )
    return result


def expand(value: str, env=os.environ) -> str:
    """Replace ${VAR} with the variable's value (empty if unset)."""
    return _ENV_REF.sub(lambda m: env.get(m.group(1), ""), value)


def tool_name(server: str, tool: str) -> str:
    """The name the model sees: mcp__<server>__<tool>, at most 64 characters."""
    name = f"{TOOL_PREFIX}{server}__{_NAME_CHARS.sub('_', tool)}"
    if len(name) > 64:
        digest = hashlib.sha256(tool.encode("utf-8")).hexdigest()[:8]
        name = name[:55] + "_" + digest
    return name


def result_text(result: dict[str, Any]) -> str:
    """Text of a tools/call result, for the model."""
    parts = []
    for item in result.get("content") or []:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "resource":
            resource = item.get("resource") or {}
            parts.append(str(resource.get("text") or f"[resource {resource.get('uri', '')}]"))
        elif kind == "resource_link":
            parts.append(f"[resource link {item.get('uri', '')}]")
        elif kind:
            parts.append(f"[{kind} content omitted]")
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n".join(parts) or "(no output)"
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + f"\n[output cut at {MAX_OUTPUT_CHARS} characters]"
    if result.get("isError"):
        text = "MCP tool error: " + text
    return text


# ---------------------------------------------------------------- transports


class StdioClient:
    """JSON-RPC over a child process's stdin/stdout, one message per line."""

    def __init__(self, config: McpServerConfig, workspace: Path, base_env: dict[str, str]):
        self.config = config
        program = shutil.which(config.command) or config.command
        env = dict(base_env)
        env.update({k: expand(v) for k, v in config.env.items()})
        cwd = Path(config.cwd) if config.cwd else workspace
        self.stderr_tail: deque[str] = deque(maxlen=20)
        self._pending: dict[int, dict[str, Any]] = {}
        self._events: dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._next_id = 0
        try:
            self.process = subprocess.Popen(
                [program, *config.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(cwd),
                env=env,
            )
        except OSError as exc:
            raise McpError(f"cannot start {config.command!r}: {exc}") from exc
        threading.Thread(target=self._read, daemon=True, name=f"mcp-{config.name}-out").start()
        threading.Thread(target=self._drain, daemon=True, name=f"mcp-{config.name}-err").start()

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    def _drain(self) -> None:
        for raw in self.process.stderr:  # type: ignore[union-attr]
            self.stderr_tail.append(raw.decode("utf-8", errors="replace").rstrip())

    def _read(self) -> None:
        for raw in self.process.stdout:  # type: ignore[union-attr]
            try:
                message = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue  # logging written to stdout by mistake
            if not isinstance(message, dict):
                continue
            if "method" in message and "id" in message:
                self._answer_server_request(message)
            elif "id" in message:
                with self._lock:
                    event = self._events.get(message["id"])
                    if event is not None:
                        self._pending[message["id"]] = message
                        event.set()
        with self._lock:
            for event in self._events.values():
                event.set()

    def _answer_server_request(self, message: dict[str, Any]) -> None:
        if message.get("method") == "ping":
            self._send({"jsonrpc": "2.0", "id": message["id"], "result": {}})
        else:
            self._send({
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32601, "message": "Method not supported by this client"},
            })

    def _send(self, message: dict[str, Any]) -> None:
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                self.process.stdin.write(data)  # type: ignore[union-attr]
                self.process.stdin.flush()  # type: ignore[union-attr]
            except (OSError, ValueError) as exc:
                raise McpError(f"server {self.config.name} closed its input: {exc}") from exc

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)

    def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            event = threading.Event()
            self._events[request_id] = event
        try:
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            if not event.wait(timeout):
                raise McpError(f"{self.config.name}: no answer to {method} within {timeout:.0f}s")
            with self._lock:
                message = self._pending.pop(request_id, None)
            if message is None:
                tail = " | ".join(list(self.stderr_tail)[-3:])
                raise McpError(f"{self.config.name} stopped" + (f": {tail}" if tail else ""))
            if "error" in message:
                error = message["error"] or {}
                raise McpError(f"{self.config.name}: {error.get('message', error)}")
            return message.get("result") or {}
        finally:
            with self._lock:
                self._events.pop(request_id, None)

    def close(self) -> None:
        try:
            if self.process.stdin:
                self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.terminate()
            self.process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for stream in (self.process.stdout, self.process.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass


class HttpClient:
    """JSON-RPC over Streamable HTTP: one POST per message, the answer as JSON
    or as Server-Sent Events."""

    def __init__(self, config: McpServerConfig):
        self.config = config
        self.session_id: str | None = None
        self._next_id = 0
        self._lock = threading.Lock()
        self.alive = True
        self.stderr_tail: deque[str] = deque(maxlen=1)

    def _post(self, message: dict[str, Any], timeout: float):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        headers.update({k: expand(v) for k, v in self.config.headers.items()})
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = urllib.request.Request(
            self.config.url,
            data=json.dumps(message).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:500]
            raise McpError(f"{self.config.name}: HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise McpError(f"{self.config.name}: cannot reach {self.config.url}: {exc}") from exc

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        with self._post(message, self.config.timeout_seconds) as response:
            response.read()

    def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        with self._post(message, timeout) as response:
            session = response.headers.get("Mcp-Session-Id")
            if session:
                self.session_id = session
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in content_type:
                answer = self._from_stream(response, request_id)
            else:
                try:
                    answer = json.loads(response.read().decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise McpError(f"{self.config.name}: answer is not JSON") from exc
        if isinstance(answer, list):
            answer = next((m for m in answer if isinstance(m, dict) and m.get("id") == request_id), None)
        if not isinstance(answer, dict):
            raise McpError(f"{self.config.name}: no answer to {method}")
        if "error" in answer:
            error = answer["error"] or {}
            raise McpError(f"{self.config.name}: {error.get('message', error)}")
        return answer.get("result") or {}

    def _from_stream(self, response, request_id: int):
        data: list[str] = []
        for raw in response:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
                continue
            if line or not data:
                continue
            try:
                message = json.loads("\n".join(data))
            except json.JSONDecodeError:
                message = None
            data = []
            if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
                return message
        return None

    def close(self) -> None:
        self.alive = False


# ---------------------------------------------------------------- manager


@dataclass(frozen=True)
class McpTool:
    name: str  # as the model sees it
    server: str
    tool: str  # as the server knows it
    description: str
    input_schema: dict[str, Any]
    needs_approval: bool

    def schema(self) -> dict[str, Any]:
        schema = self.input_schema if isinstance(self.input_schema, dict) else {}
        if schema.get("type") != "object":
            schema = {"type": "object", "properties": {}}
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": f"[MCP server {self.server}] {self.description}".strip()[:1024],
                "parameters": schema,
            },
        }


class _Server:
    def __init__(self, config: McpServerConfig):
        self.config = config
        self.client = None
        self.tools: list[McpTool] = []
        self.error: str | None = None
        self.failed_at: float | None = None
        self.started_at: float | None = None
        self.lock = threading.Lock()


class McpManager:
    """Starts the configured servers on first use and runs their tools.

    One manager per WorkflowManager; servers live as long as the process (or
    until ``close``). A server that fails to start is reported and skipped,
    and tried again on the next run.
    """

    def __init__(
        self,
        configs: list[McpServerConfig],
        workspace: Path,
        base_env: Callable[[], dict[str, str]],
    ):
        self.workspace = Path(workspace).resolve()
        self._base_env = base_env
        self._servers = {c.name: _Server(c) for c in configs if c.enabled}

    def __bool__(self) -> bool:
        return bool(self._servers)

    def _start(self, server: _Server) -> None:
        config = server.config
        if config.transport == "http":
            client = HttpClient(config)
        else:
            client = StdioClient(config, self.workspace, self._base_env())
        try:
            client.request(
                "initialize",
                {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
                config.timeout_seconds,
            )
            client.notify("notifications/initialized")
            tools: list[McpTool] = []
            cursor = None
            for _page in range(50):
                result = client.request(
                    "tools/list", {"cursor": cursor} if cursor else {}, config.timeout_seconds
                )
                for item in result.get("tools") or []:
                    name = item.get("name") if isinstance(item, dict) else None
                    if not name or (config.tools is not None and name not in config.tools):
                        continue
                    tools.append(
                        McpTool(
                            name=tool_name(config.name, name),
                            server=config.name,
                            tool=name,
                            description=str(item.get("description") or ""),
                            input_schema=item.get("inputSchema") or {},
                            needs_approval=name not in config.read_only,
                        )
                    )
                cursor = result.get("nextCursor")
                if not cursor:
                    break
        except Exception:
            client.close()
            raise
        server.client = client
        server.tools = tools
        server.error = None
        server.failed_at = None
        server.started_at = time.time()

    def _ensure(self, server: _Server, on_event=None) -> bool:
        with server.lock:
            if server.client is not None and server.client.alive:
                return True
            if server.client is not None:
                server.client.close()
                server.client = None
            if server.failed_at and time.monotonic() - server.failed_at < RETRY_AFTER_SECONDS:
                # Failed a moment ago: do not make every step wait for it.
                return False
            try:
                self._start(server)
            except Exception as exc:
                server.failed_at = time.monotonic()
                server.error = str(exc)[:1000]
                if on_event:
                    on_event(
                        "MCP_SERVER_FAILED",
                        f"MCP server {server.config.name} is not available: {server.error}",
                        {"server": server.config.name, "error": server.error},
                    )
                return False
            if on_event:
                on_event(
                    "MCP_SERVER_STARTED",
                    f"MCP server {server.config.name} started with {len(server.tools)} tools",
                    {
                        "server": server.config.name,
                        "transport": server.config.transport,
                        "tools": [t.tool for t in server.tools],
                    },
                )
            return True

    def tools_for(self, agent_id: str, *, read_only: bool, on_event=None) -> list[McpTool]:
        """Tools the agent may use in this step; starts servers when needed."""
        tools: list[McpTool] = []
        for server in self._servers.values():
            if not server.config.serves(agent_id):
                continue
            if not self._ensure(server, on_event):
                continue
            tools.extend(t for t in server.tools if not (read_only and t.needs_approval))
        return tools

    def server_config(self, name: str) -> McpServerConfig:
        return self._servers[name].config

    def call(self, tool: McpTool, arguments: dict[str, Any]) -> str:
        server = self._servers[tool.server]
        if not self._ensure(server):
            raise McpError(f"MCP server {tool.server} is not available: {server.error}")
        try:
            result = server.client.request(  # type: ignore[union-attr]
                "tools/call",
                {"name": tool.tool, "arguments": arguments},
                server.config.timeout_seconds,
            )
        except McpError:
            raise
        return result_text(result)

    def status(self) -> list[dict[str, Any]]:
        out = []
        for server in self._servers.values():
            config = server.config
            running = server.client is not None and server.client.alive
            out.append(
                {
                    "name": config.name,
                    "transport": config.transport,
                    "state": "running" if running else "failed" if server.error else "not_started",
                    "error": server.error,
                    "agents": list(config.agents),
                    "tools": [
                        {"name": t.name, "tool": t.tool, "needs_approval": t.needs_approval}
                        for t in server.tools
                    ],
                }
            )
        return out

    def close(self) -> None:
        for server in self._servers.values():
            with server.lock:
                if server.client is not None:
                    server.client.close()
                    server.client = None
