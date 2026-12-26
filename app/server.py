from __future__ import annotations

import ipaddress
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from .agents import agent_tree
from .config import Settings
from .dashboard import DASHBOARD_HTML
from .openapi import OPENAPI
from .reports import report_filename, run_report
from .testcases import csv_filename, extract_test_cases, to_csv, to_records
from .sandbox import DockerSandbox
from .workflow import FINAL_STATUSES, RunNotResumable, WorkflowManager

def _docs_dir() -> Path:
    """docs/ of this repository, or the copy installed with the package."""
    here = Path(__file__).resolve().parent
    installed = here / "docs"
    return installed if installed.is_dir() else here.parent / "docs"


DOCS_DIR = _docs_dir()
LOCAL_HOSTNAMES = ("127.0.0.1", "localhost", "[::1]")
MAX_BODY_BYTES = 1_000_000


def is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def request_rejection(headers, method: str, port: int) -> str | None:
    """Return why a request must be refused, or None if it may proceed.

    The API has no authentication, so it must only answer the local
    dashboard. Checking Host defeats DNS rebinding; checking Origin and
    requiring JSON on POST stop other web pages from sending requests
    (a cross-site page cannot send application/json without a CORS
    preflight, which this server never approves).
    """
    allowed_hosts = {f"{name}:{port}" for name in LOCAL_HOSTNAMES}
    host = (headers.get("Host") or "").lower()
    if host not in allowed_hosts:
        return "Host header is not a local address"
    origin = headers.get("Origin")
    if origin is not None and origin.lower() not in {f"http://{h}" for h in allowed_hosts}:
        return "Cross-origin requests are not allowed"
    if method == "POST":
        content_type = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            return "POST requests must use Content-Type: application/json"
    return None


