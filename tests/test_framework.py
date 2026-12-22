import http.client
import json
import os
import shutil
import socket
import threading
from http.server import ThreadingHTTPServer
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.agents import AGENT_BY_ID, agent_tree
from app.config import Settings
from app.server import is_loopback_host, make_handler
from app.store import Store
from app import usage as token_usage
from app.tools import APPROVAL_REQUIRED, TOOL_SCHEMAS, ToolError, ToolExecutor
from app.workflow import WorkflowManager
from app.workflows import WORKFLOWS, effective_tools

HAS_GIT = shutil.which("git") is not None


def make_git_repo(root: Path) -> None:
    """Create a repo with two commits; the second changes greet.py."""
    root.mkdir(parents=True, exist_ok=True)
    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (root / "greet.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "first")
    (root / "greet.py").write_text("def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")
    git("commit", "-q", "-am", "greet takes a name")


def wait_for_run(manager, run_id, approve=True, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        detail = manager.get_run_detail(run_id)
        pending = [a for a in detail["approvals"] if a["status"] == "pending"]
        if pending and approve:
            manager.decide_approval(run_id, pending[0]["id"], "approved")
        if detail["status"] in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.05)
    return manager.get_run_detail(run_id)


class AgentRegistryTests(unittest.TestCase):
    def test_team_structure(self):
        tree = agent_tree()
        self.assertEqual([node["id"] for node in tree], ["po", "architect", "developer", "tester", "qa"])
        by_id = {node["id"]: node for node in tree}
        self.assertEqual([a["id"] for a in by_id["po"]["subagents"]], ["scrum-master"])
        self.assertEqual([a["id"] for a in by_id["architect"]["subagents"]], ["tech-lead"])
        self.assertEqual(
            [a["id"] for a in by_id["developer"]["subagents"]],
            ["researcher", "analyzer", "investigator"],
        )
        self.assertEqual(
            [a["id"] for a in by_id["tester"]["subagents"]],
            ["unit-test", "integration-test", "system-test"],
        )
        self.assertEqual(len(AGENT_BY_ID), 13)


class ToolTests(unittest.TestCase):
    def test_path_traversal_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(Path(tmp), approval_callback=lambda *_: True)
            with self.assertRaises(ToolError):
                executor.execute("developer", "read_file", {"path": "../secret.txt"})

    def test_write_requires_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(Path(tmp), approval_callback=lambda *_: False)
            result = executor.execute(
                "developer", "write_file", {"path": "x.txt", "content": "hello"}
            )
            self.assertIn("rejected", result)
            self.assertFalse((Path(tmp) / "x.txt").exists())


class SecurityTests(unittest.TestCase):
    def test_search_and_list_skip_symlinks_out_of_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "outside").mkdir()
            (root / "outside" / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
            workspace = root / "ws"
            workspace.mkdir()
            (workspace / "ok.txt").write_text("TOP-SECRET is fine here", encoding="utf-8")
            try:
                os.symlink(root / "outside" / "secret.txt", workspace / "link.txt")
            except (OSError, NotImplementedError):
                self.skipTest("cannot create symlinks here")
            executor = ToolExecutor(workspace, approval_callback=lambda *_: True)
            hits = executor.execute("analyzer", "search_text", {"query": "TOP-SECRET"})
            self.assertIn("ok.txt", hits)
            self.assertNotIn("link.txt", hits)
            listing = executor.execute("analyzer", "list_files", {})
            self.assertNotIn("link.txt", listing)
            with self.assertRaises(ToolError):
                executor.execute("analyzer", "read_file", {"path": "link.txt"})

    def test_write_into_git_dir_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(Path(tmp), approval_callback=lambda *_: True)
            for path in (".git/hooks/pre-commit", ".GIT/config", "sub/.git/hooks/x"):
                with self.assertRaises(ToolError, msg=path):
                    executor.execute("developer", "write_file", {"path": path, "content": "x"})
            self.assertFalse((Path(tmp) / ".git").exists())
            executor.execute("developer", "write_file", {"path": "notes.git.md", "content": "ok"})

    def test_only_loopback_hosts_are_allowed(self):
        for host in ("127.0.0.1", "localhost", "::1"):
            self.assertTrue(is_loopback_host(host), host)
        for host in ("0.0.0.0", "192.168.1.10", "example.com", ""):
            self.assertFalse(is_loopback_host(host), host)


class ServerTests(unittest.TestCase):
    """The API must refuse requests that a web page or DNS rebinding can send."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        settings = Settings(
            mock=True,
            port=self.port,
            workspace=root / "workspace",
            database=root / "data" / "test.db",
        )
        self.manager = WorkflowManager(settings)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", self.port), make_handler(self.manager, settings)
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = {"Host": f"127.0.0.1:{self.port}"}
        all_headers.update(headers or {})
        conn.request(method, path, body=body, headers=all_headers)
        response = conn.getresponse()
        data = json.loads(response.read() or b"{}")
        conn.close()
        return response.status, data

    def test_local_dashboard_requests_work(self):
        status, _ = self.request("GET", "/api/workflows")
        self.assertEqual(status, 200)
        status, run = self.request(
            "POST", "/api/runs", json.dumps({"task": "t"}),
            {"Content-Type": "application/json", "Origin": f"http://localhost:{self.port}",
             "Host": f"localhost:{self.port}"},
        )
        self.assertEqual(status, 201, run)
        # Let the run thread finish before tearDown deletes the temp folder:
        # on Windows a SQLite file that is still open cannot be removed.
        self.assertEqual(wait_for_run(self.manager, run["id"])["status"], "completed")
        for thread in threading.enumerate():
            if thread.name == f"agent-run-{run['id']}":
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())

    def test_foreign_host_is_refused(self):
        # DNS rebinding: the browser sends the attacker's host name.
        status, _ = self.request("GET", "/api/runs", headers={"Host": f"evil.example:{self.port}"})
        self.assertEqual(status, 403)

    def test_cross_origin_post_is_refused(self):
        status, _ = self.request(
            "POST", "/api/runs", json.dumps({"task": "t"}),
            {"Content-Type": "application/json", "Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.manager.list_runs(), [])

    def test_non_json_post_is_refused(self):
        # A plain HTML form or no-cors fetch can only send these types.
        for content_type in ("text/plain", "application/x-www-form-urlencoded", None):
            headers = {"Content-Type": content_type} if content_type else {}
            status, _ = self.request("POST", "/api/runs", json.dumps({"task": "t"}), headers)
            self.assertEqual(status, 403, content_type)
        self.assertEqual(self.manager.list_runs(), [])


class WorkflowRegistryTests(unittest.TestCase):
    def test_workflows_are_consistent(self):
        self.assertEqual(set(WORKFLOWS), {"feature", "bugfix", "code-review"})
        for workflow in WORKFLOWS.values():
            self.assertIn(workflow.result_agent, workflow.agent_ids, workflow.id)
            for step in workflow.steps:
                self.assertIn(step.agent_id, AGENT_BY_ID, workflow.id)
                for tool in step.tools or ():
                    self.assertIn(tool, TOOL_SCHEMAS, workflow.id)

    def test_feature_runs_whole_team(self):
        self.assertEqual(len(WORKFLOWS["feature"].steps), len(AGENT_BY_ID))

    def test_code_review_is_read_only_and_skips_build_agents(self):
        review = WORKFLOWS["code-review"]
        self.assertTrue(review.read_only)
        self.assertTrue(review.requires_target)
        for agent_id in ("developer", "unit-test", "integration-test", "system-test"):
            self.assertNotIn(agent_id, review.agent_ids)
        for step in review.steps:
            tools = effective_tools(review, step, AGENT_BY_ID[step.agent_id])
            self.assertFalse(set(tools) & APPROVAL_REQUIRED, step.agent_id)
            self.assertIn("git_diff", tools)


@unittest.skipUnless(HAS_GIT, "git is not installed")
class GitToolTests(unittest.TestCase):
    def test_git_diff_shows_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            make_git_repo(repo)
            executor = ToolExecutor(repo, approval_callback=lambda *_: False)
            diff = executor.execute("analyzer", "git_diff", {"target": "HEAD~1..HEAD"})
            self.assertIn("greet.py", diff)
            self.assertIn("+def greet(name):", diff)
            log = executor.execute("researcher", "git_log", {"path": "greet.py"})
            self.assertIn("greet takes a name", log)
            old = executor.execute("researcher", "git_show", {"ref": "HEAD~1", "path": "greet.py"})
            self.assertIn("return 'hi'", old)

    def test_option_injection_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            make_git_repo(repo)
            executor = ToolExecutor(repo, approval_callback=lambda *_: False)
            for bad in ("--output=/tmp/x", "-p", "HEAD; rm -rf .", "main dev"):
                with self.assertRaises(ToolError, msg=bad):
                    executor.execute("analyzer", "git_diff", {"target": bad})
            with self.assertRaises(ToolError):
                executor.execute("analyzer", "git_diff", {"target": "HEAD", "path": "../x"})

    def test_workspace_inside_parent_repo_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            make_git_repo(repo)
            executor = ToolExecutor(repo / "sub", approval_callback=lambda *_: False)
            with self.assertRaises(ToolError):
                executor.execute("analyzer", "git_log", {})


class StoreTests(unittest.TestCase):
    def test_old_database_gets_workflow_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "old.db"
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE runs (id TEXT PRIMARY KEY, task TEXT NOT NULL, status TEXT NOT NULL, "
                "result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO runs VALUES ('old', 't', 'completed', NULL, NULL, 'x', 'x')"
            )
            conn.commit()
            conn.close()
            store = Store(db)
            self.assertEqual(store.get_run("old")["workflow"], "feature")
            run = store.create_run("review", "code-review", "main...dev")
            self.assertEqual(run["workflow"], "code-review")
            self.assertEqual(run["target"], "main...dev")

    def test_connections_are_closed(self):
        # An open connection keeps the database file locked on Windows, which
        # breaks temp directory cleanup (WinError 32).
        with tempfile.TemporaryDirectory() as tmp:
            opened: list[sqlite3.Connection] = []
            real_connect = sqlite3.connect

            def tracking_connect(*args, **kwargs):
                conn = real_connect(*args, **kwargs)
                opened.append(conn)
                return conn

            with mock.patch("app.store.sqlite3.connect", side_effect=tracking_connect):
                store = Store(Path(tmp) / "test.db")
                run = store.create_run("task")
                store.update_run(run["id"], status="running")
                store.list_runs()
                store.add_event(run["id"], "RUN_STARTED", "started")
                store.list_events(run["id"])
                approval = store.create_approval(run["id"], "developer", "write_file", {})
                store.decide_approval(run["id"], approval["id"], "approved")
                store.list_approvals(run["id"])

            self.assertGreater(len(opened), 0)
            for conn in opened:
                with self.assertRaises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")


class WorkflowTests(unittest.TestCase):
    def test_mock_workflow_completes_after_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = Settings(
                mock=True,
                workspace=root / "workspace",
                database=root / "data" / "test.db",
                approval_timeout_seconds=10,
            )
            manager = WorkflowManager(settings)
            run = manager.create_run("Create a demo output")
            run_id = run["id"]

            deadline = time.time() + 10
            while time.time() < deadline:
                detail = manager.get_run_detail(run_id)
                pending = [a for a in detail["approvals"] if a["status"] == "pending"]
                if pending:
                    manager.decide_approval(run_id, pending[0]["id"], "approved")
                if detail["status"] in {"completed", "failed", "cancelled"}:
                    break
                time.sleep(0.05)

            detail = manager.get_run_detail(run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertTrue((root / "workspace" / "AGENT_DEMO_OUTPUT.md").exists())
            event_types = {event["type"] for event in detail["events"]}
            self.assertIn("RUN_STARTED", event_types)
            self.assertIn("APPROVAL_REQUESTED", event_types)
            self.assertIn("RUN_FINISHED", event_types)
            self.assertEqual(detail["workflow"], "feature")
            self.assertNotIn("skipped", detail["agent_status"].values())

    def _settings(self, root: Path, workspace: Path) -> Settings:
        return Settings(
            mock=True,
            workspace=workspace,
            database=root / "data" / "test.db",
            approval_timeout_seconds=10,
        )

    def test_approval_with_wrong_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = WorkflowManager(self._settings(root, root / "workspace"))
            first = manager.create_run("first")["id"]
            second = manager.create_run("second")["id"]
            deadline = time.time() + 10
            pending = []
            while time.time() < deadline and not pending:
                pending = [
                    a for a in manager.get_run_detail(second)["approvals"] if a["status"] == "pending"
                ]
                time.sleep(0.05)
            self.assertTrue(pending)
            self.assertIsNone(manager.decide_approval(first, pending[0]["id"], "rejected"))
            approvals = manager.get_run_detail(second)["approvals"]
            self.assertEqual(approvals[0]["status"], "pending")
            # The right run can still decide it, but only once.
            self.assertIsNotNone(manager.decide_approval(second, pending[0]["id"], "approved"))
            self.assertIsNone(manager.decide_approval(second, pending[0]["id"], "rejected"))
            self.assertEqual(wait_for_run(manager, second)["status"], "completed")
            wait_for_run(manager, first)

    def test_create_run_validates_workflow_and_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = WorkflowManager(self._settings(root, root / "workspace"))
            with self.assertRaises(ValueError):
                manager.create_run("x", workflow="nope")
            with self.assertRaises(ValueError):
                manager.create_run("x", workflow="code-review")
            with self.assertRaises(ValueError):
                manager.create_run("x", workflow="code-review", target="--output=x")
            # The workspace is not a git repository.
            with self.assertRaises(ValueError):
                manager.create_run("x", workflow="code-review", target="HEAD")

    def test_mock_bugfix_runs_only_its_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = WorkflowManager(self._settings(root, root / "workspace"))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            started = [e["agent_id"] for e in detail["events"] if e["type"] == "AGENT_STARTED"]
            self.assertEqual(started, ["investigator", "analyzer", "developer", "unit-test", "qa"])
            self.assertEqual(detail["agent_status"]["po"], "skipped")

    @unittest.skipUnless(HAS_GIT, "git is not installed")
    def test_mock_code_review_reads_diff_without_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            make_git_repo(repo)
            manager = WorkflowManager(self._settings(root, repo))
            run = manager.create_run(
                "Review the greet change", workflow="code-review", target="HEAD~1..HEAD"
            )
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["approvals"], [])
            self.assertEqual(detail["target"], "HEAD~1..HEAD")
            for agent_id in ("developer", "unit-test", "po"):
                self.assertEqual(detail["agent_status"][agent_id], "skipped")
            self.assertEqual(detail["agent_status"]["analyzer"], "done")
            diffs = [
                e for e in detail["events"]
                if e["type"] == "TOOL_CALL_FINISHED" and e["data"]["tool"] == "git_diff"
            ]
            self.assertEqual(len(diffs), 1)
            self.assertIn("greet.py", diffs[0]["data"]["output"])
            self.assertIn("qa output", detail["result"])

    @unittest.skipUnless(HAS_GIT, "git is not installed")
    def test_ungranted_tool_call_is_refused(self):
        from app.provider import ChatResult

        class WriteAnywayProvider:
            """Asks for write_file once, although code-review never grants it."""

            def chat(self, messages, tools=None):
                if any(m.get("role") == "tool" for m in messages):
                    return ChatResult(content="done")
                call = {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": '{"path": "hacked.txt", "content": "x"}',
                    },
                }
                return ChatResult(content="", tool_calls=[call])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            make_git_repo(repo)
            manager = WorkflowManager(self._settings(root, repo))
            manager.provider = WriteAnywayProvider()
            run = manager.create_run("Review", workflow="code-review", target="HEAD")
            detail = wait_for_run(manager, run["id"], approve=True)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["approvals"], [])
            self.assertFalse((repo / "hacked.txt").exists())
            errors = [e for e in detail["events"] if e["type"] == "TOOL_CALL_ERROR"]
            self.assertEqual(len(errors), 5)
            self.assertIn("not available", errors[0]["data"]["output"])


class TokenUsageTests(unittest.TestCase):
    def test_usage_is_read_from_openai_response(self):
        raw = {"usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}}
        self.assertEqual(
            token_usage.usage_from_response(raw),
            {"input_tokens": 120, "output_tokens": 30, "estimated": False},
        )
        other = {"usage": {"input_tokens": 7, "output_tokens": 3}}
        self.assertEqual(token_usage.usage_from_response(other)["input_tokens"], 7)
        self.assertIsNone(token_usage.usage_from_response({"choices": []}))
        self.assertIsNone(token_usage.usage_from_response({"usage": {"prompt_tokens": "x"}}))
        self.assertIsNone(token_usage.usage_from_response(None))

    def test_estimate_is_marked_estimated(self):
        self.assertEqual(token_usage.estimate_tokens(""), 0)
        self.assertEqual(token_usage.estimate_tokens("abcde"), 2)
        call = token_usage.estimate_call_usage(
            [{"role": "user", "content": "x" * 400}], None, "y" * 40, None
        )
        self.assertTrue(call["estimated"])
        self.assertGreaterEqual(call["input_tokens"], 100)
        self.assertEqual(call["output_tokens"], 10)

    def test_summary_prefers_live_counts_and_adds_up(self):
        events = [
            {"type": "AGENT_FINISHED", "agent_id": "po",
             "data": {"usage": {"input_tokens": 10, "output_tokens": 5, "model_calls": 1}}},
            {"type": "AGENT_FINISHED", "agent_id": "qa",
             "data": {"usage": {"input_tokens": 1, "output_tokens": 1, "model_calls": 1}}},
            {"type": "RUN_STARTED", "agent_id": None, "data": {}},
        ]
        live = {"qa": {"input_tokens": 20, "output_tokens": 4, "model_calls": 2, "estimated": True}}
        summary = token_usage.summarize(events, live)
        self.assertEqual(summary["agents"]["po"]["total_tokens"], 15)
        self.assertEqual(summary["agents"]["qa"]["input_tokens"], 20)
        self.assertEqual(summary["total"]["input_tokens"], 30)
        self.assertEqual(summary["total"]["output_tokens"], 9)
        self.assertEqual(summary["total"]["total_tokens"], 39)
        self.assertEqual(summary["total"]["model_calls"], 3)
        self.assertTrue(summary["total"]["estimated"])

    def test_openai_provider_returns_usage(self):
        from app.provider import OpenAICompatibleProvider

        body = json.dumps({
            "choices": [{"message": {"content": "hello"}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 2},
        }).encode("utf-8")

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return body

        settings = Settings(mock=False, base_url="http://127.0.0.1:1/v1", api_key="k")
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse()):
            result = OpenAICompatibleProvider(settings).chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result.content, "hello")
        self.assertEqual(result.usage, {"input_tokens": 11, "output_tokens": 2, "estimated": False})


class WorkflowTokenUsageTests(unittest.TestCase):
    def _manager(self, root: Path) -> WorkflowManager:
        return WorkflowManager(Settings(
            mock=True,
            workspace=root / "workspace",
            database=root / "data" / "test.db",
            approval_timeout_seconds=10,
        ))

    def test_mock_run_records_estimated_tokens_per_agent_and_total(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            usage = detail["token_usage"]
            started = [e["agent_id"] for e in detail["events"] if e["type"] == "AGENT_STARTED"]
            self.assertEqual(sorted(usage["agents"]), sorted(started))
            for agent_usage in usage["agents"].values():
                self.assertGreater(agent_usage["input_tokens"], 0)
                self.assertGreater(agent_usage["output_tokens"], 0)
                self.assertTrue(agent_usage["estimated"])
            total = usage["total"]
            self.assertTrue(total["estimated"])
            self.assertEqual(
                total["input_tokens"],
                sum(u["input_tokens"] for u in usage["agents"].values()),
            )
            self.assertEqual(total["total_tokens"], total["input_tokens"] + total["output_tokens"])
            # The developer's tool loop makes two model calls.
            self.assertEqual(usage["agents"]["developer"]["model_calls"], 2)
            finished = [e for e in detail["events"] if e["type"] == "AGENT_FINISHED"]
            self.assertTrue(all("usage" in e["data"] for e in finished))
            run_finished = [e for e in detail["events"] if e["type"] == "RUN_FINISHED"][0]
            self.assertEqual(run_finished["data"]["usage"], total)

    def test_reported_usage_is_exact_and_survives_restart(self):
        from app.provider import ChatResult

        class ReportingProvider:
            def chat(self, messages, tools=None):
                return ChatResult(
                    content="ok",
                    usage={"input_tokens": 100, "output_tokens": 20, "estimated": False},
                )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = self._manager(root)
            manager.provider = ReportingProvider()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            agents = len(detail["token_usage"]["agents"])
            self.assertEqual(agents, 5)
            total = detail["token_usage"]["total"]
            self.assertEqual(total["input_tokens"], 100 * agents)
            self.assertEqual(total["output_tokens"], 20 * agents)
            self.assertFalse(total["estimated"])
            # A new manager has no in-memory counts; events still give the totals.
            restarted = self._manager(root)
            self.assertEqual(restarted.get_run_detail(run["id"])["token_usage"]["total"], total)

    def test_failed_run_keeps_usage_so_far(self):
        from app.provider import ChatResult, ProviderError

        class FailSecondCallProvider:
            def __init__(self):
                self.calls = 0

            def chat(self, messages, tools=None):
                self.calls += 1
                if self.calls == 2:
                    raise ProviderError("boom")
                return ChatResult(
                    content="ok",
                    usage={"input_tokens": 9, "output_tokens": 1, "estimated": False},
                )

        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp))
            manager.provider = FailSecondCallProvider()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "failed")
            self.assertEqual(detail["token_usage"]["total"]["total_tokens"], 10)
            error = [e for e in detail["events"] if e["type"] == "RUN_ERROR"][0]
            self.assertEqual(error["data"]["usage"]["total_tokens"], 10)



class WorkspacePathTests(unittest.TestCase):
    """The workspace may itself sit under a folder named build, dist or venv."""

    def test_list_and_search_work_when_workspace_is_under_build_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "build" / "myapp"
            (workspace / "src").mkdir(parents=True)
            (workspace / "src" / "main.py").write_text("print('needle')\n", encoding="utf-8")
            (workspace / "node_modules" / "pkg").mkdir(parents=True)
            (workspace / "node_modules" / "pkg" / "index.js").write_text("needle\n", encoding="utf-8")
            executor = ToolExecutor(workspace, approval_callback=lambda *_: True)

            listing = executor.execute("developer", "list_files", {})
            self.assertEqual(listing.splitlines(), [str(Path("src") / "main.py")])

            hits = executor.execute("developer", "search_text", {"query": "needle"})
            self.assertEqual(len(hits.splitlines()), 1)
            self.assertIn("main.py:1:", hits)


class RunCommandTests(unittest.TestCase):
    def test_windows_split_handles_quotes_and_backslashes(self):
        from app.tools import split_command

        self.assertEqual(
            split_command('python -c "print(1)"', windows=True), ["python", "-c", "print(1)"]
        )
        self.assertEqual(
            split_command(r"py -3 scripts\test.py", windows=True), ["py", "-3", r"scripts\test.py"]
        )
        self.assertEqual(
            split_command(r'run "C:\Program Files\x" "a ""b"""', windows=True),
            ["run", r"C:\Program Files\x", 'a "b"'],
        )
        self.assertEqual(split_command(r'echo \"hi\"', windows=True), ["echo", '"hi"'])
        self.assertEqual(
            split_command('python -c "print(1)"', windows=False), ["python", "-c", "print(1)"]
        )

    def test_quoted_argument_reaches_the_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(Path(tmp), approval_callback=lambda *_: True)
            output = executor.execute(
                "developer", "run_command", {"command": f'"{sys.executable}" -c "print(6*7)"'}
            )
            self.assertTrue(output.startswith("exit_code=0"), output)
            self.assertIn("42", output)

    def test_secrets_are_not_passed_to_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "dump_env.py").write_text(
                "import os\n"
                "for name in ('AI_API_KEY', 'COMPANY_AI_API_KEY', 'GITHUB_TOKEN',\n"
                "             'MY_SERVICE_SECRET', 'DB_PASSWORD', 'AGENT_TEST_PLAIN'):\n"
                "    print(name, os.environ.get(name, 'MISSING'))\n"
                "print('PATH', 'SET' if os.environ.get('PATH') else 'MISSING')\n",
                encoding="utf-8",
            )
            secret_env = {
                "AI_API_KEY": "sk-test-1",
                "COMPANY_AI_API_KEY": "sk-test-2",
                "GITHUB_TOKEN": "ghp-test",
                "MY_SERVICE_SECRET": "s3",
                "DB_PASSWORD": "pw",
                "AGENT_TEST_PLAIN": "kept",
            }
            executor = ToolExecutor(workspace, approval_callback=lambda *_: True)
            with mock.patch.dict(os.environ, secret_env):
                output = executor.execute(
                    "developer", "run_command", {"command": f'"{sys.executable}" dump_env.py'}
                )
            self.assertTrue(output.startswith("exit_code=0"), output)
            for name in ("AI_API_KEY", "COMPANY_AI_API_KEY", "GITHUB_TOKEN", "MY_SERVICE_SECRET", "DB_PASSWORD"):
                self.assertIn(f"{name} MISSING", output)
            self.assertIn("AGENT_TEST_PLAIN kept", output)
            self.assertIn("PATH SET", output)
            self.assertNotIn("sk-test", output)