def make_handler(manager: WorkflowManager, settings: Settings):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"AgileAgentTeam/{__version__}"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            # Keep terminal output readable. Enable access logs later if needed.
            return

        def _send_json(self, payload, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_text(
            self, text: str, content_type: str, status: int = 200, headers: dict | None = None
        ) -> None:
            body = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _reject_if_unsafe(self, method: str) -> bool:
            reason = request_rejection(self.headers, method, settings.port)
            if reason:
                self._discard_body()
                self._send_json({"error": reason}, 403)
                return True
            return False

        def _discard_body(self) -> None:
            """Read and drop an unread request body before answering.

            Closing a socket with unread data makes Windows reset the
            connection, so the client may never see the error response.
            """
            self.close_connection = True
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return
            if 0 < length <= MAX_BODY_BYTES:
                self.rfile.read(length)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > MAX_BODY_BYTES:
                raise ValueError("request body is too large")
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8")) if raw else {}

        def do_GET(self) -> None:  # noqa: N802
            if self._reject_if_unsafe("GET"):
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)

            try:
                if path == "/":
                    self._send_text(DASHBOARD_HTML, "text/html; charset=utf-8")
                elif path == "/health":
                    self._send_json({"status": "ok", "version": __version__, **settings.public_dict()})
                elif path == "/api/agents":
                    self._send_json({"agents": agent_tree()})
                elif path == "/api/mcp":
                    self._send_json({"servers": manager.mcp.status() if manager.mcp else []})
                elif path == "/api/workflows":
                    self._send_json({"workflows": manager.workflow_list()})
                elif path == "/api/runs":
                    self._send_json({"runs": manager.list_runs()})
                elif path == "/openapi.json":
                    self._send_json(OPENAPI)
                elif path == "/docs":
                    links = "".join(
                        f'<li><a href="/docs/{p.name}">{p.name}</a></li>'
                        for p in sorted(DOCS_DIR.glob("*.md"))
                    )
                    self._send_text(
                        f"<!doctype html><meta charset=utf-8><title>Docs</title>"
                        f"<h1>Agile Agent Team docs</h1><ul>{links}</ul>"
                        f'<p><a href="/openapi.json">openapi.json</a></p>',
                        "text/html; charset=utf-8",
                    )
                elif path.startswith("/docs/"):
                    name = Path(path.removeprefix("/docs/")).name
                    doc = DOCS_DIR / name
                    if doc.is_file() and doc.suffix == ".md":
                        self._send_text(doc.read_text(encoding="utf-8"), "text/markdown; charset=utf-8")
                    else:
                        self._send_json({"error": "document not found"}, 404)
                elif match := re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)", path):
                    run = manager.get_run_detail(match.group(1))
                    self._send_json(run or {"error": "run not found"}, 200 if run else 404)
                elif match := re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)/report", path):
                    run = manager.store.get_run(match.group(1))
                    report = run_report(run, manager.workflows) if run else None
                    if report is None:
                        self._send_json(
                            {"error": "run not found" if not run else "run has no result yet"}, 404
                        )
                    else:
                        self._send_text(
                            report,
                            "text/markdown; charset=utf-8",
                            headers={
                                "Content-Disposition": f'inline; filename="{report_filename(run)}"'
                            },
                        )
                elif match := re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)/test-cases\.(csv|json)", path):
                    run = manager.store.get_run(match.group(1))
                    table = extract_test_cases(run.get("result") or "") if run else None
                    if table is None:
                        self._send_json(
                            {"error": "run not found" if not run else "run has no test case table"}, 404
                        )
                    elif match.group(2) == "json":
                        columns, rows = table
                        self._send_json({"columns": columns, "test_cases": to_records(columns, rows)})
                    else:
                        self._send_text(
                            to_csv(*table),
                            "text/csv; charset=utf-8",
                            headers={
                                "Content-Disposition": f'attachment; filename="{csv_filename(run)}"'
                            },
                        )
                elif match := re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)/events", path):
                    after_id = int((query.get("after_id") or ["0"])[0])
                    self._send_json(
                        {"events": manager.store.list_events(match.group(1), after_id=after_id)}
                    )
                elif match := re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)/stream", path):
                    self._stream_events(match.group(1))
                else:
                    self._send_json({"error": "not found"}, 404)
            except BrokenPipeError:
                return
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)

        def do_POST(self) -> None:  # noqa: N802
            if self._reject_if_unsafe("POST"):
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            try:
                body = self._read_json()
                if path == "/api/runs":
                    prior = body.get("prior")
                    if prior is not None and not isinstance(prior, str):
                        raise ValueError("prior must be text")
                    run = manager.create_run(
                        str(body.get("task", "")),
                        workflow=str(body.get("workflow") or "") or None,
                        target=str(body.get("target") or "") or None,
                        prior=prior,
                        continue_from=str(body.get("continue_from") or "") or None,
                    )
                    self._send_json(run, 201)
                elif match := re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)/approve", path):
                    answer = body.get("answer")
                    if answer is not None and not isinstance(answer, str):
                        raise ValueError("answer must be text")
                    approval = manager.decide_approval(
                        match.group(1),
                        str(body.get("approval_id", "")),
                        str(body.get("decision", "")),
                        answer=answer,
                    )
                    self._send_json(
                        approval or {"error": "pending approval not found for this run"},
                        200 if approval else 404,
                    )
                elif match := re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)/cancel", path):
                    run = manager.cancel_run(match.group(1))
                    self._send_json(run or {"error": "run not found"}, 200 if run else 404)
                elif match := re.fullmatch(r"/api/runs/([A-Za-z0-9_-]+)/resume", path):
                    restore = body.get("restore_workspace", False)
                    if not isinstance(restore, bool):
                        raise ValueError("restore_workspace must be true or false")
                    run = manager.resume_run(match.group(1), restore_workspace=restore)
                    self._send_json(run or {"error": "run not found"}, 200 if run else 404)
                else:
                    self._send_json({"error": "not found"}, 404)
            except RunNotResumable as exc:
                self._send_json({"error": str(exc)}, 409)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)

        def _stream_events(self, run_id: str) -> None:
            run = manager.store.get_run(run_id)
            if not run:
                self._send_json({"error": "run not found"}, 404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            last_id = 0
            while True:
                events = manager.store.list_events(run_id, after_id=last_id)
                for event in events:
                    last_id = event["id"]
                    payload = json.dumps(event, ensure_ascii=False)
                    self.wfile.write(f"event: {event['type']}\ndata: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                current = manager.store.get_run(run_id)
                if current and current["status"] in FINAL_STATUSES:
                    # One final drain in case events arrived after status change.
                    events = manager.store.list_events(run_id, after_id=last_id)
                    if not events:
                        break
                    continue
                time.sleep(0.5)

    return Handler


def sandbox_summary(settings: Settings) -> str:
    """One line on where run_command runs, with a warning if Docker is missing."""
    if settings.sandbox != "docker":
        return "on this computer, limited by the command policy (AGENT_SANDBOX=docker for a container)"
    reason = DockerSandbox(settings.workspace, settings.docker_config(), "check").unavailable_reason()
    network = "no network" if settings.sandbox_network == "none" else f"network {settings.sandbox_network}"
    if reason is None:
        return f"Docker sandbox, image {settings.sandbox_image}, {network}"
    if settings.sandbox_require:
        return f"WARNING: {reason}; run_command will fail (AGENT_SANDBOX_REQUIRE=1)"
    return f"WARNING: {reason}; commands will run on this computer with the command policy"


def serve(settings: Settings | None = None) -> None:
    settings = settings or Settings.from_env()
    if not is_loopback_host(settings.host):
        raise SystemExit(
            f"Refusing to listen on {settings.host!r}: the API has no authentication, "
            "so AGENT_HOST must be a loopback address such as 127.0.0.1."
        )
    settings.workspace.mkdir(parents=True, exist_ok=True)
    manager = WorkflowManager(settings)
    server = ThreadingHTTPServer((settings.host, settings.port), make_handler(manager, settings))
    print(f"Agile Agent Team {__version__}")
    print(f"Dashboard: http://{settings.host}:{settings.port}/")
    print(f"API docs:  http://{settings.host}:{settings.port}/docs")
    print(f"Provider:  {settings.provider_mode} / model={settings.model if settings.mock else settings.default_model()}")
    if settings.models:
        print(f"Models:    {', '.join(f'{a}={c.label()}' for a, c in settings.models.items())}")
    if manager.mcp:
        print(f"MCP:       {', '.join(s['name'] for s in manager.mcp.status())} (started on first use)")
    print(f"Workspace: {settings.workspace.resolve()}")
    print(f"Commands:  {sandbox_summary(settings)}")
    if manager.leftover_sandboxes_removed:
        print(f"Removed {manager.leftover_sandboxes_removed} sandbox container(s) left by a stopped server")
    if manager.interrupted_on_start:
        print(f"Interrupted runs found: {len(manager.interrupted_on_start)}")
        if settings.auto_resume:
            resumed = manager.resume_interrupted_runs()
            print(f"Resumed automatically: {', '.join(resumed) or 'none'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        manager.close()