class SecretFileTests(unittest.TestCase):
    def _workspace(self, root: Path) -> Path:
        (root / ".ssh").mkdir()
        (root / ".ssh" / "config").write_text("Host x needle\n", encoding="utf-8")
        files = {
            ".env": "AI_API_KEY=needle\n",
            ".env.local": "TOKEN=needle\n",
            ".env.example": "AI_API_KEY=needle-example\n",
            "server.pem": "needle\n",
            "deploy.key": "needle\n",
            "id_rsa": "needle\n",
            "app.py": "needle = 1\n",
        }
        for name, text in files.items():
            (root / name).write_text(text, encoding="utf-8")
        return root

    def test_read_file_refuses_secret_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(self._workspace(Path(tmp)), approval_callback=lambda *_: True)
            for path in (".env", ".env.local", "server.pem", "deploy.key", "id_rsa", ".ssh/config", "./.ENV"):
                with self.assertRaises(ToolError, msg=path):
                    executor.execute("developer", "read_file", {"path": path})
            self.assertIn("needle-example", executor.execute("developer", "read_file", {"path": ".env.example"}))
            self.assertIn("needle", executor.execute("developer", "read_file", {"path": "app.py"}))

    def test_symlink_to_secret_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._workspace(Path(tmp))
            try:
                (root / "notes.txt").symlink_to(root / ".env")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not available")
            executor = ToolExecutor(root, approval_callback=lambda *_: True)
            with self.assertRaises(ToolError):
                executor.execute("developer", "read_file", {"path": "notes.txt"})

    def test_list_and_search_skip_secret_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(self._workspace(Path(tmp)), approval_callback=lambda *_: True)
            listing = executor.execute("developer", "list_files", {}).splitlines()
            self.assertEqual(sorted(listing), [".env.example", "app.py"])
            hits = executor.execute("developer", "search_text", {"query": "needle"})
            self.assertEqual(sorted(h.split(":")[0] for h in hits.splitlines()), [".env.example", "app.py"])
            with self.assertRaises(ToolError):
                executor.execute("developer", "search_text", {"query": "needle", "path": ".env"})

    @unittest.skipUnless(HAS_GIT, "git is not installed")
    def test_git_tools_do_not_show_secret_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            make_git_repo(root)
            subprocess.run(["git", "rm", "-q", "--cached", "greet.py"], cwd=root, check=True)
            (root / ".env").write_text("AI_API_KEY=needle-in-git\n", encoding="utf-8")
            (root / "config").mkdir()
            (root / "config" / "prod.pem").write_text("needle-in-git\n", encoding="utf-8")
            (root / "notes.md").write_text("visible change\n", encoding="utf-8")
            subprocess.run(["git", "add", "-f", ".env", "config", "notes.md"], cwd=root, check=True)
            subprocess.run(
                ["git", "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-q", "-m", "add env"],
                cwd=root, check=True,
            )
            executor = ToolExecutor(root, approval_callback=lambda *_: True)
            diff = executor.execute("reviewer", "git_diff", {"target": "HEAD~1..HEAD"})
            show = executor.execute("reviewer", "git_show", {"ref": "HEAD"})
            for output in (diff, show):
                self.assertIn("visible change", output)
                self.assertNotIn("needle-in-git", output)
            with self.assertRaises(ToolError):
                executor.execute("reviewer", "git_show", {"ref": "HEAD", "path": ".env"})


class RunTokenLimitTests(unittest.TestCase):
    def _manager(self, root: Path, limit: int) -> WorkflowManager:
        return WorkflowManager(Settings(
            mock=True,
            workspace=root / "workspace",
            database=root / "data" / "test.db",
            approval_timeout_seconds=10,
            max_run_tokens=limit,
        ))

    def _provider(self):
        from app.provider import ChatResult

        class CountingProvider:
            def __init__(self):
                self.calls = 0

            def chat(self, messages, tools=None):
                self.calls += 1
                return ChatResult(
                    content="ok",
                    usage={"input_tokens": 90, "output_tokens": 10, "estimated": False},
                )

        return CountingProvider()

    def test_run_stops_when_token_limit_is_reached(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), limit=250)
            manager.provider = self._provider()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "failed")
            self.assertIn("token limit", detail["error"].lower())
            # 100 tokens per call: the third call reaches 300 >= 250 and stops the run.
            self.assertEqual(manager.provider.calls, 3)
            self.assertEqual(detail["token_usage"]["total"]["total_tokens"], 300)
            error = [e for e in detail["events"] if e["type"] == "RUN_ERROR"][0]
            self.assertEqual(error["data"]["reason"], "token_limit")
            self.assertEqual(error["data"]["max_run_tokens"], 250)
            self.assertEqual(error["data"]["usage"]["total_tokens"], 300)
            started = [e for e in detail["events"] if e["type"] == "AGENT_STARTED"]
            self.assertEqual(len(started), 3)

    def test_zero_means_no_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), limit=0)
            manager.provider = self._provider()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))

    def test_limit_is_read_from_environment(self):
        with mock.patch.dict(os.environ, {"AGENT_MAX_RUN_TOKENS": "5000"}):
            settings = Settings.from_env()
        self.assertEqual(settings.max_run_tokens, 5000)
        self.assertEqual(settings.public_dict()["max_run_tokens"], 5000)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENT_MAX_RUN_TOKENS", None)
            self.assertEqual(Settings.from_env().max_run_tokens, 0)


if __name__ == "__main__":
    unittest.main()
