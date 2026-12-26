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
        self.assertEqual(
            [a["id"] for a in by_id["po"]["subagents"]], ["scrum-master", "requirement-analyst"]
        )
        self.assertEqual([a["id"] for a in by_id["architect"]["subagents"]], ["tech-lead"])
        self.assertEqual(
            [a["id"] for a in by_id["developer"]["subagents"]],
            ["researcher", "analyzer", "investigator"],
        )
        self.assertEqual(
            [a["id"] for a in by_id["tester"]["subagents"]],
            ["unit-test", "integration-test", "system-test"],
        )
        self.assertEqual(len(AGENT_BY_ID), 14)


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
        self.assertEqual(
            set(WORKFLOWS),
            {"feature", "bugfix", "code-review", "analysis", "brainstorming", "requirement-analysis"},
        )
        for workflow in WORKFLOWS.values():
            self.assertIn(workflow.result_agent, workflow.agent_ids, workflow.id)
            for step in workflow.steps:
                self.assertIn(step.agent_id, AGENT_BY_ID, workflow.id)
                for tool in step.tools or ():
                    self.assertIn(tool, TOOL_SCHEMAS, workflow.id)

    def test_fix_loops_point_at_steps_of_their_workflow(self):
        for workflow in WORKFLOWS.values():
            loop = workflow.fix_loop
            if loop is None:
                continue
            fixer = workflow.fixer_index()
            self.assertIsNotNone(fixer, workflow.id)
            for gate in loop.gates:
                self.assertIn(gate, workflow.agent_ids, workflow.id)
                self.assertGreater(workflow.agent_ids.index(gate), fixer, workflow.id)
        self.assertIsNone(WORKFLOWS["code-review"].fix_loop)
        self.assertEqual(WORKFLOWS["bugfix"].fix_loop.gates, ("unit-test", "qa"))

    def test_feature_runs_whole_team(self):
        # Every agent but the Requirement Analyst, who only works in
        # requirement-analysis.
        self.assertEqual(
            set(WORKFLOWS["feature"].agent_ids), set(AGENT_BY_ID) - {"requirement-analyst"}
        )
        self.assertEqual(len(WORKFLOWS["feature"].steps), len(AGENT_BY_ID) - 1)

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
            self.assertIsNone(store.get_run("old")["prior"])
            self.assertIsNone(store.get_run("old")["parent_run_id"])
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
            skipped = [a for a, s in detail["agent_status"].items() if s == "skipped"]
            self.assertEqual(skipped, ["requirement-analyst"])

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
            from dataclasses import replace
            # Two writing runs share the workspace: without the lock the
            # second asks for approval while the first still waits too.
            manager = WorkflowManager(replace(self._settings(root, root / "workspace"), workspace_lock=False))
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


class FakeHTTPResponse:
    """Stands in for urlopen's response: a body or SSE lines, plus headers."""

    def __init__(self, body=b"", content_type="application/json", lines=None):
        self.body = body
        self.lines = lines
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body

    def __iter__(self):
        return iter(self.lines or [])


def sse(*chunks, done=True):
    lines = []
    for chunk in chunks:
        lines.append(f"data: {json.dumps(chunk)}\n".encode("utf-8"))
        lines.append(b"\n")
    if done:
        lines += [b"data: [DONE]\n", b"\n"]
    return lines


def http_error(code, headers=None, body=b"{}"):
    import email.message
    import io
    import urllib.error

    message = email.message.Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return urllib.error.HTTPError("http://x/v1/chat/completions", code, "err", message, io.BytesIO(body))


def agent_of(messages):
    import re

    system = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
    match = re.search(r"\[agent:([a-z0-9-]+)\]", system)
    return match.group(1) if match else "agent"


class RetryPolicyTests(unittest.TestCase):
    def test_retryable_statuses(self):
        from app.retry import is_retryable_status

        for code in (408, 429, 500, 502, 503, 504, 520):
            self.assertTrue(is_retryable_status(code), code)
        for code in (400, 401, 403, 404, 422, 501, 505):
            self.assertFalse(is_retryable_status(code), code)

    def test_retry_after_seconds_and_date(self):
        from datetime import datetime, timezone
        from app.retry import parse_retry_after

        self.assertEqual(parse_retry_after("7"), 7.0)
        self.assertEqual(parse_retry_after("-3"), 0.0)
        self.assertIsNone(parse_retry_after(None))
        self.assertIsNone(parse_retry_after("soon"))
        now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(parse_retry_after("Thu, 01 Jan 2026 12:00:30 GMT", now=now), 30.0)

    def test_backoff_grows_with_jitter_and_is_capped(self):
        import random
        from app.retry import backoff_delay

        rng = random.Random(1)
        for attempt, ceiling in ((1, 2), (2, 4), (3, 8), (10, 60)):
            delay = backoff_delay(attempt, base=2, cap=60, rng=rng)
            self.assertGreaterEqual(delay, ceiling / 2)
            self.assertLessEqual(delay, ceiling)
        self.assertEqual(backoff_delay(3, base=0, cap=60), 0.0)

    def test_retry_after_is_followed_unless_too_long(self):
        from app.retry import MAX_RETRY_AFTER_SECONDS, retry_delay

        self.assertEqual(retry_delay(1, 2, 60, retry_after=45), 45)
        self.assertIsNone(retry_delay(1, 2, 60, retry_after=MAX_RETRY_AFTER_SECONDS + 1))


class ProviderErrorTests(unittest.TestCase):
    def _provider(self, stream=False):
        from app.provider import OpenAICompatibleProvider

        return OpenAICompatibleProvider(Settings(
            mock=False, base_url="http://127.0.0.1:1/v1", api_key="k", stream=stream,
        ))

    def _error(self, side_effect, stream=False):
        from app.provider import ProviderError

        with mock.patch("urllib.request.urlopen", side_effect=side_effect):
            with self.assertRaises(ProviderError) as ctx:
                self._provider(stream).chat([{"role": "user", "content": "hi"}])
        return ctx.exception

    def test_429_is_retryable_and_keeps_retry_after(self):
        exc = self._error(http_error(429, {"Retry-After": "7"}))
        self.assertTrue(exc.retryable)
        self.assertEqual(exc.status, 429)
        self.assertEqual(exc.retry_after, 7.0)

    def test_5xx_is_retryable_and_400_is_not(self):
        self.assertTrue(self._error(http_error(503)).retryable)
        exc = self._error(http_error(400))
        self.assertFalse(exc.retryable)
        self.assertEqual(exc.status, 400)

    def test_network_errors_and_timeouts_are_retryable(self):
        import urllib.error

        self.assertTrue(self._error(urllib.error.URLError("refused")).retryable)
        exc = self._error(socket.timeout("timed out"))
        self.assertTrue(exc.retryable)
        self.assertIn("AGENT_REQUEST_TIMEOUT", str(exc))
        self.assertTrue(self._error(ConnectionResetError("reset")).retryable)


class StreamingProviderTests(unittest.TestCase):
    def _provider(self, **settings):
        from app.provider import OpenAICompatibleProvider

        defaults = {"mock": False, "base_url": "http://127.0.0.1:1/v1", "api_key": "k"}
        defaults.update(settings)
        return OpenAICompatibleProvider(Settings(**defaults))

    def test_stream_is_assembled_with_tool_calls_and_usage(self):
        lines = [b": keep-alive\n", b"\n"] + sse(
            {"choices": [{"delta": {"reasoning_content": "thinking"}}]},
            {"choices": [{"delta": {"content": "Hel"}}]},
            {"choices": [{"delta": {"content": "lo", "tool_calls": [
                {"index": 0, "id": "call_a", "function": {"name": "read_file", "arguments": "{\"pa"}}
            ]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": "th\": \"a.txt\"}"}}
            ]}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 5}},
        )
        activity = []
        captured = {}

        def fake_urlopen(request, timeout):
            captured["payload"] = json.loads(request.data)
            captured["timeout"] = timeout
            return FakeHTTPResponse(content_type="text/event-stream", lines=lines)

        provider = self._provider(request_timeout_seconds=42)
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = provider.chat(
                [{"role": "user", "content": "hi"}],
                on_activity=lambda chars, streaming: activity.append((chars, streaming)),
            )
        self.assertTrue(captured["payload"]["stream"])
        self.assertEqual(captured["payload"]["stream_options"], {"include_usage": True})
        self.assertEqual(captured["timeout"], 42)
        self.assertEqual(result.content, "Hello")
        self.assertEqual(result.tool_calls, [{
            "id": "call_a", "type": "function",
            "function": {"name": "read_file", "arguments": "{\"path\": \"a.txt\"}"},
        }])
        self.assertEqual(result.usage, {"input_tokens": 12, "output_tokens": 5, "estimated": False})
        self.assertTrue(all(streaming for _, streaming in activity))
        # Keep-alives and reasoning text count as activity too.
        self.assertGreater(len(activity), 5)
        self.assertEqual(sum(chars for chars, _ in activity), len("thinking") + len("Hello") + len("{\"path\": \"a.txt\"}"))

    def test_stream_cut_off_is_retryable(self):
        from app.provider import ProviderError

        lines = sse({"choices": [{"delta": {"content": "Hal"}}]}, done=False)
        with mock.patch(
            "urllib.request.urlopen",
            return_value=FakeHTTPResponse(content_type="text/event-stream", lines=lines),
        ):
            with self.assertRaises(ProviderError) as ctx:
                self._provider().chat([{"role": "user", "content": "hi"}])
        self.assertTrue(ctx.exception.retryable)

    def test_server_that_ignores_stream_still_works(self):
        body = json.dumps({"choices": [{"message": {"content": "plain"}}]}).encode()
        with mock.patch("urllib.request.urlopen", return_value=FakeHTTPResponse(body)):
            result = self._provider().chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result.content, "plain")

    def test_falls_back_to_non_streaming_when_refused(self):
        body = json.dumps({"choices": [{"message": {"content": "plain"}}]}).encode()
        payloads = []
        responses = [http_error(400, body=b'{"error": "stream not supported"}'),
                     FakeHTTPResponse(body), FakeHTTPResponse(body)]

        def fake_urlopen(request, timeout):
            payloads.append(json.loads(request.data))
            response = responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        provider = self._provider()
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            self.assertEqual(provider.chat([{"role": "user", "content": "hi"}]).content, "plain")
            self.assertEqual(provider.chat([{"role": "user", "content": "hi"}]).content, "plain")
        self.assertEqual([p["stream"] for p in payloads], [True, False, False])

    def test_stream_off_sends_no_stream(self):
        body = json.dumps({"choices": [{"message": {"content": "plain"}}]}).encode()
        payloads = []

        def fake_urlopen(request, timeout):
            payloads.append(json.loads(request.data))
            return FakeHTTPResponse(body)

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            self._provider(stream=False).chat([{"role": "user", "content": "hi"}])
        self.assertFalse(payloads[0]["stream"])
        self.assertNotIn("stream_options", payloads[0])


class StreamingIdleTimeoutTests(unittest.TestCase):
    """Against a real local server: the timeout counts silence, not duration."""

    def _serve(self, gaps):
        from http.server import BaseHTTPRequestHandler

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.flush()
                try:
                    for gap in gaps:
                        time.sleep(gap)
                        chunk = {"choices": [{"delta": {"content": "x"}}]}
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except OSError:
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def _chat(self, port):
        from app.provider import OpenAICompatibleProvider

        provider = OpenAICompatibleProvider(Settings(
            mock=False, base_url=f"http://127.0.0.1:{port}/v1", api_key="k",
            request_timeout_seconds=1,
        ))
        with mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"}):
            return provider.chat([{"role": "user", "content": "hi"}])

    def test_long_answer_that_keeps_arriving_does_not_time_out(self):
        port = self._serve([0.4] * 6)  # 2.4 seconds in all, never 1 second silent
        self.assertEqual(self._chat(port).content, "x" * 6)

    def test_silence_longer_than_timeout_is_a_retryable_error(self):
        from app.provider import ProviderError

        port = self._serve([1.8])
        with self.assertRaises(ProviderError) as ctx:
            self._chat(port)
        self.assertTrue(ctx.exception.retryable)
        self.assertIn("No data", str(ctx.exception))


class WorkflowRetryTests(unittest.TestCase):
    def _manager(self, root: Path, **settings) -> WorkflowManager:
        defaults = dict(
            mock=True,
            workspace=root / "workspace",
            database=root / "data" / "test.db",
            approval_timeout_seconds=10,
            retry_base_delay_seconds=0,
        )
        defaults.update(settings)
        return WorkflowManager(Settings(**defaults))

    def _flaky(self, failures, **error):
        from app.provider import ChatResult, ProviderError

        class Flaky:
            def __init__(self):
                self.calls = 0

            def chat(self, messages, tools=None):
                self.calls += 1
                if self.calls <= failures:
                    raise ProviderError("temporary trouble", **error)
                return ChatResult(content="ok")

        return Flaky()

    def test_temporary_errors_are_retried_and_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp))
            manager.provider = self._flaky(2, retryable=True, status=503)
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            retries = [e for e in detail["events"] if e["type"] == "MODEL_CALL_RETRY"]
            self.assertEqual([e["data"]["attempt"] for e in retries], [1, 2])
            self.assertEqual(retries[0]["data"]["status"], 503)
            self.assertEqual(retries[0]["data"]["max_attempts"], 4)
            self.assertEqual(manager.provider.calls, 2 + 5)

    def test_permanent_error_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp))
            manager.provider = self._flaky(99, retryable=False, status=400)
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "failed")
            self.assertEqual(manager.provider.calls, 1)
            self.assertFalse(any(e["type"] == "MODEL_CALL_RETRY" for e in detail["events"]))
            error = [e for e in detail["events"] if e["type"] == "RUN_ERROR"][0]
            self.assertEqual(error["data"]["reason"], "provider_error")
            self.assertFalse(error["data"]["retryable"])
            self.assertEqual(detail["agent_status"]["investigator"], "stopped")

    def test_gives_up_after_max_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), max_retries=2)
            manager.provider = self._flaky(99, retryable=True)
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "failed")
            self.assertEqual(manager.provider.calls, 3)
            self.assertIn("gave up after 3 attempts", detail["error"])
            self.assertTrue(detail["resumable"])

    def test_retry_after_from_server_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), retry_base_delay_seconds=30)
            manager.provider = self._flaky(1, retryable=True, status=429, retry_after=0.05)
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            retry = [e for e in detail["events"] if e["type"] == "MODEL_CALL_RETRY"][0]
            self.assertEqual(retry["data"]["delay_seconds"], 0.05)
            self.assertEqual(retry["data"]["retry_after"], 0.05)

    def test_cancel_stops_a_retry_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp))
            manager.provider = self._flaky(1, retryable=True, retry_after=30)
            run = manager.create_run("Fix the crash", workflow="bugfix")
            deadline = time.time() + 5
            while time.time() < deadline:
                activity = manager.get_run_detail(run["id"])["activity"]
                if activity.get("investigator", {}).get("phase") == "retry_wait":
                    break
                time.sleep(0.02)
            self.assertEqual(activity["investigator"]["phase"], "retry_wait")
            started = time.time()
            manager.cancel_run(run["id"])
            detail = wait_for_run(manager, run["id"], timeout=5)
            self.assertEqual(detail["status"], "cancelled")
            self.assertLess(time.time() - started, 3)


class ResumeTests(unittest.TestCase):
    def _settings(self, root: Path, **extra) -> Settings:
        settings = dict(
            mock=True,
            workspace=root / "workspace",
            database=root / "data" / "test.db",
            approval_timeout_seconds=10,
            retry_base_delay_seconds=0,
        )
        settings.update(extra)
        return Settings(**settings)

    def _counting(self, fail_on=None, on_call=None):
        from app.provider import MockProvider, ProviderError

        class Counting(MockProvider):
            def __init__(self):
                self.calls = {}
                self.failed = False

            def chat(self, messages, tools=None, on_activity=None):
                agent = agent_of(messages)
                self.calls[agent] = self.calls.get(agent, 0) + 1
                if on_call:
                    on_call(agent)
                if agent == fail_on and not self.failed:
                    self.failed = True
                    raise ProviderError("endpoint broke", retryable=False)
                return super().chat(messages, tools, on_activity)

        return Counting()

    def test_failed_run_resumes_from_failed_step_without_redoing_earlier_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp)))
            manager.provider = self._counting(fail_on="unit-test")
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "failed")
            self.assertTrue(detail["resumable"])
            self.assertEqual(detail["resume_from"], "unit-test")
            self.assertEqual(
                [cp["agent_id"] for cp in detail["checkpoints"]],
                ["investigator", "analyzer", "developer"],
            )
            approvals_before = len(detail["approvals"])
            self.assertEqual(approvals_before, 1)

            resumed = manager.resume_run(run["id"])
            self.assertFalse(resumed["resumable"])
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertIsNone(detail["error"])
            calls = manager.provider.calls
            # Earlier steps ran once; developer's two calls are not repeated.
            self.assertEqual(calls["investigator"], 1)
            self.assertEqual(calls["analyzer"], 1)
            self.assertEqual(calls["developer"], 2)
            self.assertEqual(calls["unit-test"], 2)
            self.assertEqual(calls["qa"], 1)
            # The approval given before the failure is not asked for again.
            self.assertEqual(len(detail["approvals"]), approvals_before)
            resumed_event = [e for e in detail["events"] if e["type"] == "RUN_RESUMED"][0]
            self.assertEqual(
                resumed_event["data"]["reused_agents"], ["investigator", "analyzer", "developer"]
            )
            self.assertEqual(resumed_event["data"]["from_step"], 3)
            self.assertEqual(sum(e["type"] == "RUN_STARTED" for e in detail["events"]), 1)
            self.assertEqual(len(detail["checkpoints"]), 5)
            self.assertIn("qa output", detail["result"])
            developer_cp = next(cp for cp in manager.store.list_checkpoints(run["id"])
                                if cp["agent_id"] == "developer")
            self.assertEqual(len(developer_cp["approvals"]), 1)

    def test_cancelled_run_can_be_resumed(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp)))

            def cancel_after_analyzer(agent):
                if agent == "analyzer":
                    with manager._lock:
                        run_id = next(iter(manager._active))
                    manager.cancel_run(run_id)

            manager.provider = self._counting(on_call=cancel_after_analyzer)
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "cancelled")
            self.assertEqual(detail["resume_from"], "developer")
            manager.provider = self._counting()
            manager.resume_run(run["id"])
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertNotIn("investigator", manager.provider.calls)
            self.assertNotIn("analyzer", manager.provider.calls)

    def test_completed_running_and_unknown_runs_are_not_resumed(self):
        from app.workflow import RunNotResumable

        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp)))
            self.assertIsNone(manager.resume_run("nope"))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"], approve=False, timeout=0.3)
            self.assertIn(detail["status"], {"running", "waiting_approval", "queued"})
            with self.assertRaises(RunNotResumable):
                manager.resume_run(run["id"])
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed")
            self.assertFalse(detail["resumable"])
            with self.assertRaises(RunNotResumable):
                manager.resume_run(run["id"])

    def test_run_left_running_by_restart_is_interrupted_and_resumable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = self._settings(root)
            # What a server stopped during the developer step leaves behind.
            store = Store(settings.database)
            run = store.create_run("Fix the crash", "bugfix")
            run_id = run["id"]
            store.update_run(run_id, status="waiting_approval")
            store.add_event(run_id, "RUN_STARTED", "started")
            for index, agent_id in enumerate(["investigator", "analyzer"]):
                usage = {"input_tokens": 50, "output_tokens": 5, "total_tokens": 55,
                         "model_calls": 1, "estimated": False}
                store.add_event(run_id, "AGENT_FINISHED", "done", agent_id=agent_id,
                                data={"output": f"{agent_id} said", "usage": usage})
                store.save_checkpoint(run_id, index, agent_id, f"{agent_id} said", usage, [])
            stale = store.create_approval(run_id, "developer", "write_file", {"path": "x"})

            manager = WorkflowManager(settings)
            detail = manager.get_run_detail(run_id)
            self.assertEqual(detail["status"], "interrupted")
            self.assertTrue(detail["resumable"])
            self.assertEqual(detail["resume_from"], "developer")
            self.assertEqual(detail["agent_status"]["investigator"], "done")
            self.assertEqual(detail["agent_status"]["developer"], "idle")
            self.assertEqual(detail["agent_status"]["po"], "skipped")
            self.assertEqual(
                {a["id"]: a["status"] for a in detail["approvals"]}[stale["id"]], "rejected"
            )
            interrupted = [e for e in detail["events"] if e["type"] == "RUN_INTERRUPTED"][0]
            self.assertEqual(interrupted["data"]["previous_status"], "waiting_approval")

            seen_prompts = {}
            provider = self._counting()
            original = provider.chat

            def capture(messages, tools=None, on_activity=None):
                seen_prompts.setdefault(agent_of(messages), messages[1]["content"])
                return original(messages, tools, on_activity)

            provider.chat = capture
            manager.provider = provider
            manager.resume_run(run_id)
            detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(sorted(provider.calls), ["developer", "qa", "unit-test"])
            # Reused outputs reach the next agents as before.
            self.assertIn("investigator said", seen_prompts["developer"])
            self.assertIn("analyzer said", seen_prompts["developer"])
            # Token totals include the steps finished before the restart.
            usage = detail["token_usage"]
            self.assertEqual(usage["agents"]["investigator"]["total_tokens"], 55)
            self.assertGreater(usage["total"]["total_tokens"], 110)

    def test_resume_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            settings = self._settings(root, port=port)
            manager = WorkflowManager(settings)
            manager.provider = self._counting(fail_on="qa")
            server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(manager, settings))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def post(path):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    conn.request("POST", path, body="{}", headers={
                        "Host": f"127.0.0.1:{port}", "Content-Type": "application/json"})
                    response = conn.getresponse()
                    data = json.loads(response.read() or b"{}")
                    conn.close()
                    return response.status, data

                self.assertEqual(post("/api/runs/unknown/resume")[0], 404)
                run = manager.create_run("Fix the crash", workflow="bugfix")
                self.assertEqual(wait_for_run(manager, run["id"])["status"], "failed")
                status, data = post(f"/api/runs/{run['id']}/resume")
                self.assertEqual(status, 200, data)
                self.assertEqual(wait_for_run(manager, run["id"])["status"], "completed")
                status, data = post(f"/api/runs/{run['id']}/resume")
                self.assertEqual(status, 409, data)
            finally:
                server.shutdown()
                server.server_close()


class HeartbeatTests(unittest.TestCase):
    def _manager(self, root: Path, **extra) -> WorkflowManager:
        settings = dict(
            mock=True,
            workspace=root / "workspace",
            database=root / "data" / "test.db",
            approval_timeout_seconds=10,
            stuck_after_seconds=0.3,
        )
        settings.update(extra)
        return WorkflowManager(Settings(**settings))

    def _wait_activity(self, manager, run_id, agent_id, phase, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            activity = manager.get_run_detail(run_id)["activity"].get(agent_id)
            if activity and activity["phase"] == phase:
                return activity
            time.sleep(0.02)
        self.fail(f"{agent_id} never reached phase {phase}")

    def test_silent_model_call_is_flagged_as_stuck(self):
        from app.provider import ChatResult

        release = threading.Event()

        class SlowProvider:
            def chat(self, messages, tools=None, on_activity=None):
                on_activity(5, True)
                release.wait(10)
                return ChatResult(content="ok")

        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp))
            manager.provider = SlowProvider()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            try:
                activity = self._wait_activity(manager, run["id"], "investigator", "model")
                deadline = time.time() + 2
                while time.time() < deadline and not activity["received_chars"]:
                    activity = manager.get_run_detail(run["id"])["activity"]["investigator"]
                    time.sleep(0.02)
                self.assertTrue(activity["streaming"])
                self.assertEqual(activity["received_chars"], 5)
                self.assertFalse(activity["stuck"])
                time.sleep(0.5)
                detail = manager.get_run_detail(run["id"])
                activity = detail["activity"]["investigator"]
                self.assertTrue(activity["stuck"])
                self.assertGreaterEqual(activity["seconds_since_activity"], 0.3)
                self.assertEqual(detail["stuck_after_seconds"], 0.3)
            finally:
                release.set()
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["activity"], {})

    def test_steady_stream_is_not_stuck(self):
        from app.provider import ChatResult

        release = threading.Event()

        class ChattyProvider:
            def chat(self, messages, tools=None, on_activity=None):
                while not release.wait(0.05):
                    on_activity(3, True)
                return ChatResult(content="ok")

        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp))
            manager.provider = ChattyProvider()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            try:
                self._wait_activity(manager, run["id"], "investigator", "model")
                time.sleep(0.6)
                activity = manager.get_run_detail(run["id"])["activity"]["investigator"]
                self.assertFalse(activity["stuck"])
                self.assertGreater(activity["received_chars"], 10)
                self.assertGreater(activity["phase_seconds"], 0.5)
            finally:
                release.set()
            self.assertEqual(wait_for_run(manager, run["id"])["status"], "completed")

    def test_waiting_for_approval_is_not_stuck(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            self._wait_activity(manager, run["id"], "developer", "approval")
            time.sleep(0.5)
            activity = manager.get_run_detail(run["id"])["activity"]["developer"]
            self.assertEqual(activity["tool"], "write_file")
            self.assertFalse(activity["stuck"])
            self.assertEqual(wait_for_run(manager, run["id"])["status"], "completed")

    def test_settings_are_read_from_environment(self):
        env = {
            "AGENT_STREAM": "0", "AGENT_MAX_RETRIES": "5", "AGENT_RETRY_BASE_DELAY": "0.5",
            "AGENT_RETRY_MAX_DELAY": "10", "AGENT_STUCK_AFTER": "120",
        }
        with mock.patch.dict(os.environ, env):
            settings = Settings.from_env()
        self.assertFalse(settings.stream)
        self.assertEqual(settings.max_retries, 5)
        self.assertEqual(settings.retry_base_delay_seconds, 0.5)
        self.assertEqual(settings.retry_max_delay_seconds, 10.0)
        self.assertEqual(settings.stuck_after_seconds, 120)
        defaults = Settings()
        self.assertTrue(defaults.stream)
        self.assertEqual(defaults.max_retries, 3)
        self.assertEqual(defaults.stuck_after_seconds, 90)


class SimulatedCrash(BaseException):
    """Stands in for the server process dying: nothing in the run catches it."""


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


class ScriptedDeveloper:
    """Mock team whose developer writes a file, runs a command, then answers.

    The developer's turn is the number of assistant messages it has seen, so
    the script does not depend on how many calls a replay skipped.
    ``crash_on_turn`` makes that developer turn crash once.
    """

    def __init__(self, crash_on_turn=None, path="out.txt", content="hello\n"):
        from app.provider import MockProvider

        self.mock = MockProvider()
        self.calls: dict[str, int] = {}
        self.developer_turns: list[int] = []
        self.crash_on_turn = crash_on_turn
        self.path = path
        self.content = content

    def chat(self, messages, tools=None, on_activity=None):
        from app.provider import ChatResult

        agent = agent_of(messages)
        self.calls[agent] = self.calls.get(agent, 0) + 1
        if agent != "developer":
            return self.mock.chat(messages, tools, on_activity)
        turn = sum(1 for m in messages if m.get("role") == "assistant")
        self.developer_turns.append(turn)
        if turn == self.crash_on_turn:
            self.crash_on_turn = None
            raise SimulatedCrash()
        if turn == 0:
            return ChatResult(content="Writing the file.", tool_calls=[
                tool_call("c1", "write_file", {"path": self.path, "content": self.content})])
        if turn == 1:
            return ChatResult(content="Running the tests.", tool_calls=[
                tool_call("c2", "run_command", {"command": "echo tests"})])
        return ChatResult(content="## Developer handoff\n\nDone.")


class CrashTestCase(unittest.TestCase):
    """Runs a workflow until a simulated crash, then 'restarts' the server."""

    def setUp(self):
        hook = mock.patch.object(threading, "excepthook", lambda args: None)
        hook.start()
        self.addCleanup(hook.stop)

    def _settings(self, root: Path, **extra) -> Settings:
        settings = dict(
            mock=True,
            workspace=root / "workspace",
            database=root / "data" / "test.db",
            approval_timeout_seconds=10,
            retry_base_delay_seconds=0,
        )
        settings.update(extra)
        return Settings(**settings)

    def _run_until_crash(self, settings, provider, workflow="bugfix"):
        manager = WorkflowManager(settings)
        manager.provider = provider
        run = manager.create_run("Fix the crash", workflow=workflow)
        deadline = time.time() + 15
        while time.time() < deadline:
            detail = manager.get_run_detail(run["id"])
            for approval in detail["approvals"]:
                if approval["status"] == "pending":
                    manager.decide_approval(run["id"], approval["id"], "approved")
            with manager._lock:
                if run["id"] not in manager._active:
                    break
            time.sleep(0.02)
        detail = manager.get_run_detail(run["id"])
        # The thread died: the database still says the run is in progress.
        self.assertIn(detail["status"], {"running", "waiting_approval"})
        return run["id"]

    def _restart(self, settings, provider):
        manager = WorkflowManager(settings)
        manager.provider = provider
        return manager


class StepJournalTests(CrashTestCase):
    def test_journal_is_written_during_a_step_and_cleared_with_its_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp)))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            deadline = time.time() + 10
            while time.time() < deadline:
                if any(a["status"] == "pending" for a in manager.get_run_detail(run["id"])["approvals"]):
                    break
                time.sleep(0.02)
            kinds = [e["kind"] for e in manager.store.list_journal(run["id"])]
            self.assertEqual(kinds, ["step_started", "model_result", "tool_started", "approval_requested"])
            self.assertEqual({e["agent_id"] for e in manager.store.list_journal(run["id"])}, {"developer"})
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed")
            self.assertEqual(manager.store.list_journal(run["id"]), [])

    def test_database_uses_wal_with_full_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "test.db")
            with store._connection() as conn:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)

    def test_crash_after_tool_results_reuses_them_without_asking_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="tests passed") as command:
                run_id = self._run_until_crash(settings, ScriptedDeveloper(crash_on_turn=2))
                self.assertEqual(command.call_count, 1)
                provider = ScriptedDeveloper()
                manager = self._restart(settings, provider)
                detail = manager.get_run_detail(run_id)
                self.assertEqual(detail["status"], "interrupted")
                self.assertEqual(detail["resume_from"], "developer")
                self.assertEqual(detail["journal"]["counts"]["model_result"], 2)
                self.assertEqual(detail["journal"]["counts"]["tool_result"], 2)
                approvals_before = len(detail["approvals"])
                self.assertEqual(approvals_before, 2)

                manager.resume_run(run_id)
                detail = wait_for_run(manager, run_id, approve=False)
                self.assertEqual(detail["status"], "completed", detail.get("error"))
                # The command did not run again and nothing was asked again.
                self.assertEqual(command.call_count, 1)
            self.assertEqual(len(detail["approvals"]), approvals_before)
            # Only the missing third model call was made.
            self.assertEqual(provider.developer_turns, [2])
            self.assertNotIn("investigator", provider.calls)
            replayed = [e for e in detail["events"] if e["type"] == "TOOL_CALL_REPLAYED"]
            self.assertEqual([e["data"]["tool"] for e in replayed], ["write_file", "run_command"])
            self.assertEqual(replayed[1]["data"]["output"], "tests passed")
            step_replay = [e for e in detail["events"] if e["type"] == "STEP_REPLAY"][0]
            self.assertEqual(step_replay["data"]["model_calls"], 2)
            self.assertEqual((settings.workspace / "out.txt").read_text(encoding="utf-8"), "hello\n")
            # The developer's checkpoint keeps both approvals.
            developer = next(cp for cp in manager.store.list_checkpoints(run_id)
                             if cp["agent_id"] == "developer")
            self.assertEqual(len(developer["approvals"]), 2)
            # Tokens of the replayed calls are counted once.
            self.assertEqual(detail["token_usage"]["agents"]["developer"]["model_calls"], 3)
            self.assertEqual(manager.store.list_journal(run_id), [])

    def test_command_cut_off_by_a_crash_is_asked_again_not_rerun_silently(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            outcomes = [SimulatedCrash(), "tests passed"]

            def run_command(command):
                outcome = outcomes.pop(0)
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome

            with mock.patch.object(ToolExecutor, "_tool_run_command", side_effect=run_command) as command:
                run_id = self._run_until_crash(settings, ScriptedDeveloper())
                provider = ScriptedDeveloper()
                manager = self._restart(settings, provider)
                manager.resume_run(run_id)
                deadline = time.time() + 10
                pending = []
                while time.time() < deadline and not pending:
                    pending = [a for a in manager.get_run_detail(run_id)["approvals"]
                               if a["status"] == "pending"]
                    time.sleep(0.02)
                self.assertEqual(len(pending), 1)
                self.assertEqual(pending[0]["action"], "run_command")
                self.assertIn("may already have run", pending[0]["payload"]["resume_note"])
                self.assertEqual(pending[0]["payload"]["command"], "echo tests")
                detail = wait_for_run(manager, run_id)
                self.assertEqual(detail["status"], "completed", detail.get("error"))
                self.assertEqual(command.call_count, 2)
            # write_file was not asked for or run again: its result was saved.
            self.assertEqual([a["action"] for a in detail["approvals"]],
                             ["write_file", "run_command", "run_command"])
            self.assertEqual(provider.developer_turns, [2])

    def test_write_cut_off_by_a_crash_reruns_with_its_earlier_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            real_write = ToolExecutor._tool_write_file
            state = {"crashed": False}

            def write_file(executor, path, content):
                if not state["crashed"]:
                    state["crashed"] = True
                    raise SimulatedCrash()
                return real_write(executor, path, content)

            with mock.patch.object(ToolExecutor, "_tool_write_file", autospec=True, side_effect=write_file), \
                    mock.patch.object(ToolExecutor, "_tool_run_command", return_value="ok"):
                run_id = self._run_until_crash(settings, ScriptedDeveloper())
                manager = self._restart(settings, ScriptedDeveloper())
                manager.resume_run(run_id)
                detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual([a["action"] for a in detail["approvals"]], ["write_file", "run_command"])
            reused = [e for e in detail["events"] if e["type"] == "APPROVAL_REUSED"]
            self.assertEqual([e["data"]["action"] for e in reused], ["write_file"])
            self.assertEqual((settings.workspace / "out.txt").read_text(encoding="utf-8"), "hello\n")

    def test_approval_decided_just_before_a_crash_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            store = Store(settings.database)
            run_id = store.create_run("Fix the crash", "bugfix")["id"]
            store.update_run(run_id, status="running")
            for index, agent_id in enumerate(["investigator", "analyzer"]):
                store.save_checkpoint(run_id, index, agent_id, f"{agent_id} said", token_usage.empty_usage(), [])
            # Start the developer step so its journal gets the real starting
            # fingerprint, crashing at its first model call.
            manager = WorkflowManager(settings)
            provider = ScriptedDeveloper(crash_on_turn=0)
            manager.provider = provider
            with self.assertRaises(SimulatedCrash):
                manager._run_agent(run_id, "Fix the crash",
                                   {"investigator": "investigator said", "analyzer": "analyzer said"},
                                   WORKFLOWS["bugfix"], WORKFLOWS["bugfix"].steps[2], None, step_index=2)
            # Journal by hand: the model asked for write_file and an approval
            # was granted, but the crash came before "approval_decided".
            store.append_journal(run_id, 2, "developer", "model_result", {
                "turn": 0, "content": "Writing the file.", "usage": token_usage.empty_usage(),
                "tool_calls": [tool_call("c1", "write_file", {"path": "out.txt", "content": "hi\n"})]})
            store.append_journal(run_id, 2, "developer", "tool_started",
                                 {"turn": 0, "index": 0, "tool": "write_file", "arguments": {}})
            approval = store.create_approval(run_id, "developer", "write_file", {"path": "out.txt"})
            store.append_journal(run_id, 2, "developer", "approval_requested",
                                 {"turn": 0, "index": 0, "approval_id": approval["id"]})
            store.decide_approval(run_id, approval["id"], "approved")

            manager = self._restart(settings, ScriptedDeveloper())
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="ok"):
                manager.resume_run(run_id)
                detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual([a["action"] for a in detail["approvals"]], ["write_file", "run_command"])
            self.assertEqual((settings.workspace / "out.txt").read_text(encoding="utf-8"), "hi\n")

    def test_journal_from_a_changed_prompt_is_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="ok"):
                run_id = self._run_until_crash(settings, ScriptedDeveloper(crash_on_turn=2))
                with Store(settings.database)._connection() as conn:
                    conn.execute("UPDATE step_journal SET data_json = '{\"fingerprint\": \"old\"}' "
                                 "WHERE kind = 'step_started'")
                provider = ScriptedDeveloper()
                manager = self._restart(settings, provider)
                manager.resume_run(run_id)
                detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(provider.developer_turns, [0, 1, 2])
            self.assertTrue(any(e["type"] == "STEP_JOURNAL_DISCARDED" for e in detail["events"]))

    def test_cancel_during_approval_is_asked_again_after_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp)))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            deadline = time.time() + 10
            while time.time() < deadline:
                if any(a["status"] == "pending" for a in manager.get_run_detail(run["id"])["approvals"]):
                    break
                time.sleep(0.02)
            manager.cancel_run(run["id"])
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "cancelled")
            kinds = [e["kind"] for e in manager.store.list_journal(run["id"])]
            self.assertNotIn("tool_result", kinds)
            manager.resume_run(run["id"])
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(len(detail["approvals"]), 2)
            self.assertTrue((Path(tmp) / "workspace" / "AGENT_DEMO_OUTPUT.md").exists())


def git_out(root: Path, *args) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                          text=True).stdout


@unittest.skipUnless(HAS_GIT, "git is not installed")
class WorkspaceSnapshotTests(CrashTestCase):
    def _git_workspace(self, root: Path) -> Path:
        workspace = root / "workspace"
        make_git_repo(workspace)
        return workspace

    def test_snapshot_after_each_step_leaves_branch_index_and_files_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = self._git_workspace(root)
            (workspace / "notes.txt").write_text("my notes\n", encoding="utf-8")
            (workspace / "greet.py").write_text("# edited, not staged\n", encoding="utf-8")
            (workspace / ".env").write_text("AI_API_KEY=secret\n", encoding="utf-8")
            head = git_out(workspace, "rev-parse", "HEAD")
            branch = git_out(workspace, "symbolic-ref", "HEAD")
            staged = git_out(workspace, "ls-files", "-s")
            status = git_out(workspace, "status", "--porcelain")

            manager = WorkflowManager(self._settings(root))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual([s["step_index"] for s in detail["snapshots"]], [-1, 0, 1, 2, 3, 4])

            self.assertEqual(git_out(workspace, "rev-parse", "HEAD"), head)
            self.assertEqual(git_out(workspace, "symbolic-ref", "HEAD"), branch)
            self.assertEqual(git_out(workspace, "ls-files", "-s"), staged)
            # Only the developer's new file shows; nothing was staged or reset.
            self.assertEqual(sorted(git_out(workspace, "status", "--porcelain").splitlines()),
                             sorted(status.splitlines() + ["?? AGENT_DEMO_OUTPUT.md"]))
            self.assertNotIn("refs/agent-team", git_out(workspace, "branch", "-a"))

            ref = git_out(workspace, "rev-parse", f"refs/agent-team/runs/{run['id']}").strip()
            self.assertEqual(ref, detail["snapshots"][-1]["commit_sha"])
            before = git_out(workspace, "ls-tree", "-r", "--name-only", detail["snapshots"][0]["commit_sha"])
            after = git_out(workspace, "ls-tree", "-r", "--name-only", ref)
            self.assertNotIn("AGENT_DEMO_OUTPUT.md", before)
            self.assertIn("AGENT_DEMO_OUTPUT.md", after)
            self.assertIn("notes.txt", before)
            self.assertNotIn(".env", before + after)
            self.assertEqual(
                git_out(workspace, "show", f"{detail['snapshots'][0]['commit_sha']}:greet.py"),
                "# edited, not staged\n",
            )

    def test_resume_can_restore_the_last_clean_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = self._git_workspace(root)
            original = (workspace / "greet.py").read_text(encoding="utf-8")
            settings = self._settings(root)
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="ok"):
                # The developer overwrites greet.py, then the server dies.
                run_id = self._run_until_crash(
                    settings, ScriptedDeveloper(crash_on_turn=1, path="greet.py", content="broken\n"))
                self.assertEqual((workspace / "greet.py").read_text(encoding="utf-8"), "broken\n")
                (workspace / "stray" / "deep").mkdir(parents=True)
                (workspace / "stray" / "deep" / "half.txt").write_text("half\n", encoding="utf-8")
                (workspace / ".env").write_text("KEEP=1\n", encoding="utf-8")

                manager = self._restart(settings, ScriptedDeveloper(path="greet.py", content="fixed\n"))
                detail = manager.get_run_detail(run_id)
                self.assertEqual(detail["restore_point"]["agent_id"], "analyzer")
                manager.resume_run(run_id, restore_workspace=True)
                # Restored before the developer runs again.
                self.assertEqual((workspace / "greet.py").read_text(encoding="utf-8"), original)
                self.assertFalse((workspace / "stray").exists())
                self.assertEqual((workspace / ".env").read_text(encoding="utf-8"), "KEEP=1\n")
                detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual((workspace / "greet.py").read_text(encoding="utf-8"), "fixed\n")
            restored = [e for e in detail["events"] if e["type"] == "WORKSPACE_RESTORED"][0]["data"]
            self.assertEqual(restored["restored"], 1)
            self.assertEqual(restored["deleted"], 1)
            # The state before the restore was kept, so nothing is lost.
            self.assertEqual(git_out(workspace, "show", f"{restored['before_restore']}:greet.py"), "broken\n")
            # The step started over: its journal was dropped with the restore.
            self.assertEqual(manager.provider.developer_turns, [0, 1, 2])

    def test_non_git_workspace_skips_snapshots(self):
        from app.workflow import RunNotResumable

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="ok"):
                run_id = self._run_until_crash(settings, ScriptedDeveloper(crash_on_turn=2))
                manager = self._restart(settings, ScriptedDeveloper())
                detail = manager.get_run_detail(run_id)
                self.assertEqual(detail["snapshots"], [])
                self.assertIsNone(detail["restore_point"])
                self.assertTrue(any(e["type"] == "WORKSPACE_SNAPSHOT_SKIPPED" for e in detail["events"]))
                with self.assertRaises(RunNotResumable):
                    manager.resume_run(run_id, restore_workspace=True)
                manager.resume_run(run_id)
                self.assertEqual(wait_for_run(manager, run_id)["status"], "completed")

    def test_snapshots_can_be_turned_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = self._git_workspace(root)
            manager = WorkflowManager(self._settings(root, snapshots=False))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["snapshots"], [])
            self.assertFalse(any(e["type"].startswith("WORKSPACE_") for e in detail["events"]))
            self.assertEqual(git_out(workspace, "for-each-ref", "refs/agent-team"), "")


class AutoResumeTests(CrashTestCase):
    def test_interrupted_runs_resume_on_startup_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp), auto_resume=True)
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="ok"):
                run_id = self._run_until_crash(settings, ScriptedDeveloper(crash_on_turn=2))
                manager = self._restart(settings, ScriptedDeveloper())
                self.assertEqual(manager.interrupted_on_start, [run_id])
                self.assertEqual(manager.resume_interrupted_runs(), [run_id])
                detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            resumed = [e for e in detail["events"] if e["type"] == "RUN_RESUMED"][0]
            self.assertTrue(resumed["data"]["auto"])
            self.assertFalse(resumed["data"]["restored_workspace"])

    def test_auto_resume_stops_after_the_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp), auto_resume=True, auto_resume_max=1)
            store = Store(settings.database)
            run_id = store.create_run("Fix the crash", "bugfix")["id"]
            store.update_run(run_id, status="running")
            store.add_event(run_id, "RUN_RESUMED", "resumed", data={"auto": True})
            manager = WorkflowManager(settings)
            self.assertEqual(manager.resume_interrupted_runs(), [])
            detail = manager.get_run_detail(run_id)
            self.assertEqual(detail["status"], "interrupted")
            self.assertTrue(detail["resumable"])
            skipped = [e for e in detail["events"] if e["type"] == "AUTO_RESUME_SKIPPED"]
            self.assertEqual(len(skipped), 1)

    def test_settings_are_read_from_environment(self):
        env = {"AGENT_AUTO_RESUME": "1", "AGENT_AUTO_RESUME_MAX": "5", "AGENT_SNAPSHOTS": "0"}
        with mock.patch.dict(os.environ, env):
            settings = Settings.from_env()
        self.assertTrue(settings.auto_resume)
        self.assertEqual(settings.auto_resume_max, 5)
        self.assertFalse(settings.snapshots)
        defaults = Settings()
        self.assertFalse(defaults.auto_resume)
        self.assertTrue(defaults.snapshots)

    def test_resume_endpoint_checks_restore_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            settings = self._settings(root, port=port)
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="ok"):
                run_id = self._run_until_crash(settings, ScriptedDeveloper(crash_on_turn=2))
                manager = self._restart(settings, ScriptedDeveloper())
                server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(manager, settings))
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    def post(body):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                        conn.request("POST", f"/api/runs/{run_id}/resume", body=json.dumps(body),
                                     headers={"Host": f"127.0.0.1:{port}",
                                              "Content-Type": "application/json"})
                        response = conn.getresponse()
                        response.read()
                        conn.close()
                        return response.status

                    self.assertEqual(post({"restore_workspace": "yes"}), 400)
                    # No snapshot: the workspace is not a git repository.
                    self.assertEqual(post({"restore_workspace": True}), 409)
                    self.assertEqual(post({"restore_workspace": False}), 200)
                    self.assertEqual(wait_for_run(manager, run_id)["status"], "completed")
                finally:
                    server.shutdown()
                    server.server_close()


if __name__ == "__main__":
    unittest.main()


# --- Command policy and Docker sandbox ---------------------------------------

from app.sandbox import (
    CommandPolicy, CommandRefused, DockerConfig, DockerSandbox, RunSandbox, network_option,
    program_name,
)
from app.tools import find_secret_paths


class FakeDocker:
    """Records docker commands and answers them like a working Docker."""

    def __init__(self, exec_result=None, exec_timeout=False):
        self.calls: list[list[str]] = []
        self.exec_result = exec_result or subprocess.CompletedProcess([], 0, "tests ok\n", "")
        self.exec_timeout = exec_timeout

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        sub = args[1]
        if sub == "version":
            return subprocess.CompletedProcess(args, 0, "27.0.0\n", "")
        if sub == "exec":
            if self.exec_timeout:
                raise subprocess.TimeoutExpired(args, kwargs.get("timeout"))
            return self.exec_result
        if sub == "ps":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def of(self, sub):
        return [call for call in self.calls if call[1] == sub]


class CommandPolicyTests(unittest.TestCase):
    def check(self, command, policy=None, workspace=None, check_paths=True):
        from app.tools import split_command
        root = workspace or Path(tempfile.gettempdir())
        (policy or CommandPolicy()).check(split_command(command, windows=False), root, check_paths)

    def test_program_names_ignore_folder_suffix_and_version(self):
        self.assertEqual(program_name("/usr/bin/python3.12"), "python")
        self.assertEqual(program_name(r"C:\Python312\python.exe"), "python")
        self.assertEqual(program_name("npm.cmd"), "npm")
        self.assertEqual(program_name("./gradlew"), "gradlew")

    def test_default_lists(self):
        for command in ("python -m pytest", "pytest -q", "npm test", "git status", "git log -5"):
            self.check(command)
        for command in ("bash -c id", "sh x.sh", "curl https://example.com", "sudo ls",
                        "git push origin main", "git --no-pager push", "npm publish",
                        "powershell -c x", "rustup update"):
            with self.assertRaises(CommandRefused, msg=command):
                self.check(command)

    def test_git_options_that_run_programs_or_leave_the_workspace_are_refused(self):
        for command in ("git -c core.pager=x log", "git -C .. status", "git --git-dir=x log",
                        "git --exec-path=x status"):
            with self.assertRaises(CommandRefused, msg=command):
                self.check(command)

    def test_lists_can_be_extended_replaced_or_opened(self):
        extended = CommandPolicy.parse("+rustup", None)
        self.check("rustup update", extended)
        self.check("python x.py", extended)
        replaced = CommandPolicy.parse("pytest", None)
        self.check("pytest", replaced)
        with self.assertRaises(CommandRefused):
            self.check("python x.py", replaced)
        anything = CommandPolicy.parse("*", None)
        self.check("rustup update", anything)
        with self.assertRaises(CommandRefused):
            self.check("bash -c id", anything)  # the deny list still applies
        no_push = CommandPolicy.parse(None, "+git commit")
        with self.assertRaises(CommandRefused):
            self.check("git commit -m x", no_push)
        with self.assertRaises(CommandRefused):
            self.check("git push", no_push)
        with mock.patch.dict(os.environ, {"AGENT_COMMAND_ALLOW": "+rustup", "AGENT_COMMAND_DENY": "+make"}):
            settings = Settings.from_env()
        self.check("rustup update", settings.command_policy())
        with self.assertRaises(CommandRefused):
            self.check("make all", settings.command_policy())

    def test_arguments_outside_the_workspace_are_refused_on_the_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            for command in ("cat /etc/passwd", "cat ../secret.txt", "cat src/../../x",
                            "cat ~/.ssh/id_rsa", "ls --dir=/etc/ssh", "./../../bin/ls"):
                with self.assertRaises(CommandRefused, msg=command):
                    self.check(command, workspace=root)
            inside = (root / "src").resolve().as_posix()
            for command in ("cat src/../README.md", f"ls {inside}", "pip download https://example.com/x",
                            "python -c print(1)", "ls -la"):
                self.check(command, workspace=root)
            # Inside the container those paths are the container's own.
            self.check("cat /etc/os-release", workspace=root, check_paths=False)

    def test_dot_git_is_refused_everywhere(self):
        for check_paths in (True, False):
            with self.assertRaises(CommandRefused):
                self.check("cp hook .git/hooks/pre-commit", check_paths=check_paths)
        self.check("cat .gitignore")

    def test_refused_command_is_not_shown_for_approval(self):
        asked = []
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(Path(tmp), approval_callback=lambda *a: asked.append(a) or True)
            with self.assertRaises(ToolError) as caught:
                executor.execute("developer", "run_command", {"command": "curl https://example.com"})
            self.assertIn("Command refused", str(caught.exception))
            self.assertEqual(asked, [])
            executor.execute("developer", "run_command", {"command": f'"{sys.executable}" -c "print(1)"'})
            self.assertEqual(asked[0][2]["sandbox"], "host")


class SandboxSettingsTests(unittest.TestCase):
    def test_defaults_and_environment(self):
        settings = Settings()
        self.assertEqual(settings.sandbox, "host")
        self.assertEqual(settings.command_timeout_seconds, 120)
        env = {
            "AGENT_SANDBOX": "docker", "AGENT_SANDBOX_REQUIRE": "1", "AGENT_SANDBOX_IMAGE": "node:22",
            "AGENT_SANDBOX_NETWORK": "on", "AGENT_SANDBOX_MEMORY": "2g", "AGENT_SANDBOX_CPUS": "2",
            "AGENT_SANDBOX_PIDS": "100", "AGENT_COMMAND_TIMEOUT": "30",
        }
        with mock.patch.dict(os.environ, env):
            settings = Settings.from_env()
        self.assertEqual(
            (settings.sandbox, settings.sandbox_require, settings.sandbox_image, settings.sandbox_network,
             settings.sandbox_memory, settings.sandbox_cpus, settings.sandbox_pids,
             settings.command_timeout_seconds),
            ("docker", True, "node:22", "bridge", "2g", "2", 100, 30),
        )
        self.assertEqual(settings.public_dict()["sandbox"], "docker")
        with mock.patch.dict(os.environ, {"AGENT_SANDBOX": "vm"}):
            with self.assertRaises(ValueError):
                Settings.from_env()

    def test_network_option(self):
        self.assertEqual(network_option(None), "none")
        self.assertEqual(network_option("off"), "none")
        self.assertEqual(network_option("1"), "bridge")
        self.assertEqual(network_option("my-net"), "my-net")


class DockerSandboxTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("app.sandbox._which", return_value="/usr/bin/docker")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _workspace(self, root: Path) -> Path:
        (root / ".git").mkdir()
        (root / ".ssh").mkdir()
        (root / "node_modules" / "pkg").mkdir(parents=True)
        (root / "node_modules" / "pkg" / ".env").write_text("x", encoding="utf-8")
        (root / "config").mkdir()
        for name in (".env", ".env.example", "config/deploy.key", "app.py"):
            (root / name).write_text("x", encoding="utf-8")
        return root

    def test_secret_paths_found_for_hiding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._workspace(Path(tmp))
            self.assertEqual(
                find_secret_paths(root),
                [(".env", False), (".ssh", True), ("config/deploy.key", False)],
            )

    def test_container_is_isolated_and_limited(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._workspace(Path(tmp))
            docker = FakeDocker()
            sandbox = DockerSandbox(root, DockerConfig(user="1000:1000"), "run1", "db1", docker,
                                    hidden_paths=lambda: find_secret_paths(root))
            with mock.patch.dict(os.environ, {"AI_API_KEY": "sk-never"}):
                sandbox.start()
            run = docker.of("run")[0]
            text = " ".join(run)
            pairs = {(run[i], run[i + 1]) for i in range(len(run) - 1)}
            for pair in [("--network", "none"), ("--user", "1000:1000"), ("--memory", "1g"),
                         ("--cpus", "1"), ("--pids-limit", "256"), ("--cap-drop", "ALL"),
                         ("--security-opt", "no-new-privileges"), ("--workdir", "/workspace"),
                         ("--label", "agent-team.db=db1")]:
                self.assertIn(pair, pairs)
            self.assertIn(f"type=bind,source={root.resolve()},target=/workspace", text)
            self.assertIn(f"source={(root / '.git').resolve()},target=/workspace/.git,readonly", text)
            self.assertIn("type=tmpfs,target=/workspace/.ssh", text)
            self.assertIn("target=/workspace/.env,readonly", text)
            self.assertIn("target=/workspace/config/deploy.key,readonly", text)
            self.assertNotIn("/workspace/.env.example", text)
            self.assertNotIn("sk-never", text)
            self.assertNotIn("AI_API_KEY", text)
            self.assertEqual(run[-2:], ["python:3.12-slim", "infinity"])
            sandbox.stop()
            self.assertEqual(docker.of("rm")[-1][-1], run[run.index("--name") + 1])

    def test_commands_run_with_docker_exec(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docker = FakeDocker()
            events = []
            sandbox = RunSandbox("docker", root, "run1", runner=docker, on_event=lambda *e: events.append(e))
            asked = []
            executor = ToolExecutor(root, lambda *a: asked.append(a) or True, sandbox=sandbox)
            output = executor.execute("developer", "run_command", {"command": "python -m pytest -q"})
            self.assertEqual(output, "exit_code=0\ntests ok")
            self.assertEqual(asked[0][2], {"command": "python -m pytest -q", "sandbox": "docker"})
            exec_call = docker.of("exec")[0]
            container = sandbox.docker.container
            self.assertEqual(exec_call[1:], ["exec", "--workdir", "/workspace", container,
                                             "python", "-m", "pytest", "-q"])
            executor.execute("developer", "run_command", {"command": "./tools/gradlew build"})
            self.assertEqual(docker.of("exec")[1][5:], ["/workspace/tools/gradlew", "build"])
            # Paths outside the workspace do not exist in the container, so they are not refused.
            executor.execute("developer", "run_command", {"command": "cat /etc/os-release"})
            self.assertEqual(len(docker.of("run")), 1)  # one container for the run
            sandbox.close()
            self.assertEqual([e[0] for e in events], ["SANDBOX_STARTED", "SANDBOX_STOPPED"])

    def test_timeout_removes_the_container_and_the_next_command_gets_a_new_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docker = FakeDocker(exec_timeout=True)
            events = []
            sandbox = RunSandbox("docker", root, "run1", runner=docker, on_event=lambda *e: events.append(e))
            executor = ToolExecutor(root, lambda *a: True, sandbox=sandbox, command_timeout_seconds=3)
            with self.assertRaises(ToolError) as caught:
                executor.execute("developer", "run_command", {"command": "pytest"})
            self.assertIn("timed out after 3 seconds", str(caught.exception))
            self.assertEqual(len(docker.of("rm")), 1)
            self.assertIsNone(sandbox.docker.container)
            docker.exec_timeout = False
            executor.execute("developer", "run_command", {"command": "pytest"})
            self.assertEqual(len(docker.of("run")), 2)
            self.assertEqual(events[1][2], {"reason": "timeout"})

    def test_without_docker_commands_fall_back_to_the_host_with_a_message(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("app.sandbox._which", return_value=None):
            root = Path(tmp)
            events = []
            sandbox = RunSandbox("docker", root, "run1", on_event=lambda *e: events.append(e))
            asked = []
            executor = ToolExecutor(root, lambda *a: asked.append(a) or True, sandbox=sandbox)
            output = executor.execute(
                "developer", "run_command", {"command": f'"{sys.executable}" -c "print(6*7)"'}
            )
            self.assertIn("42", output)
            self.assertEqual(asked[0][2]["sandbox"], "host")
            self.assertEqual(events[0][0], "SANDBOX_UNAVAILABLE")
            self.assertIn("not installed", events[0][1])
            # Back on the host, the path check applies again.
            with self.assertRaises(ToolError):
                executor.execute("developer", "run_command", {"command": "cat /etc/passwd"})

    def test_require_refuses_commands_without_docker(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("app.sandbox._which", return_value=None):
            sandbox = RunSandbox("docker", Path(tmp), "run1", require=True)
            asked = []
            executor = ToolExecutor(Path(tmp), lambda *a: asked.append(a) or True, sandbox=sandbox)
            with self.assertRaises(ToolError) as caught:
                executor.execute("developer", "run_command", {"command": "pytest"})
            self.assertIn("AGENT_SANDBOX_REQUIRE", str(caught.exception))
            self.assertEqual(asked, [])

    def test_docker_that_is_not_running_counts_as_unavailable(self):
        def stopped(args, **kwargs):
            return subprocess.CompletedProcess(args, 1, "", "Cannot connect to the Docker daemon")
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = DockerSandbox(Path(tmp), DockerConfig(), "run1", runner=stopped)
            self.assertIn("not running", sandbox.unavailable_reason())

    def test_leftover_containers_of_this_database_are_removed(self):
        docker = FakeDocker()
        docker_ps = subprocess.CompletedProcess([], 0, "abc\ndef\n", "")

        def runner(args, **kwargs):
            docker.calls.append(list(args))
            return docker_ps if args[1] == "ps" else subprocess.CompletedProcess(args, 0, "", "")
        self.assertEqual(DockerSandbox.remove_leftovers(DockerConfig(), "db1", runner), 2)
        self.assertIn("label=agent-team.db=db1", docker.of("ps")[0])
        self.assertEqual(docker.of("rm")[0][-2:], ["abc", "def"])


class WorkflowSandboxTests(CrashTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("app.sandbox._which", return_value="/usr/bin/docker")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_run_uses_one_container_and_removes_it_at_the_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            docker = FakeDocker()
            settings = self._settings(Path(tmp), sandbox="docker", snapshots=False)
            manager = WorkflowManager(settings, docker_runner=docker)
            manager.provider = ScriptedDeveloper()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed")
            command = [a for a in detail["approvals"] if a["action"] == "run_command"][0]
            self.assertEqual(command["payload"]["sandbox"], "docker")
            types = [e["type"] for e in detail["events"]]
            self.assertIn("SANDBOX_STARTED", types)
            self.assertLess(types.index("SANDBOX_STARTED"), types.index("SANDBOX_STOPPED"))
            self.assertEqual(len(docker.of("run")), 1)
            self.assertEqual(len(docker.of("rm")), 1)
            self.assertEqual(manager._sandboxes, {})

    def test_crash_and_resume_get_a_fresh_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            docker = FakeDocker()
            settings = self._settings(Path(tmp), sandbox="docker", snapshots=False)
            provider = ScriptedDeveloper(crash_on_turn=2)
            manager = WorkflowManager(settings, docker_runner=docker)
            manager.provider = provider
            run = manager.create_run("Fix the crash", workflow="bugfix")
            deadline = time.time() + 15
            while time.time() < deadline:
                for approval in manager.get_run_detail(run["id"])["approvals"]:
                    if approval["status"] == "pending":
                        manager.decide_approval(run["id"], approval["id"], "approved")
                with manager._lock:
                    if run["id"] not in manager._active:
                        break
                time.sleep(0.02)
            self.assertEqual(len(docker.of("rm")), 1)  # removed even though the thread crashed
            restarted = self._restart(settings, provider)
            restarted.docker_runner = docker
            restarted.resume_run(run["id"])
            detail = wait_for_run(restarted, run["id"])
            self.assertEqual(detail["status"], "completed")
            replayed = [e["data"]["tool"] for e in detail["events"] if e["type"] == "TOOL_CALL_REPLAYED"]
            self.assertEqual(replayed, ["write_file", "run_command"])
            self.assertEqual(len(docker.of("exec")), 1)  # the command was not run again


@unittest.skipUnless(
    os.getenv("AGENT_TEST_DOCKER") == "1", "set AGENT_TEST_DOCKER=1 to test with a real Docker"
)
class RealDockerTests(unittest.TestCase):
    """Runs commands in a real container. Needs Docker running and the image
    (AGENT_SANDBOX_IMAGE, default python:3.12-slim) pulled or pullable."""

    def test_real_container(self):
        image = os.getenv("AGENT_SANDBOX_IMAGE") or "python:3.12-slim"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if os.name != "nt":
                os.chmod(root, 0o777)
            (root / "hello.py").write_text(
                "import os, socket\n"
                "print('cwd', os.getcwd())\n"
                "print('key', os.environ.get('AI_API_KEY', 'MISSING'))\n"
                "print('home', sorted(os.listdir('/home')))\n"
                "print('env', open('.env').read() or 'EMPTY')\n"
                "try:\n"
                "    socket.create_connection(('1.1.1.1', 53), timeout=3); print('net', 'ON')\n"
                "except OSError:\n"
                "    print('net', 'OFF')\n"
                "open('made.txt', 'w').write('ok')\n",
                encoding="utf-8",
            )
            (root / ".env").write_text("AI_API_KEY=needle\n", encoding="utf-8")
            sandbox = RunSandbox("docker", root, f"test{os.getpid()}", config=DockerConfig(image=image),
                                 hidden_paths=lambda: find_secret_paths(root))
            executor = ToolExecutor(root, lambda *a: True, sandbox=sandbox)
            try:
                with mock.patch.dict(os.environ, {"AI_API_KEY": "sk-never"}):
                    output = executor.execute("developer", "run_command", {"command": "python hello.py"})
            finally:
                sandbox.close()
            self.assertTrue(output.startswith("exit_code=0"), output)
            for line in ("cwd /workspace", "key MISSING", "env EMPTY", "net OFF"):
                self.assertIn(line, output)
            self.assertNotIn("needle", output)
            self.assertEqual((root / "made.txt").read_text(encoding="utf-8"), "ok")
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), "AI_API_KEY=needle\n")


class WriteDiffTests(unittest.TestCase):
    """The write_file approval shows a diff against the file as it is now."""

    def _ask(self, workspace: Path, path: str, content: str):
        asked = []

        def approve(agent_id, action, payload):
            asked.append(payload)
            return False

        executor = ToolExecutor(workspace, approval_callback=approve)
        executor.execute("developer", "write_file", {"path": path, "content": content})
        self.assertEqual(len(asked), 1)
        return asked[0]

    def test_new_file_is_shown_as_all_added(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._ask(Path(tmp), "pkg/new.py", "a = 1\nb = 2\n")
            diff = payload["diff"]
            self.assertTrue(diff["new_file"])
            self.assertEqual((diff["added"], diff["removed"]), (2, 0))
            self.assertIn("--- /dev/null", diff["text"])
            self.assertIn("+++ b/pkg/new.py", diff["text"])
            self.assertIn("+b = 2\n", diff["text"])
            # The full content is still there.
            self.assertEqual(payload["content"], "a = 1\nb = 2\n")
            self.assertFalse((Path(tmp) / "pkg").exists())

    def test_changed_file_shows_only_what_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = "".join(f"line {i}\n" for i in range(1, 51))
            (Path(tmp) / "notes.txt").write_text(old, encoding="utf-8")
            new = old.replace("line 25\n", "line twenty-five\n")
            diff = self._ask(Path(tmp), "notes.txt", new)["diff"]
            self.assertFalse(diff["new_file"])
            self.assertFalse(diff["unchanged"])
            self.assertEqual((diff["added"], diff["removed"]), (1, 1))
            self.assertIn("--- a/notes.txt", diff["text"])
            self.assertIn("-line 25\n+line twenty-five\n", diff["text"])
            self.assertIn(" line 22\n", diff["text"])
            self.assertNotIn("line 10\n", diff["text"])
            self.assertNotIn("line 40\n", diff["text"])

    def test_same_content_is_marked_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "same.txt").write_text("x\n", encoding="utf-8")
            diff = self._ask(Path(tmp), "same.txt", "x\n")["diff"]
            self.assertTrue(diff["unchanged"])
            self.assertEqual(diff["text"], "")

    def test_missing_final_newline_is_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.txt").write_text("x\n", encoding="utf-8")
            diff = self._ask(Path(tmp), "a.txt", "x\ny")["diff"]
            self.assertIn("+y\n\\ No newline at end of file\n", diff["text"])

    def test_long_diff_is_cut_but_counted_and_content_kept(self):
        from app.diffs import DIFF_MAX_LINES

        with tempfile.TemporaryDirectory() as tmp:
            content = "".join(f"row {i}\n" for i in range(DIFF_MAX_LINES * 2))
            payload = self._ask(Path(tmp), "big.txt", content)
            diff = payload["diff"]
            self.assertTrue(diff["truncated"])
            self.assertEqual(diff["added"], DIFF_MAX_LINES * 2)
            self.assertEqual(len(diff["text"].splitlines()), DIFF_MAX_LINES)
            self.assertEqual(diff["omitted_lines"], DIFF_MAX_LINES * 2 + 3 - DIFF_MAX_LINES)
            self.assertEqual(payload["content"], content)

    def test_current_content_of_a_secret_file_is_not_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("API_KEY=old-secret-value\n", encoding="utf-8")
            diff = self._ask(Path(tmp), ".env", "API_KEY=changeme\n")["diff"]
            self.assertNotIn("old-secret-value", json.dumps(diff))
            self.assertIn("Secret file", diff["note"])
            self.assertEqual((diff["added"], diff["removed"]), (1, 0))

    def test_binary_file_is_not_diffed(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0")
            diff = self._ask(Path(tmp), "logo.png", "text\n")["diff"]
            self.assertIn("binary", diff["note"])
            self.assertEqual(diff["removed"], 0)

    @unittest.skipIf(os.name == "nt", "Windows writes CRLF itself")
    def test_crlf_to_lf_is_noted(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "w.txt").write_bytes(b"a\r\nb\r\n")
            diff = self._ask(Path(tmp), "w.txt", "a\nb\n")["diff"]
            self.assertFalse(diff["unchanged"])
            self.assertIn("CRLF", diff["note"])

    def test_refused_paths_are_never_shown_for_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "folder").mkdir()
            (root / "file.txt").write_text("x", encoding="utf-8")
            asked = []
            executor = ToolExecutor(root, approval_callback=lambda *args: asked.append(args) or True)
            for path in ("../outside.txt", ".git/config", "folder", ".", "file.txt/child.txt"):
                with self.assertRaises(ToolError, msg=path):
                    executor.execute("developer", "write_file", {"path": path, "content": "x"})
            with self.assertRaises(ToolError):
                executor.execute("developer", "write_file", {"path": "a.txt", "content": 5})
            self.assertEqual(asked, [])

    def test_approved_write_still_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(Path(tmp), approval_callback=lambda *_: True)
            executor.execute("developer", "write_file", {"path": "sub/a.txt", "content": "hi\n"})
            self.assertEqual((Path(tmp) / "sub" / "a.txt").read_text(encoding="utf-8"), "hi\n")

    def test_dashboard_draws_the_diff(self):
        from app.dashboard import DASHBOARD_HTML

        self.assertIn("approvalBody(a)", DASHBOARD_HTML)
        self.assertIn('class="diff"', DASHBOARD_HTML)
        self.assertIn("Toàn bộ nội dung mới", DASHBOARD_HTML)


class TimingSummaryTests(unittest.TestCase):
    def test_summary_adds_up_and_lists_slowest_first(self):
        from app import timing

        events = [
            {"id": 1, "type": "MODEL_CALL_FINISHED", "agent_id": "po",
             "data": {"turn": 0, "duration_ms": 1200, "retry_wait_ms": 0}},
            {"id": 2, "type": "MODEL_CALL_FINISHED", "agent_id": "developer",
             "data": {"turn": 0, "duration_ms": 5000, "retry_wait_ms": 2000, "attempts": 2}},
            {"id": 3, "type": "TOOL_CALL_FINISHED", "agent_id": "developer",
             "data": {"tool": "run_command", "turn": 0, "duration_ms": 3000, "approval_wait_ms": 60000}},
            {"id": 4, "type": "TOOL_CALL_ERROR", "agent_id": "developer",
             "data": {"tool": "read_file", "turn": 0, "duration_ms": 4, "approval_wait_ms": None}},
            {"id": 5, "type": "TOOL_CALL_REPLAYED", "agent_id": "developer",
             "data": {"tool": "write_file"}},
            {"id": 6, "type": "AGENT_FINISHED", "agent_id": "developer",
             "data": {"timing": {"wall_ms": 68100}}},
        ]
        summary = timing.summarize(events)
        dev = summary["agents"]["developer"]
        self.assertEqual((dev["model_ms"], dev["model_calls"]), (5000, 1))
        self.assertEqual((dev["tool_ms"], dev["tool_calls"]), (3004, 2))
        self.assertEqual(dev["approval_wait_ms"], 60000)
        self.assertEqual(dev["retry_wait_ms"], 2000)
        self.assertEqual(dev["active_ms"], 8004)
        self.assertEqual(dev["step_ms"], 68100)
        self.assertIsNone(summary["agents"]["po"]["step_ms"])
        self.assertEqual(summary["total"]["active_ms"], 9204)
        self.assertEqual(summary["total"]["model_calls"], 2)
        self.assertEqual([c["duration_ms"] for c in summary["slowest"]], [5000, 3000, 1200, 4])
        self.assertEqual(summary["slowest"][1]["tool"], "run_command")
        self.assertTrue(summary["slowest"][3]["error"])
        self.assertEqual(len(timing.summarize(events, limit=2)["slowest"]), 2)


class TokenSpeedTests(unittest.TestCase):
    def test_one_call(self):
        from app import speed

        call = speed.call_speed({
            "duration_ms": 9000, "retry_wait_ms": 5000, "attempt_ms": 2000,
            "first_data_ms": 500, "streaming": True,
            "usage": {"input_tokens": 900, "output_tokens": 200, "estimated": False},
        })
        # Retry waits and failed attempts are left out: 200 tokens in 2 s.
        self.assertEqual(call["call_ms"], 2000)
        self.assertEqual(call["tokens_per_second"], 100.0)
        self.assertEqual(call["first_token_ms"], 500)
        # The answer itself: 200 tokens in the 1.5 s after the first token.
        self.assertEqual(call["generation_tokens_per_second"], 133.3)
        self.assertFalse(call["estimated"])

    def test_older_events_and_calls_without_streaming(self):
        from app import speed

        # Written before attempt_ms existed: the retry wait is still left out.
        old = speed.call_speed({"duration_ms": 3000, "retry_wait_ms": 1000, "first_data_ms": 400,
                                "streaming": True, "usage": {"output_tokens": 50, "estimated": True}})
        self.assertEqual((old["call_ms"], old["tokens_per_second"]), (2000, 25.0))
        self.assertTrue(old["estimated"])
        # Without streaming the first data is the whole answer, not a first token.
        whole = speed.call_speed({"attempt_ms": 1000, "first_data_ms": 990, "streaming": False,
                                  "usage": {"output_tokens": 10}})
        self.assertIsNone(whole["first_token_ms"])
        self.assertIsNone(whole["generation_tokens_per_second"])
        self.assertEqual(whole["tokens_per_second"], 10.0)
        # Too short to measure (a mock call), and a call with no data at all.
        self.assertIsNone(speed.call_speed({"attempt_ms": 3, "usage": {"output_tokens": 40}})["tokens_per_second"])
        self.assertIsNone(speed.call_speed({})["tokens_per_second"])

    def test_summary_per_agent_model_and_run(self):
        from app import speed

        def call(agent, model, out, ms, first=None, estimated=False):
            return {"type": "MODEL_CALL_FINISHED", "agent_id": agent, "data": {
                "attempt_ms": ms, "duration_ms": ms, "first_data_ms": first,
                "streaming": first is not None, "model": model,
                "usage": {"output_tokens": out, "estimated": estimated}}}

        events = [
            call("po", "openai:fast", 100, 1000, first=200),
            call("po", "openai:fast", 300, 2000, first=1000),
            call("developer", "anthropic:big", 90, 3000, estimated=True),
            call("qa", "openai:fast", 5, 10),
            {"type": "TOOL_CALL_FINISHED", "agent_id": "po", "data": {"duration_ms": 50}},
            {"type": "MODEL_CALL_FINISHED", "agent_id": None, "data": {"attempt_ms": 100}},
        ]
        summary = speed.summarize(events)
        po = summary["agents"]["po"]
        # Summed tokens over summed time, not an average of the two rates.
        self.assertEqual((po["output_tokens"], po["model_ms"], po["model_calls"]), (400, 3000, 2))
        self.assertEqual(po["tokens_per_second"], 133.3)
        self.assertEqual((po["streamed_calls"], po["first_token_ms"]), (2, 600))
        self.assertEqual(po["generation_tokens_per_second"], 222.2)  # 400 tokens in 1.8 s
        self.assertFalse(po["estimated"])
        self.assertNotIn("_first_ms", po)
        dev = summary["agents"]["developer"]
        self.assertEqual(dev["tokens_per_second"], 30.0)
        self.assertIsNone(dev["first_token_ms"])
        self.assertTrue(dev["estimated"])
        self.assertIsNone(summary["agents"]["qa"]["tokens_per_second"])
        fast = summary["by_model"]["openai:fast"]
        self.assertEqual((fast["output_tokens"], fast["model_ms"]), (405, 3010))
        self.assertEqual(set(summary["by_model"]), {"openai:fast", "anthropic:big"})
        total = summary["total"]
        self.assertEqual((total["output_tokens"], total["model_ms"], total["model_calls"]), (495, 6010, 4))
        self.assertEqual(total["tokens_per_second"], 82.4)
        self.assertTrue(total["estimated"])
        self.assertIsNone(speed.summarize([])["total"]["tokens_per_second"])

    def test_dashboard_shows_tokens_per_second(self):
        from app.dashboard import DASHBOARD_HTML

        self.assertIn("speedHtml(speeds[a.id])", DASHBOARD_HTML)
        self.assertIn("speedHtml(speeds.total", DASHBOARD_HTML)
        self.assertIn("speedByModelHtml(speeds.by_model)", DASHBOARD_HTML)
        self.assertIn("tokens/s", DASHBOARD_HTML)
        self.assertIn("token đầu", DASHBOARD_HTML)


class StreamingWithUsage:
    """Mock team that streams slowly and reports usage; one call fails first."""

    def __init__(self, fail_first=True):
        from app.provider import MockProvider

        self.mock = MockProvider()
        self.fail_first = fail_first

    def chat(self, messages, tools=None, on_activity=None):
        import dataclasses
        from app.provider import ProviderError

        if self.fail_first:
            self.fail_first = False
            time.sleep(0.2)
            raise ProviderError("stream cut off", retryable=True)
        # Windows clocks tick in steps of about 16 ms, so the sleeps are long.
        if on_activity:
            on_activity(0, True)
        time.sleep(0.04)
        if on_activity:
            on_activity(10, True)
        time.sleep(0.12)
        result = self.mock.chat(messages, tools)
        return dataclasses.replace(
            result, usage={"input_tokens": 500, "output_tokens": 30, "estimated": False}
        )


class WorkflowTokenSpeedTests(CrashTestCase):
    def test_tokens_per_second_in_events_and_run_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp)))
            manager.provider = StreamingWithUsage()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))

            calls = [e for e in detail["events"] if e["type"] == "MODEL_CALL_FINISHED"]
            first = calls[0]["data"]
            self.assertEqual(first["attempts"], 2)
            # Only the attempt that answered counts, not the failed one.
            self.assertGreaterEqual(first["attempt_ms"], 120)
            self.assertGreaterEqual(first["duration_ms"] - first["retry_wait_ms"] - first["attempt_ms"], 150)
            for event in calls:
                data = event["data"]
                self.assertLessEqual(data["attempt_ms"], data["duration_ms"])
                self.assertEqual(data["speed"]["output_tokens"], 30)
                self.assertIsNotNone(data["speed"]["tokens_per_second"])
                self.assertLess(data["speed"]["tokens_per_second"], 30 * 1000 / 120)
                self.assertGreaterEqual(data["speed"]["first_token_ms"], 20)
                self.assertGreater(data["speed"]["generation_tokens_per_second"],
                                   data["speed"]["tokens_per_second"])
                self.assertFalse(data["speed"]["estimated"])

            speeds = detail["token_speed"]
            total = speeds["total"]
            self.assertEqual(total["model_calls"], len(calls))
            self.assertEqual(total["output_tokens"], 30 * len(calls))
            self.assertEqual(total["model_ms"], sum(e["data"]["attempt_ms"] for e in calls))
            self.assertEqual(total["streamed_calls"], len(calls))
            self.assertFalse(total["estimated"])
            self.assertIn("developer", speeds["agents"])
            self.assertEqual(list(speeds["by_model"]), ["mock"])
            self.assertEqual(speeds["by_model"]["mock"]["model_calls"], len(calls))

    def test_estimated_counts_give_an_estimated_speed(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp)))
            manager.provider = SlowDeveloper()
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="tests passed"):
                run = manager.create_run("Fix the crash", workflow="bugfix")
                detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            developer = detail["token_speed"]["agents"]["developer"]
            self.assertTrue(developer["estimated"])
            self.assertIsNotNone(developer["tokens_per_second"])
            # The mock team answers in about 0 ms: too short to measure.
            self.assertIsNone(detail["token_speed"]["agents"]["investigator"]["tokens_per_second"])


class SlowDeveloper(ScriptedDeveloper):
    """ScriptedDeveloper whose developer model calls take ``delay`` seconds."""

    def __init__(self, delay=0.05, **kwargs):
        super().__init__(**kwargs)
        self.delay = delay

    def chat(self, messages, tools=None, on_activity=None):
        if agent_of(messages) == "developer":
            time.sleep(self.delay)
            if on_activity:
                on_activity(10, True)
        return super().chat(messages, tools, on_activity)


class WorkflowTimingTests(CrashTestCase):
    def test_model_tool_and_step_times_are_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))

            def slow_command(executor, command):
                time.sleep(0.05)
                return "tests passed"

            manager = WorkflowManager(settings)
            manager.provider = SlowDeveloper()
            with mock.patch.object(ToolExecutor, "_tool_run_command", autospec=True, side_effect=slow_command):
                run = manager.create_run("Fix the crash", workflow="bugfix")
                deadline = time.time() + 15
                while time.time() < deadline:
                    detail = manager.get_run_detail(run["id"])
                    pending = [a for a in detail["approvals"] if a["status"] == "pending"]
                    if pending:
                        time.sleep(0.3)  # the user takes a moment
                        manager.decide_approval(run["id"], pending[0]["id"], "approved")
                    if detail["status"] in {"completed", "failed", "cancelled"}:
                        break
                    time.sleep(0.02)
            detail = manager.get_run_detail(run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))

            model = [e for e in detail["events"]
                     if e["type"] == "MODEL_CALL_FINISHED" and e["agent_id"] == "developer"]
            self.assertEqual([e["data"]["turn"] for e in model], [0, 1, 2])
            for event in model:
                self.assertGreaterEqual(event["data"]["duration_ms"], 40)
                self.assertEqual(event["data"]["attempts"], 1)
                self.assertTrue(event["data"]["streaming"])
                self.assertIsNotNone(event["data"]["first_data_ms"])
                self.assertIn("usage", event["data"])

            tools = {e["data"]["tool"]: e["data"] for e in detail["events"]
                     if e["type"] == "TOOL_CALL_FINISHED" and e["agent_id"] == "developer"}
            command = tools["run_command"]
            self.assertGreaterEqual(command["duration_ms"], 40)
            # Waiting for the user is counted apart from the command itself.
            self.assertGreaterEqual(command["approval_wait_ms"], 250)
            self.assertLess(command["duration_ms"], command["approval_wait_ms"])

            finished = next(e for e in detail["events"]
                            if e["type"] == "AGENT_FINISHED" and e["agent_id"] == "developer")
            step = finished["data"]["timing"]
            self.assertEqual((step["model_calls"], step["tool_calls"]), (3, 2))
            self.assertGreaterEqual(step["wall_ms"], step["active_ms"] + step["approval_wait_ms"] - 100)

            summary = detail["timing"]["agents"]["developer"]
            self.assertEqual(summary["model_calls"], 3)
            self.assertEqual(summary["tool_calls"], 2)
            self.assertEqual(summary["step_ms"], step["wall_ms"])
            self.assertIn("investigator", detail["timing"]["agents"])
            slowest = detail["timing"]["slowest"]
            self.assertEqual(slowest, sorted(slowest, key=lambda c: c["duration_ms"], reverse=True))
            self.assertEqual(slowest[0]["agent_id"], "developer")

    def test_retries_are_part_of_the_model_call_time(self):
        from app.provider import ChatResult, ProviderError

        class Flaky:
            def __init__(self):
                self.calls = 0

            def chat(self, messages, tools=None):
                self.calls += 1
                if self.calls <= 2:
                    raise ProviderError("busy", retryable=True, status=503)
                return ChatResult(content="ok")

        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp)))
            manager.provider = Flaky()
            run = manager.create_run("Fix the crash", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            first = next(e for e in detail["events"] if e["type"] == "MODEL_CALL_FINISHED")
            self.assertEqual(first["data"]["attempts"], 3)
            self.assertIn("retry_wait_ms", first["data"])
            self.assertIsNone(first["data"]["first_data_ms"])

    def test_resumed_step_counts_each_call_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            with mock.patch.object(ToolExecutor, "_tool_run_command", return_value="tests passed"):
                run_id = self._run_until_crash(settings, SlowDeveloper(crash_on_turn=2))
                manager = self._restart(settings, SlowDeveloper())
                before = manager.get_run_detail(run_id)["timing"]["agents"]["developer"]
                self.assertEqual((before["model_calls"], before["tool_calls"]), (2, 2))
                self.assertIsNone(before["step_ms"])
                manager.resume_run(run_id)
                detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            developer = detail["timing"]["agents"]["developer"]
            # Two calls from before the crash, one new; replays add nothing.
            self.assertEqual((developer["model_calls"], developer["tool_calls"]), (3, 2))
            self.assertGreaterEqual(developer["model_ms"], 3 * 40)
            finished = next(e for e in detail["events"]
                            if e["type"] == "AGENT_FINISHED" and e["agent_id"] == "developer")
            step = finished["data"]["timing"]
            self.assertEqual((step["model_calls"], step["replayed_model_calls"]), (1, 2))
            self.assertEqual((step["tool_calls"], step["replayed_tool_calls"]), (0, 2))
            durations = [e["data"]["duration_ms"] for e in manager.store.list_events(run_id)
                         if e["type"] == "MODEL_CALL_FINISHED" and e["agent_id"] == "developer"]
            self.assertEqual(len(durations), 3)


class VerdictTests(unittest.TestCase):
    def test_verdict_lines(self):
        from app.verdicts import parse_verdict

        self.assertEqual(parse_verdict("All good.\n\nVERDICT: PASS"), "pass")
        self.assertEqual(parse_verdict("2 failed\n\n**VERDICT: FAIL**"), "fail")
        self.assertEqual(parse_verdict("verdict: fail"), "fail")
        self.assertEqual(parse_verdict("`VERDICT`: `PASS`"), "pass")
        # The last verdict wins, e.g. after quoting an earlier report.
        self.assertEqual(parse_verdict("Earlier: VERDICT: FAIL\nNow fixed.\nVERDICT: PASS"), "pass")

    def test_go_no_go_without_a_verdict_line(self):
        from app.verdicts import parse_verdict

        self.assertEqual(parse_verdict("Defects: none\n\nNO-GO"), "fail")
        self.assertEqual(parse_verdict("Recommendation: **NO GO**"), "fail")
        self.assertEqual(parse_verdict("Recommendation: GO WITH RISKS"), "pass")
        self.assertEqual(parse_verdict("Recommendation: GO"), "pass")
        # A VERDICT line beats GO words.
        self.assertEqual(parse_verdict("GO\nVERDICT: FAIL"), "fail")

    def test_no_verdict(self):
        from app.verdicts import parse_verdict

        self.assertIsNone(parse_verdict(""))
        self.assertIsNone(parse_verdict(None))
        self.assertIsNone(parse_verdict("We should go ahead and test it.\nGood to go."))
        # GO words only count near the end of the answer.
        self.assertIsNone(parse_verdict("NO-GO\n" + "\n".join(f"line {i}" for i in range(8))))


class FixLoopTeam:
    """Mock team whose gates answer FAIL a set number of times.

    ``fails`` maps an agent to how many of its steps answer VERDICT: FAIL
    before it passes. Every user prompt is kept per agent.
    """

    def __init__(self, fails=None):
        from app.provider import MockProvider

        self.mock = MockProvider()
        self.fails = dict(fails or {})
        self.prompts: dict[str, list[str]] = {}

    def chat(self, messages, tools=None, on_activity=None):
        from app.provider import ChatResult

        agent = agent_of(messages)
        first_call = not any(m.get("role") == "assistant" for m in messages)
        if first_call:
            self.prompts.setdefault(agent, []).append(messages[1]["content"])
        if agent == "developer":
            return ChatResult(content=f"## Developer handoff\n\nChange {len(self.prompts[agent])}.")
        if first_call and self.fails.get(agent, 0) > 0:
            self.fails[agent] -= 1
            return ChatResult(
                content=f"## {agent}\n\ntest_greet failed: expected 'hi Ann', got 'hi'.\n\nVERDICT: FAIL"
            )
        return self.mock.chat(messages, tools, on_activity)


class FixLoopTests(CrashTestCase):
    def _run(self, settings, provider, workflow="bugfix"):
        manager = WorkflowManager(settings)
        manager.provider = provider
        run = manager.create_run("Fix greet", workflow=workflow)
        return manager, wait_for_run(manager, run["id"])

    def test_failed_test_sends_the_work_back_to_the_developer(self):
        with tempfile.TemporaryDirectory() as tmp:
            team = FixLoopTeam({"unit-test": 1})
            manager, detail = self._run(self._settings(Path(tmp)), team)
            self.assertEqual(detail["status"], "completed", detail.get("error"))

            attempts = [e for e in detail["events"] if e["type"] == "FIX_ATTEMPT_STARTED"]
            self.assertEqual(len(attempts), 1)
            data = attempts[0]["data"]
            self.assertEqual((data["attempt"], data["max_attempts"]), (1, 3))
            self.assertEqual((data["failed_agent"], data["from_step"]), ("unit-test", 2))

            # The developer got the failure report and its own earlier handoff.
            self.assertEqual(len(team.prompts["developer"]), 2)
            self.assertNotIn("# Fix attempt", team.prompts["developer"][0])
            fix_prompt = team.prompts["developer"][1]
            self.assertIn("# Fix attempt 1 of 3", fix_prompt)
            self.assertIn("expected 'hi Ann', got 'hi'", fix_prompt)
            self.assertIn("Change 1.", fix_prompt)
            # Earlier outputs of the rerun steps are not passed on as if current.
            self.assertNotIn("## Output from unit-test", fix_prompt)
            # The gate ran again after the fix and was told so.
            self.assertEqual(len(team.prompts["unit-test"]), 2)
            self.assertIn("# Verdict", team.prompts["unit-test"][0])
            self.assertIn("# Fix attempt 1 of 3", team.prompts["unit-test"][1])
            self.assertEqual(len(team.prompts["qa"]), 1)
            self.assertNotIn("# Verdict", team.prompts["investigator"][0])

            started = [e["data"]["fix_attempt"] for e in detail["events"]
                       if e["type"] == "AGENT_STARTED" and e["agent_id"] == "developer"]
            self.assertEqual(started, [0, 1])
            self.assertEqual([cp["step_index"] for cp in detail["checkpoints"]], [0, 1, 2, 3, 4])
            self.assertIn("Change 2.", manager.store.list_checkpoints(detail["id"])[2]["output"])

            loop = detail["fix_loop"]
            self.assertEqual(loop["fixer"], "developer")
            self.assertEqual([a["attempt"] for a in loop["attempts"]], [1])
            self.assertEqual(loop["verdicts"]["unit-test"], {**loop["verdicts"]["unit-test"],
                                                             "verdict": "pass", "fix_attempt": 1})
            self.assertEqual(loop["verdicts"]["qa"]["verdict"], "pass")
            self.assertFalse(loop["failed"])
            # Token usage and timing cover both developer attempts.
            self.assertEqual(detail["token_usage"]["agents"]["developer"]["model_calls"], 2)
            self.assertEqual(detail["timing"]["agents"]["developer"]["model_calls"], 2)

    def test_qa_no_go_also_sends_the_work_back(self):
        from app.provider import ChatResult

        class NoGoOnce(FixLoopTeam):
            def chat(self, messages, tools=None, on_activity=None):
                if agent_of(messages) == "qa" and len(self.prompts.get("qa", [])) == 0:
                    self.prompts["qa"] = [messages[1]["content"]]
                    return ChatResult(content="Regression test is missing.\n\nNO-GO")
                return super().chat(messages, tools, on_activity)

        with tempfile.TemporaryDirectory() as tmp:
            team = NoGoOnce()
            _, detail = self._run(self._settings(Path(tmp)), team)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(len(detail["fix_loop"]["attempts"]), 1)
            self.assertEqual(detail["fix_loop"]["attempts"][0]["failed_agent"], "qa")
            # unit-test sits between developer and qa, so it checks again.
            self.assertEqual(len(team.prompts["unit-test"]), 2)
            self.assertEqual(len(team.prompts["developer"]), 2)

    def test_run_fails_when_the_fix_attempts_run_out(self):
        from app.workflow import RunNotResumable

        with tempfile.TemporaryDirectory() as tmp:
            team = FixLoopTeam({"unit-test": 99})
            manager, detail = self._run(self._settings(Path(tmp), max_fix_attempts=2), team)
            self.assertEqual(detail["status"], "failed")
            self.assertIn("after 2 fix attempts", detail["error"])
            self.assertIn("VERDICT: FAIL", detail["result"])
            self.assertEqual(len(team.prompts["developer"]), 3)
            self.assertNotIn("qa", team.prompts)
            error = [e for e in detail["events"] if e["type"] == "RUN_ERROR"][-1]
            self.assertEqual(error["data"]["reason"], "verification_failed")
            self.assertEqual((error["data"]["fix_attempts"], error["data"]["failed_agent"]), (2, "unit-test"))
            self.assertTrue(detail["fix_loop"]["failed"])
            self.assertEqual(len(detail["fix_loop"]["attempts"]), 2)
            self.assertFalse(detail["resumable"])
            with self.assertRaises(RunNotResumable):
                manager.resume_run(detail["id"])

    def test_zero_fix_attempts_fails_at_the_first_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            team = FixLoopTeam({"unit-test": 1})
            _, detail = self._run(self._settings(Path(tmp), max_fix_attempts=0), team)
            self.assertEqual(detail["status"], "failed")
            self.assertIn("fix attempts are off", detail["error"])
            self.assertEqual(len(team.prompts["developer"]), 1)
            self.assertEqual(detail["fix_loop"]["attempts"], [])

    def test_answers_without_a_verdict_pass_and_review_has_no_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Plain mock answers carry no verdict for non-gates and PASS for gates.
            _, detail = self._run(self._settings(Path(tmp)), FixLoopTeam())
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["fix_loop"]["attempts"], [])
            finished = {e["agent_id"]: e["data"]["verdict"] for e in detail["events"]
                        if e["type"] == "AGENT_FINISHED"}
            self.assertEqual(finished, {"investigator": None, "analyzer": None, "developer": None,
                                        "unit-test": "pass", "qa": "pass"})

    def test_fix_attempts_setting_is_read_from_environment(self):
        with mock.patch.dict(os.environ, {"AGENT_MAX_FIX_ATTEMPTS": "5"}):
            self.assertEqual(Settings.from_env().max_fix_attempts, 5)
        with mock.patch.dict(os.environ, {"AGENT_MAX_FIX_ATTEMPTS": "-1"}):
            self.assertEqual(Settings.from_env().max_fix_attempts, 0)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENT_MAX_FIX_ATTEMPTS", None)
            self.assertEqual(Settings.from_env().max_fix_attempts, 3)

    def test_crash_during_a_fix_attempt_resumes_inside_it(self):
        from app.provider import ChatResult

        class CrashingFixer(FixLoopTeam):
            """In the fix attempt the developer writes a file, then crashes once."""

            def __init__(self, fails=None, crash=True):
                super().__init__(fails)
                self.crash = crash

            def chat(self, messages, tools=None, on_activity=None):
                agent = agent_of(messages)
                if agent == "developer" and "# Fix attempt 1" in messages[1]["content"]:
                    turn = sum(1 for m in messages if m.get("role") == "assistant")
                    if turn == 0:
                        return ChatResult(content="Fixing.", tool_calls=[
                            tool_call("f1", "write_file", {"path": "greet.py", "content": "fixed\n"})])
                    if self.crash:
                        self.crash = False
                        raise SimulatedCrash()
                    return ChatResult(content="## Developer handoff\n\nFixed greet.")
                return super().chat(messages, tools, on_activity)

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp))
            run_id = self._run_until_crash(settings, CrashingFixer({"unit-test": 1}))
            manager = self._restart(settings, CrashingFixer(crash=False))
            before = manager.get_run_detail(run_id)
            self.assertTrue(before["resumable"])
            self.assertEqual(before["resume_from"], "developer")
            self.assertEqual(len(before["fix_loop"]["attempts"]), 1)
            manager.resume_run(run_id)
            detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            types = [e["type"] for e in detail["events"]]
            # Same prompt after the restart, so the journal is replayed, and
            # the resume did not count a new attempt.
            self.assertNotIn("STEP_JOURNAL_DISCARDED", types)
            self.assertIn("STEP_REPLAY", types)
            self.assertEqual(types.count("FIX_ATTEMPT_STARTED"), 1)
            self.assertEqual((Path(tmp) / "workspace" / "greet.py").read_text(), "fixed\n")
            # First attempt (1 call), the fix attempt's recorded call and the new one.
            self.assertEqual(detail["token_usage"]["agents"]["developer"]["model_calls"], 3)
            output = manager.store.list_checkpoints(run_id)[2]["output"]
            self.assertIn("Fixed greet.", output)

    @unittest.skipUnless(HAS_GIT, "git is not installed")
    def test_restore_point_of_the_fixer_is_the_failed_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_git_repo(root / "workspace")
            _, detail = self._run(self._settings(root), FixLoopTeam({"unit-test": 1}))
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            points = {snap["step_index"]: snap["agent_id"] for snap in detail["snapshots"]}
            # The snapshot before the developer's step now marks the failed check.
            self.assertEqual(points[1], "unit-test")
            self.assertEqual(points[2], "developer")
            self.assertEqual(sorted(points), [-1, 0, 1, 2, 3, 4])


class LastToolRoundTests(CrashTestCase):
    def _team(self, answer_last=False):
        from app.provider import ChatResult, MockProvider

        class Team:
            def __init__(self):
                self.mock = MockProvider()
                self.requests = []

            def chat(self, messages, tools=None, on_activity=None):
                if agent_of(messages) != "developer":
                    return self.mock.chat(messages, tools, on_activity)
                self.requests.append([dict(m) for m in messages])
                turn = sum(1 for m in messages if m.get("role") == "assistant")
                told = messages[-1]["role"] == "user" and "Do not call any more tools" in messages[-1]["content"]
                if answer_last and told:
                    return ChatResult(content="## Developer handoff\n\nDone after reading.")
                return ChatResult(content=f"Let me look at more files ({turn}).", tool_calls=[
                    tool_call(f"t{turn}", "list_files", {"path": "."})])

        return Team()

    def test_last_call_sees_every_tool_result_and_runs_no_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp), max_tool_steps=2)
            team = self._team(answer_last=True)
            manager = WorkflowManager(settings)
            manager.provider = team
            run = manager.create_run("Fix greet", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(len(team.requests), 3)
            last = team.requests[-1]
            self.assertEqual(last[-1]["role"], "user")
            self.assertIn("all the tool rounds this stage allows (2)", last[-1]["content"])
            # The result of the second tool round reached the last call.
            self.assertEqual(last[-2]["role"], "tool")
            self.assertEqual(last[-2]["tool_call_id"], "t1")
            ran = [e for e in detail["events"]
                   if e["type"] == "TOOL_CALL_FINISHED" and e["agent_id"] == "developer"]
            self.assertEqual(len(ran), 2)
            self.assertNotIn("TOOL_CALLS_SKIPPED", [e["type"] for e in detail["events"]])
            output = manager.store.list_checkpoints(run["id"])[2]["output"]
            self.assertEqual(output, "## Developer handoff\n\nDone after reading.")

    def test_tool_call_on_the_last_call_is_not_run_and_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp), max_tool_steps=2)
            team = self._team(answer_last=False)
            manager = WorkflowManager(settings)
            manager.provider = team
            run = manager.create_run("Fix greet", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(len(team.requests), 3)
            ran = [e for e in detail["events"]
                   if e["type"] == "TOOL_CALL_FINISHED" and e["agent_id"] == "developer"]
            self.assertEqual(len(ran), 2)
            skipped = [e for e in detail["events"] if e["type"] == "TOOL_CALLS_SKIPPED"]
            self.assertEqual(len(skipped), 1)
            self.assertEqual(skipped[0]["data"]["tools"], ["list_files"])
            output = manager.store.list_checkpoints(run["id"])[2]["output"]
            self.assertTrue(output.startswith("Let me look at more files (2)."))
            self.assertIn("reached its tool limit (AGENT_MAX_TOOL_STEPS=2)", output)
            finished = next(e for e in detail["events"]
                            if e["type"] == "AGENT_FINISHED" and e["agent_id"] == "developer")
            self.assertEqual(finished["data"]["tool_calls_skipped"], 1)

    def test_zero_tool_rounds_runs_no_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp), max_tool_steps=0)
            team = self._team(answer_last=False)
            manager = WorkflowManager(settings)
            manager.provider = team
            run = manager.create_run("Fix greet", workflow="bugfix")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(len(team.requests), 1)
            self.assertFalse([e for e in detail["events"] if e["type"] == "TOOL_CALL_STARTED"])
            self.assertEqual(detail["approvals"], [])


class EvalTests(unittest.TestCase):
    """Quality eval: recordings, replay and scoring (app/evals.py, app/replay.py)."""

    def setUp(self):
        from app import evals
        from app.provider import MockProvider
        self.evals = evals
        self.Mock = MockProvider
        self.cases = {c.id: c for c in evals.load_cases(evals.DEFAULT_CASES)}

    def test_committed_recordings_replay_and_score(self):
        report = self.evals.evaluate(
            list(self.cases.values()), self.evals.DEFAULT_RECORDINGS, labels=["mock"]
        )
        summary = report["labels"]["mock"]["summary"]
        self.assertEqual(summary["cases"], 3)
        # The mock does not do the real work: it answers in every step, writes
        # a demo file and always passes. Those criteria fail; the rest pass.
        self.assertEqual((summary["criteria_passed"], summary["criteria_total"]), (10, 18))
        self.assertEqual(summary["verdict_line_rate"], 1.0)
        for result in report["labels"]["mock"]["results"]:
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(result["unused_answers"], 0, result)

    def test_record_then_replay_gives_the_same_run(self):
        case = self.cases["feature-greeting"]
        with tempfile.TemporaryDirectory() as tmp:
            cassette = Path(tmp) / "rec.jsonl"
            recorded = self.evals.record_case(case, self.Mock(), cassette, "mock")
            replayed = self.evals.replay_case(case, cassette)
        self.assertEqual(recorded["criteria"], replayed["criteria"])
        self.assertEqual(recorded["tokens"], replayed["tokens"])
        self.assertEqual(replayed["drift"], 0)
        self.assertEqual(replayed["unused_answers"], 0)

    def test_missing_verdict_line_is_reported(self):
        from app.replay import RecordingProvider

        class ForgetsVerdict(self.Mock):
            def chat(self, messages, tools=None, on_activity=None):
                result = super().chat(messages, tools, on_activity)
                if "[agent:qa]" in messages[0]["content"]:
                    result.content = result.content.replace("VERDICT: PASS", "Looks fine.")
                return result

        case = self.cases["bugfix-average"]
        with tempfile.TemporaryDirectory() as tmp:
            cassette = Path(tmp) / "rec.jsonl"
            self.evals.run_case(case, RecordingProvider(ForgetsVerdict(), cassette, "forgetful"))
            result = self.evals.replay_case(case, cassette)
        self.assertEqual((result["verdict_lines"], result["gates"]), (1, 2))
        criterion = next(c for c in result["criteria"] if c["name"].startswith("unit test and QA"))
        self.assertFalse(criterion["passed"])
        self.assertIn("missing: qa", criterion["detail"])
        self.assertEqual(self.evals.summarize([result])["verdict_line_rate"], 0.5)

    def test_record_routes_agents_like_agent_models(self):
        from app.routing import ModelChoice

        class Counting(self.Mock):
            def __init__(self):
                super().__init__()
                self.agents = []

            def chat(self, messages, tools=None, on_activity=None):
                self.agents.append(messages[0]["content"])
                return super().chat(messages, tools, on_activity)

        cheap = Counting()
        choice = ModelChoice("mock", "cheap")
        roles = {"po": (cheap, choice), "scrum-master": (cheap, choice)}
        case = self.cases["feature-greeting"]
        with tempfile.TemporaryDirectory() as tmp:
            cassette = Path(tmp) / "rec.jsonl"
            recorded = self.evals.record_case(case, self.Mock(), cassette, "default", role_providers=roles)
            lines = [json.loads(line) for line in cassette.read_text(encoding="utf-8").splitlines()]
            replayed = self.evals.replay_case(case, cassette)
        self.assertTrue(cheap.agents)
        self.assertTrue(all("[agent:po]" in s or "[agent:scrum-master]" in s for s in cheap.agents))
        models = {line["agent"]: line["model"] for line in lines}
        self.assertEqual(models["po"], "mock:cheap")
        self.assertEqual(models["scrum-master"], "mock:cheap")
        self.assertEqual(models["developer"], "default")
        self.assertEqual(recorded["models"], ["default", "mock:cheap"])
        self.assertEqual(replayed["models"], ["default", "mock:cheap"])
        self.assertEqual(recorded["criteria"], replayed["criteria"])
        self.assertEqual(replayed["drift"], 0)

    def test_record_command_passes_agent_models(self):
        from app.routing import ModelChoice

        keys = ("AGENT_MOCK", "AI_PROVIDER", "AGENT_MODELS", "AI_BASE_URL", "AI_API_KEY", "AI_MODEL",
                "COMPANY_AI_BASE_URL", "COMPANY_AI_API_KEY", "COMPANY_AI_MODEL", "AGENT_RECORD", "AGENT_REPLAY")
        env = {k: v for k, v in os.environ.items() if k not in keys}
        env.update(AI_BASE_URL="http://127.0.0.1:9/v1", AI_API_KEY="sk-test", AI_MODEL="big",
                   AGENT_MODELS="po=cheap")
        seen = []

        class Stop(Exception):
            pass

        def fake_record(case, provider, target, label, settings=None, role_providers=None):
            seen.append(role_providers)
            raise Stop

        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(self.evals, "record_case", fake_record), \
                tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Stop):
                self.evals.main(["--record", "x", "--recordings", tmp, "--case", "feature-greeting"])
        self.assertEqual(set(seen[0]), {"po"})
        self.assertEqual(seen[0]["po"][1], ModelChoice("openai", "cheap"))

    def test_json_files_with_a_bom_are_read(self):
        from app.replay import load_cassette

        with tempfile.TemporaryDirectory() as tmp:
            source = self.cases["bugfix-average"].path
            case_file = Path(tmp) / "bugfix-average.json"
            case_file.write_bytes(b"\xef\xbb\xbf" + source.read_bytes())
            self.assertEqual(self.evals.Case.load(case_file).id, "bugfix-average")
            cassette = Path(tmp) / "rec.jsonl"
            cassette.write_bytes(b"\xef\xbb\xbf" + (self.evals.DEFAULT_RECORDINGS / "mock" / "bugfix-average.jsonl").read_bytes())
            self.assertIn("investigator", load_cassette(cassette))
            case_file.write_bytes(source.read_text(encoding="utf-8").encode("utf-16"))
            with self.assertRaisesRegex(ValueError, "UTF-8"):
                self.evals.Case.load(case_file)

    def test_replay_without_an_answer_fails_the_run(self):
        case = self.cases["bugfix-average"]
        with tempfile.TemporaryDirectory() as tmp:
            cassette = Path(tmp) / "rec.jsonl"
            self.evals.record_case(case, self.Mock(), cassette, "mock")
            lines = cassette.read_text(encoding="utf-8").splitlines()
            cassette.write_text("\n".join(l for l in lines if '"agent": "qa"' not in l) + "\n", encoding="utf-8")
            result = self.evals.replay_case(case, cassette)
        self.assertEqual(result["status"], "failed")
        self.assertIn("no answer 1 for qa", result["error"])

    def test_changed_prompt_counts_as_drift(self):
        case = self.cases["bugfix-average"]
        with tempfile.TemporaryDirectory() as tmp:
            cassette = Path(tmp) / "rec.jsonl"
            self.evals.record_case(case, self.Mock(), cassette, "mock")
            entries = [json.loads(l) for l in cassette.read_text(encoding="utf-8").splitlines()]
            entries[0]["fingerprint"] = "0" * 16
            cassette.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
            result = self.evals.replay_case(case, cassette)
        self.assertEqual(result["drift"], 1)
        self.assertEqual(result["status"], "completed")

    def test_criteria(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "a.py").write_text("def f(name): pass\n", encoding="utf-8")
            facts = self.evals.RunFacts(
                status="completed", error=None,
                outputs={"qa": "All good.\nVERDICT: FAIL", "po": "Acceptance criteria: x"},
                gates=[{"agent": "qa", "verdict": "fail", "verdict_line": True}],
                tools=[("developer", "write_file"), ("developer", "write_file")],
                fix_attempts=2, tokens=900, tokens_estimated=False, model_calls=4, workspace=ws,
            )
            case = self.evals.Case(id="c", task="t", criteria=[
                {"type": "run_status"},
                {"type": "verdict_lines"},
                {"type": "output_matches", "agent": "po", "pattern": "(?i)acceptance"},
                {"type": "output_excludes", "pattern": "TODO"},
                {"type": "file_contains", "path": "a.py", "pattern": r"def f\(name"},
                {"type": "file_contains", "path": "missing.py"},
                {"type": "tool_called", "agent": "developer", "tool": "write_file", "min": 3},
                {"type": "max_tokens", "value": 1000},
                {"type": "max_fix_attempts", "value": 1},
                {"type": "output_matches", "agent": "po", "pattern": "("},
            ])
            passed = [r["passed"] for r in self.evals.score(case, facts)]
        self.assertEqual(passed, [True, True, True, True, True, False, False, True, False, False])

    def test_bad_case_files_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            path.write_text(json.dumps({"task": "t", "criteria": [{"type": "nope"}]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.evals.Case.load(path)
            path.write_text(json.dumps({"task": "t", "files": {"../out.txt": "x"}}), encoding="utf-8")
            case = self.evals.Case.load(path)
            with self.assertRaises(ValueError):
                self.evals._seed_workspace(case, Path(tmp) / "ws")

    def test_record_and_replay_settings(self):
        from app.provider import build_provider
        from app.replay import RecordingProvider, ReplayProvider
        with tempfile.TemporaryDirectory() as tmp:
            cassette = Path(tmp) / "run.jsonl"
            with mock.patch.dict(os.environ, {"AGENT_MOCK": "1", "AGENT_RECORD": str(cassette)}, clear=False):
                settings = Settings.from_env()
            provider = build_provider(settings)
            self.assertIsInstance(provider, RecordingProvider)
            provider.chat([{"role": "system", "content": "[agent:po]"}, {"role": "user", "content": "x"}])
            with mock.patch.dict(os.environ, {"AGENT_REPLAY": str(cassette)}, clear=False):
                settings = Settings.from_env()
            self.assertEqual(settings.provider_mode, "replay")
            replay = build_provider(settings)
            self.assertIsInstance(replay, ReplayProvider)
            answer = replay.chat([{"role": "system", "content": "[agent:po]"}, {"role": "user", "content": "x"}])
            self.assertIn("po output (mock)", answer.content)
            self.assertEqual(replay.drift, [])

    def test_cli_fail_under(self):
        out = Path(tempfile.mkdtemp()) / "report.json"
        try:
            with mock.patch("sys.stdout"):
                self.assertEqual(self.evals.main(["--label", "mock", "--json", str(out)]), 0)
                self.assertEqual(self.evals.main(["--label", "mock", "--fail-under", "0.9"]), 1)
            self.assertIn("mock", json.loads(out.read_text(encoding="utf-8"))["labels"])
        finally:
            shutil.rmtree(out.parent, ignore_errors=True)


def anthropic_sse(*events):
    lines = []
    for event in events:
        lines.append(f"event: {event['type']}\n".encode("utf-8"))
        lines.append(f"data: {json.dumps(event)}\n".encode("utf-8"))
        lines.append(b"\n")
    return lines


class ModelRoutingTests(unittest.TestCase):
    """AGENT_MODELS, AI_PROVIDER and per-agent providers (app/routing.py)."""

    ENV_KEYS = (
        "AGENT_MOCK", "AI_PROVIDER", "AGENT_MODELS", "AI_BASE_URL", "AI_API_KEY", "AI_MODEL",
        "COMPANY_AI_BASE_URL", "COMPANY_AI_API_KEY", "COMPANY_AI_MODEL", "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL", "ANTHROPIC_EFFORT", "AGENT_PROVIDER_LOCAL_KIND",
        "AGENT_PROVIDER_LOCAL_BASE_URL", "AGENT_PROVIDER_LOCAL_API_KEY",
    )

    def _env(self, **values):
        clean = {k: "" for k in self.ENV_KEYS}
        clean.update(values)
        patcher = mock.patch.dict(os.environ, clean)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in self.ENV_KEYS:
            if not clean.get(key):
                os.environ.pop(key, None)

    def test_parse_models(self):
        from app.routing import ModelChoice, parse_models
        models = parse_models(" po=small , developer=anthropic:claude-opus-5-6,*=local:qwen ", "openai")
        self.assertEqual(models["po"], ModelChoice("openai", "small"))
        self.assertEqual(models["developer"], ModelChoice("anthropic", "claude-opus-5-6"))
        self.assertEqual(models["*"], ModelChoice("local", "qwen"))
        for bad in ("po", "po=", "po=a,po=b", "po=Bad Name:x"):
            with self.assertRaises(ValueError, msg=bad):
                parse_models(bad, "openai")

    def test_unknown_agent_is_refused(self):
        self._env(AGENT_MODELS="nobody=x")
        with self.assertRaises(ValueError):
            Settings.from_env()

    def test_anthropic_as_default_provider(self):
        self._env(AI_PROVIDER="anthropic", ANTHROPIC_API_KEY="sk-test")
        settings = Settings.from_env()
        self.assertFalse(settings.mock)
        self.assertEqual(settings.provider_mode, "anthropic")
        self.assertEqual(settings.default_model(), "claude-opus-5-6")
        public = json.dumps(settings.public_dict())
        self.assertNotIn("sk-test", public)
        from app.anthropic_provider import AnthropicProvider
        from app.provider import build_provider
        self.assertIsInstance(build_provider(settings), AnthropicProvider)

    def test_roles_get_their_own_provider_and_model(self):
        from app.anthropic_provider import AnthropicProvider
        from app.provider import OpenAICompatibleProvider
        self._env(
            AI_BASE_URL="http://127.0.0.1:1/v1", AI_API_KEY="k", AI_MODEL="big",
            AGENT_MODELS="po=small,developer=anthropic:claude-sonnet-5-6,qa=local:qwen",
            ANTHROPIC_API_KEY="sk-a", AGENT_PROVIDER_LOCAL_BASE_URL="http://127.0.0.1:2/v1",
            AGENT_PROVIDER_LOCAL_API_KEY="k2",
        )
        settings = Settings.from_env()
        with tempfile.TemporaryDirectory() as tmp:
            from dataclasses import replace
            settings = replace(settings, database=Path(tmp) / "db.sqlite", workspace=Path(tmp))
            manager = WorkflowManager(settings)
            self.assertIsInstance(manager.provider, OpenAICompatibleProvider)
            self.assertEqual(manager.provider.settings.model, "big")
            po, choice = manager.role_providers["po"]
            self.assertEqual((po.settings.model, choice.label()), ("small", "openai:small"))
            dev, _ = manager.role_providers["developer"]
            self.assertIsInstance(dev, AnthropicProvider)
            self.assertEqual(dev.model, "claude-sonnet-5-6")
            qa, _ = manager.role_providers["qa"]
            self.assertEqual(qa.settings.base_url, "http://127.0.0.1:2/v1")
            self.assertNotIn("architect", manager.role_providers)
            self.assertEqual(manager.model_label("architect"), "openai:big")

    def test_unconfigured_role_provider_fails_at_start(self):
        self._env(AI_BASE_URL="http://127.0.0.1:1/v1", AI_API_KEY="k", AGENT_MODELS="po=anthropic:claude-opus-5-6")
        settings = Settings.from_env()
        with tempfile.TemporaryDirectory() as tmp:
            from dataclasses import replace
            with self.assertRaises(ValueError):
                WorkflowManager(replace(settings, database=Path(tmp) / "db.sqlite"))

    def test_run_uses_each_agents_provider(self):
        from app.provider import ChatResult, MockProvider
        from app.routing import ModelChoice

        class Cheap(MockProvider):
            calls = []

            def chat(self, messages, tools=None, on_activity=None):
                Cheap.calls.append(agent_of(messages))
                result = super().chat(messages, tools, on_activity)
                return ChatResult(content=result.content, tool_calls=result.tool_calls,
                                  usage={"input_tokens": 10, "output_tokens": 5, "estimated": False})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = WorkflowManager(Settings(mock=True, workspace=root / "ws", database=root / "db.sqlite", snapshots=False))
            (root / "ws").mkdir()
            cheap = Cheap()
            manager.role_providers = {
                "investigator": (cheap, ModelChoice("openai", "small")),
                "analyzer": (cheap, ModelChoice("openai", "small")),
            }
            run = manager.create_run("Fix the bug", "bugfix")
            detail = wait_for_run(manager, run["id"])
        self.assertEqual(detail["status"], "completed")
        self.assertEqual(Cheap.calls, ["investigator", "analyzer"])
        self.assertEqual(detail["models"]["investigator"], "openai:small")
        self.assertEqual(detail["models"]["developer"], "mock")
        by_model = detail["token_usage"]["by_model"]
        self.assertEqual(by_model["openai:small"]["total_tokens"], 30)
        self.assertFalse(by_model["openai:small"]["estimated"])
        self.assertTrue(by_model["mock"]["estimated"])
        started = [e for e in detail["events"] if e["type"] == "AGENT_STARTED"]
        self.assertEqual(started[0]["data"]["model"], "openai:small")

    def test_openai_provider_does_not_send_other_providers_fields(self):
        from app.provider import OpenAICompatibleProvider
        captured = {}

        def fake_urlopen(request, timeout):
            captured["payload"] = json.loads(request.data)
            body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
            return FakeHTTPResponse(body)

        provider = OpenAICompatibleProvider(Settings(mock=False, base_url="http://x/v1", api_key="k", stream=False))
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            provider.chat([
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "x", "tool_calls": None, "anthropic_content": [{"type": "text"}]},
            ])
        self.assertEqual(captured["payload"]["messages"][1], {"role": "assistant", "content": "x", "tool_calls": None})


class AnthropicProviderTests(unittest.TestCase):
    def _provider(self, **config):
        from app.anthropic_provider import AnthropicConfig, AnthropicProvider
        defaults = {"api_key": "sk-test", "base_url": "http://127.0.0.1:1", "stream": False}
        defaults.update(config)
        model = defaults.pop("model", "claude-opus-5-6")
        return AnthropicProvider(AnthropicConfig(**defaults), model=model)

    def test_messages_are_translated(self):
        from app.anthropic_provider import to_anthropic, to_anthropic_tools
        system, messages = to_anthropic([
            {"role": "system", "content": "You are QA."},
            {"role": "user", "content": "Task"},
            {"role": "assistant", "content": "Reading", "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"a\"}"}},
                {"id": "t2", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "t1", "content": "A"},
            {"role": "tool", "tool_call_id": "t2", "content": ""},
            {"role": "user", "content": "No more tools."},
            {"role": "assistant", "content": "ignored", "anthropic_content": [
                {"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": "Done"},
            ]},
        ])
        self.assertEqual(system, "You are QA.")
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user", "assistant"])
        self.assertEqual(messages[1]["content"][1], {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "a"}})
        self.assertEqual([b["type"] for b in messages[2]["content"]], ["tool_result", "tool_result", "text"])
        self.assertEqual(messages[2]["content"][1]["content"], "(no output)")
        self.assertEqual(messages[3]["content"][0]["signature"], "sig")
        tools = to_anthropic_tools([{"type": "function", "function": {"name": "x", "description": "d", "parameters": {"type": "object"}}}])
        self.assertEqual(tools, [{"name": "x", "description": "d", "input_schema": {"type": "object"}}])

    def test_request_and_tool_use_answer(self):
        captured = {}
        answer = {
            "content": [
                {"type": "thinking", "thinking": "", "signature": "abc"},
                {"type": "text", "text": "I will read it."},
                {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "a.py"}},
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 7},
        }

        def fake_urlopen(request, timeout):
            captured["url"] = request.full_url
            captured["headers"] = {k.lower(): v for k, v in request.header_items()}
            captured["payload"] = json.loads(request.data)
            return FakeHTTPResponse(json.dumps(answer).encode())

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = self._provider().chat(
                [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}],
                tools=[{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}],
            )
        self.assertEqual(captured["url"], "http://127.0.0.1:1/v1/messages")
        self.assertEqual(captured["headers"]["x-api-key"], "sk-test")
        self.assertEqual(captured["headers"]["anthropic-version"], "2026-10-21")
        self.assertEqual(captured["headers"]["anthropic-beta"], "server-side-fallback-2026-07-01")
        payload = captured["payload"]
        self.assertEqual(payload["system"], "S")
        self.assertEqual(payload["max_tokens"], 16000)
        self.assertEqual(payload["output_config"], {"effort": "medium"})
        self.assertEqual(payload["fallbacks"], "default")
        self.assertNotIn("temperature", payload)
        self.assertEqual(result.content, "I will read it.")
        self.assertEqual(result.tool_calls[0]["function"]["name"], "read_file")
        self.assertEqual(json.loads(result.tool_calls[0]["function"]["arguments"]), {"path": "a.py"})
        self.assertEqual(result.usage, {"input_tokens": 100, "output_tokens": 7, "estimated": False})
        self.assertEqual(result.extra["anthropic_content"], answer["content"])

    def test_no_fallbacks_for_other_models_or_when_off(self):
        for provider in (self._provider(model="claude-haiku-5-5"), self._provider(fallbacks=False)):
            payload = provider.build_payload([{"role": "user", "content": "x"}], None, stream=False)
            self.assertNotIn("fallbacks", payload)
            self.assertNotIn("anthropic-beta", provider._headers(False))

    def test_stream_with_thinking_text_and_tool_use(self):
        lines = [b"event: ping\n", b"data: {\"type\": \"ping\"}\n", b"\n"] + anthropic_sse(
            {"type": "message_start", "message": {"usage": {"input_tokens": 20, "output_tokens": 1}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "hmm"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "SIG"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hel"}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "lo"}},
            {"type": "content_block_stop", "index": 1},
            {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_9", "name": "write_file", "input": {}}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": "{\"path\": \"a"}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": ".txt\"}"}},
            {"type": "content_block_stop", "index": 2},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 30}},
            {"type": "message_stop"},
        )
        activity = []
        captured = {}

        def fake_urlopen(request, timeout):
            captured["payload"] = json.loads(request.data)
            return FakeHTTPResponse(content_type="text/event-stream", lines=lines)

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = self._provider(stream=True).chat(
                [{"role": "user", "content": "x"}], on_activity=lambda c, s: activity.append(c)
            )
        self.assertTrue(captured["payload"]["stream"])
        self.assertEqual(captured["payload"]["max_tokens"], 64000)
        self.assertEqual(result.content, "Hello")
        self.assertEqual(json.loads(result.tool_calls[0]["function"]["arguments"]), {"path": "a.txt"})
        blocks = result.extra["anthropic_content"]
        self.assertEqual(blocks[0], {"type": "thinking", "thinking": "hmm", "signature": "SIG"})
        self.assertEqual(blocks[2]["input"], {"path": "a.txt"})
        self.assertEqual(result.usage, {"input_tokens": 20, "output_tokens": 30, "estimated": False})
        self.assertGreater(sum(activity), 0)

    def test_cut_off_answer_runs_no_tools_and_refusal_fails(self):
        from app.anthropic_provider import from_anthropic
        from app.provider import ProviderError
        blocks = [{"type": "tool_use", "id": "t", "name": "x", "input": {}}]
        self.assertIsNone(from_anthropic(blocks, "max_tokens", None, None).tool_calls)
        with self.assertRaises(ProviderError) as ctx:
            from_anthropic([], "refusal", None, None)
        self.assertFalse(ctx.exception.retryable)

    def test_errors_are_retryable_when_temporary(self):
        from app.provider import ProviderError
        with mock.patch("urllib.request.urlopen", side_effect=http_error(529, {"retry-after": "3"})):
            with self.assertRaises(ProviderError) as ctx:
                self._provider().chat([{"role": "user", "content": "x"}])
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.retry_after, 3.0)
        with mock.patch("urllib.request.urlopen", side_effect=http_error(400)):
            with self.assertRaises(ProviderError) as ctx:
                self._provider(stream=True).chat([{"role": "user", "content": "x"}])
        self.assertFalse(ctx.exception.retryable)
        lines = anthropic_sse({"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})
        with mock.patch("urllib.request.urlopen", return_value=FakeHTTPResponse(content_type="text/event-stream", lines=lines)):
            with self.assertRaises(ProviderError) as ctx:
                self._provider(stream=True).chat([{"role": "user", "content": "x"}])
        self.assertTrue(ctx.exception.retryable)

    def test_thinking_blocks_go_back_with_tool_results(self):
        """In a run, Claude's blocks from the first answer are sent unchanged
        with the tool result, and they are journaled for a resume."""
        payloads = []
        first = {
            "content": [
                {"type": "thinking", "thinking": "", "signature": "SIG1"},
                {"type": "tool_use", "id": "toolu_1", "name": "list_files", "input": {}},
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 5, "output_tokens": 5},
        }
        second = {"content": [{"type": "text", "text": "Analysis done"}], "stop_reason": "end_turn",
                  "usage": {"input_tokens": 5, "output_tokens": 5}}

        def fake_urlopen(request, timeout):
            payload = json.loads(request.data)
            payloads.append(payload)
            return FakeHTTPResponse(json.dumps(first if len(payloads) == 1 else second).encode())

        from app.routing import ModelChoice
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ws").mkdir()
            manager = WorkflowManager(Settings(mock=True, workspace=root / "ws", database=root / "db.sqlite", snapshots=False))
            manager.role_providers = {"analyzer": (self._provider(), ModelChoice("anthropic", "claude-opus-5-6"))}
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                run = manager.create_run("Fix it", "bugfix")
                detail = wait_for_run(manager, run["id"])
        self.assertEqual(detail["status"], "completed")
        self.assertEqual(len(payloads), 2)
        assistant = payloads[1]["messages"][1]
        self.assertEqual(assistant, {"role": "assistant", "content": first["content"]})
        self.assertEqual(payloads[1]["messages"][2]["content"][0]["tool_use_id"], "toolu_1")
        self.assertEqual(detail["models"]["analyzer"], "anthropic:claude-opus-5-6")


FAKE_MCP = Path(__file__).resolve().parent / "fake_mcp_server.py"


def write_mcp_config(path: Path, **server) -> Path:
    config = {"command": sys.executable, "args": [str(FAKE_MCP)]}
    config.update(server)
    path.write_text(json.dumps({"mcpServers": {"fake": config}}), encoding="utf-8")
    return path


class McpClientTests(unittest.TestCase):
    """MCP servers over stdio and Streamable HTTP (app/mcp.py)."""

    def _tmpdir(self):
        """A temporary folder removed after the MCP servers are stopped:
        on Windows a running server's working folder cannot be deleted."""
        import contextlib
        path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, path, True)
        return contextlib.nullcontext(path)

    def _manager(self, tmp: Path, **server):
        from app.mcp import McpManager, load_config
        from app.tools import command_env
        manager = McpManager(load_config(write_mcp_config(tmp / "mcp.json", **server)), tmp, command_env)
        self.addCleanup(manager.close)
        return manager

    def test_config_is_checked(self):
        from app.mcp import load_config
        with self._tmpdir() as tmp:
            path = Path(tmp) / "mcp.json"
            for bad in (
                {},
                {"mcpServers": {"x": {}}},
                {"mcpServers": {"x": {"command": "a", "url": "http://x"}}},
                {"mcpServers": {"bad name": {"command": "a"}}},
                {"mcpServers": {"x": {"url": "ftp://x"}}},
                {"mcpServers": {"x": {"command": "a", "agents": ["nobody"]}}},
                {"mcpServers": {"x": {"command": "a", "env": {"A": 1}}}},
            ):
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError, msg=bad):
                    load_config(path, AGENT_BY_ID)
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)

    def test_config_with_a_bom_or_utf16_is_handled(self):
        from app.mcp import load_config
        with self._tmpdir() as tmp:
            path = Path(tmp) / "mcp.json"
            text = json.dumps({"mcpServers": {"x": {"command": "a", "agents": ["researcher"]}}})
            # What Windows PowerShell 5.1 writes with Set-Content -Encoding utf8.
            path.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
            servers = load_config(path, AGENT_BY_ID)
            self.assertEqual([s.name for s in servers], ["x"])
            # What Out-File writes by default.
            path.write_bytes(text.encode("utf-16"))
            with self.assertRaisesRegex(ValueError, "save it as UTF-8"):
                load_config(path, AGENT_BY_ID)

    def test_tool_names(self):
        from app.mcp import tool_name
        self.assertEqual(tool_name("gh", "search.code"), "mcp__gh__search_code")
        long = tool_name("server", "x" * 100)
        self.assertLessEqual(len(long), 64)
        self.assertNotEqual(long, tool_name("server", "x" * 99))

    def test_stdio_server_tools_and_calls(self):
        with self._tmpdir() as tmp:
            root = Path(tmp)
            env = {"AGENT_TEST_SECRET_TOKEN": "hush", "AGENT_TEST_VISIBLE": "seen"}
            with mock.patch.dict(os.environ, env):
                manager = self._manager(
                    root, read_only=["echo", "env"], env={"FROM_CONFIG": "${AGENT_TEST_VISIBLE}"}
                )
                events = []
                tools = manager.tools_for("developer", read_only=False, on_event=lambda *e: events.append(e))
                by_name = {t.tool: t for t in tools}
                self.assertEqual(sorted(by_name), ["echo", "env", "fail", "write_note"])
                self.assertEqual(events[0][0], "MCP_SERVER_STARTED")
                self.assertFalse(by_name["echo"].needs_approval)
                self.assertTrue(by_name["write_note"].needs_approval)
                self.assertEqual(by_name["echo"].name, "mcp__fake__echo")
                self.assertEqual(by_name["echo"].schema()["function"]["parameters"]["required"], ["text"])
                self.assertEqual(manager.call(by_name["echo"], {"text": "hi"}), "echo: hi")
                self.assertEqual(manager.call(by_name["write_note"], {"text": "n"}), "wrote note.txt\n[image content omitted]")
                self.assertEqual((root / "note.txt").read_text(encoding="utf-8"), "n")
                self.assertEqual(manager.call(by_name["fail"], {}), "MCP tool error: it broke")
                # Secrets of the server process are not passed on; the config's env is.
                self.assertEqual(manager.call(by_name["env"], {"name": "AGENT_TEST_SECRET_TOKEN"}), "(unset)")
                self.assertEqual(manager.call(by_name["env"], {"name": "FROM_CONFIG"}), "seen")
                read_only = manager.tools_for("developer", read_only=True)
                self.assertEqual(sorted(t.tool for t in read_only), ["echo", "env"])
                self.assertEqual(manager.status()[0]["state"], "running")

    def test_agents_and_tools_filters(self):
        with self._tmpdir() as tmp:
            manager = self._manager(Path(tmp), agents=["researcher"], tools=["echo"])
            self.assertEqual(manager.tools_for("developer", read_only=False), [])
            self.assertEqual([t.tool for t in manager.tools_for("researcher", read_only=False)], ["echo"])

    def test_a_stopped_server_is_started_again(self):
        with self._tmpdir() as tmp:
            manager = self._manager(Path(tmp))
            echo = next(t for t in manager.tools_for("qa", read_only=False) if t.tool == "echo")
            server = manager._servers["fake"]
            server.client.process.kill()
            server.client.process.wait()
            self.assertEqual(manager.call(echo, {"text": "again"}), "echo: again")

    def test_a_server_that_cannot_start_is_skipped(self):
        with self._tmpdir() as tmp:
            manager = self._manager(Path(tmp), command="no-such-mcp-server-xyz", args=[])
            events = []
            self.assertEqual(manager.tools_for("qa", read_only=False, on_event=lambda *e: events.append(e)), [])
            self.assertEqual(events[0][0], "MCP_SERVER_FAILED")
            self.assertEqual(manager.status()[0]["state"], "failed")
            # Not tried again at once.
            self.assertEqual(manager.tools_for("qa", read_only=False, on_event=lambda *e: events.append(e)), [])
            self.assertEqual(len(events), 1)

    def test_http_server(self):
        from http.server import BaseHTTPRequestHandler
        from app.mcp import McpManager, McpServerConfig
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((body.get("method"), self.headers.get("Mcp-Session-Id"), self.headers.get("Authorization")))
                if "id" not in body:
                    self.send_response(202)
                    self.end_headers()
                    return
                if body["method"] == "initialize":
                    result = {"protocolVersion": "2025-06-18", "capabilities": {}}
                elif body["method"] == "tools/list":
                    result = {"tools": [{"name": "lookup", "inputSchema": {"type": "object"}}]}
                else:
                    result = {"content": [{"type": "text", "text": "found " + body["params"]["arguments"]["q"]}]}
                answer = {"jsonrpc": "2.0", "id": body["id"], "result": result}
                if body["method"] == "tools/call":
                    data = f"event: message\ndata: {json.dumps(answer)}\n\n".encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                else:
                    data = json.dumps(answer).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                if body["method"] == "initialize":
                    self.send_header("Mcp-Session-Id", "sess-1")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = f"http://127.0.0.1:{httpd.server_address[1]}/mcp"
        with self._tmpdir() as tmp, mock.patch.dict(os.environ, {"AGENT_TEST_MCP_TOKEN": "t0k"}):
            config = McpServerConfig(name="remote", url=url, headers={"Authorization": "Bearer ${AGENT_TEST_MCP_TOKEN}"}, read_only=("lookup",))
            manager = McpManager([config], Path(tmp), dict)
            with mock.patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}):
                tools = manager.tools_for("qa", read_only=True)
                self.assertEqual([t.name for t in tools], ["mcp__remote__lookup"])
                self.assertEqual(manager.call(tools[0], {"q": "x"}), "found x")
        self.assertEqual(seen[0], ("initialize", None, "Bearer t0k"))
        self.assertEqual(seen[-1][1], "sess-1")


class McpTeam:
    """Mock team whose developer calls the fake MCP server's write_note."""

    def __init__(self, tool="mcp__fake__write_note"):
        from app.provider import MockProvider
        self.mock = MockProvider()
        self.tool = tool
        self.seen_tools = {}

    def chat(self, messages, tools=None, on_activity=None):
        from app.provider import ChatResult
        agent = agent_of(messages)
        self.seen_tools[agent] = sorted(t["function"]["name"] for t in tools or [])
        if agent == "developer" and not any(m.get("role") == "tool" for m in messages):
            return ChatResult(content="Writing a note.", tool_calls=[tool_call("m1", self.tool, {"text": "from mcp"})])
        return self.mock.chat(messages, tools, on_activity)


class WorkflowMcpTests(CrashTestCase):
    def _tmpdir(self):
        """A temporary folder removed after the MCP servers are stopped:
        on Windows a running server's working folder cannot be deleted."""
        import contextlib
        path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, path, True)
        return contextlib.nullcontext(path)

    def _manager(self, root: Path, **extra):
        (root / "workspace").mkdir(parents=True, exist_ok=True)
        config = write_mcp_config(root / "mcp.json", **extra.pop("server", {}))
        manager = WorkflowManager(self._settings(root, mcp_config=config, snapshots=False, **extra))
        self.addCleanup(manager.close)
        manager.provider = McpTeam()
        return manager

    def test_mcp_tool_with_side_effects_waits_for_approval(self):
        with self._tmpdir() as tmp:
            root = Path(tmp)
            manager = self._manager(root, server={"read_only": ["echo"]})
            run = manager.create_run("Write a note", "bugfix")
            deadline = time.time() + 15
            approval = None
            while time.time() < deadline and approval is None:
                pending = [a for a in manager.get_run_detail(run["id"])["approvals"] if a["status"] == "pending"]
                approval = pending[0] if pending else None
                time.sleep(0.02)
            self.assertIsNotNone(approval)
            self.assertEqual(approval["action"], "mcp__fake__write_note")
            self.assertEqual(approval["payload"]["mcp_server"], "fake")
            self.assertEqual(approval["payload"]["arguments"], {"text": "from mcp"})
            self.assertFalse((root / "workspace" / "note.txt").exists())
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed")
            self.assertEqual((root / "workspace" / "note.txt").read_text(encoding="utf-8"), "from mcp")
            types = [e["type"] for e in detail["events"]]
            self.assertEqual(types.count("MCP_SERVER_STARTED"), 1)
            self.assertIn("mcp__fake__echo", manager.provider.seen_tools["investigator"])

    def test_read_only_workflow_gets_only_read_only_tools(self):
        if not HAS_GIT:
            self.skipTest("git not installed")
        with self._tmpdir() as tmp:
            root = Path(tmp)
            manager = self._manager(root, server={"read_only": ["echo"]})
            make_git_repo(root / "workspace")
            run = manager.create_run("Review", "code-review", "HEAD~1...HEAD")
            detail = wait_for_run(manager, run["id"])
            self.assertEqual(detail["status"], "completed")
            tools = manager.provider.seen_tools["qa"]
            self.assertIn("mcp__fake__echo", tools)
            self.assertNotIn("mcp__fake__write_note", tools)

    def test_sandbox_require_refuses_unsandboxed_mcp_tools(self):
        with self._tmpdir() as tmp:
            root = Path(tmp)
            manager = self._manager(root, sandbox="docker", sandbox_require=True)
            run = manager.create_run("Write a note", "bugfix")
            detail = wait_for_run(manager, run["id"], approve=False)
            errors = [e for e in detail["events"] if e["type"] == "TOOL_CALL_ERROR"]
            self.assertIn("AGENT_SANDBOX_REQUIRE=1", errors[0]["data"]["output"])
            self.assertEqual(detail["approvals"], [])
            self.assertFalse((root / "workspace" / "note.txt").exists())

    def test_mcp_endpoint_and_settings(self):
        with self._tmpdir() as tmp:
            root = Path(tmp)
            manager = self._manager(root)
            self.assertTrue(manager.settings.public_dict()["mcp_config"])
            self.assertEqual(manager.mcp.status()[0]["state"], "not_started")
            from dataclasses import replace
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            handler = make_handler(manager, replace(manager.settings, port=port))
            httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/mcp")
                body = json.loads(conn.getresponse().read())
                conn.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
            self.assertEqual(body["servers"][0]["name"], "fake")


class ParallelTeam:
    """Mock team that records which agents work at the same time.

    ``slow`` agents take ``delay`` seconds; ``commands`` agents first ask
    for a run_command; ``fail`` agents raise ``error``; ``verdicts`` maps an
    agent to the verdicts it gives on its successive runs.
    """

    def __init__(self, slow=(), delay=0.3, commands=(), fail=None, error=None, verdicts=None, crash=None):
        from app.provider import MockProvider
        self.mock = MockProvider()
        self.slow, self.delay, self.commands = set(slow), delay, set(commands)
        self.fail, self.error, self.crash = fail, error, crash
        self.verdicts = {k: list(v) for k, v in (verdicts or {}).items()}
        self.lock = threading.Lock()
        self.active: set[str] = set()
        self.max_active = 0
        self.prompts: dict[str, str] = {}
        self.calls: dict[str, int] = {}

    def chat(self, messages, tools=None, on_activity=None):
        from app.provider import ChatResult
        agent = agent_of(messages)
        with self.lock:
            self.calls[agent] = self.calls.get(agent, 0) + 1
            self.prompts[agent] = messages[1]["content"]
            self.active.add(agent)
            self.max_active = max(self.max_active, len(self.active))
        try:
            if agent in self.slow:
                time.sleep(self.delay)
            if agent == self.crash:
                self.crash = None
                raise SimulatedCrash()
            if agent == self.fail:
                raise self.error
            if agent in self.commands and not any(m.get("role") == "tool" for m in messages):
                return ChatResult(content="Running.", tool_calls=[
                    tool_call(f"c-{agent}", "run_command", {"command": "python --version"})])
            result = self.mock.chat(messages, tools, on_activity)
            if agent in self.verdicts and self.verdicts[agent]:
                verdict = self.verdicts[agent].pop(0)
                result.content = result.content.replace("VERDICT: PASS", f"VERDICT: {verdict}")
            return result
        finally:
            with self.lock:
                self.active.discard(agent)


class ParallelStepTests(CrashTestCase):
    def _manager(self, root: Path, team, **extra):
        (root / "workspace").mkdir(parents=True, exist_ok=True)
        extra.setdefault("snapshots", False)
        manager = WorkflowManager(self._settings(root, **extra))
        manager.provider = team
        return manager

    def test_groups_run_at_the_same_time_with_the_same_inputs(self):
        team = ParallelTeam(slow=("researcher", "analyzer", "investigator"))
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), team)
            detail = wait_for_run(manager, manager.create_run("Add a feature")["id"], timeout=60)
        self.assertEqual(detail["status"], "completed")
        # All three slow steps were waiting for the model at the same moment.
        self.assertEqual(team.max_active, 3)
        # Siblings do not see each other's output; the developer sees all three.
        self.assertIn("Output from tech-lead", team.prompts["investigator"])
        self.assertNotIn("Output from researcher", team.prompts["analyzer"])
        self.assertNotIn("Output from analyzer", team.prompts["investigator"])
        for agent in ("researcher", "analyzer", "investigator"):
            self.assertIn(f"Output from {agent}", team.prompts["developer"])
        groups = [e["data"]["agents"] for e in detail["events"] if e["type"] == "PARALLEL_STARTED"]
        self.assertEqual(groups, [["researcher", "analyzer", "investigator"],
                                  ["unit-test", "integration-test", "system-test"]])
        self.assertEqual(len(detail["checkpoints"]), 13)
        self.assertEqual(
            WORKFLOWS["feature"].public_dict()["parallel_groups"],
            [["researcher", "analyzer", "investigator"], ["unit-test", "integration-test", "system-test"]],
        )

    def test_parallel_can_be_turned_off(self):
        team = ParallelTeam(slow=("researcher", "analyzer"), delay=0.05)
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), team, parallel_steps=False)
            detail = wait_for_run(manager, manager.create_run("Add a feature")["id"], timeout=30)
        self.assertEqual(detail["status"], "completed")
        self.assertEqual(team.max_active, 1)
        self.assertIn("Output from researcher", team.prompts["analyzer"])
        self.assertFalse([e for e in detail["events"] if e["type"] == "PARALLEL_STARTED"])

    def test_approvals_of_parallel_steps_wait_together(self):
        team = ParallelTeam(commands=("unit-test", "integration-test"))
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), team)
            run_id = manager.create_run("Add a feature")["id"]
            deadline = time.time() + 20
            pending = []
            while time.time() < deadline:
                detail = manager.get_run_detail(run_id)
                for approval in detail["approvals"]:
                    # Approve the developer's write; keep the commands waiting.
                    if approval["status"] == "pending" and approval["action"] == "write_file":
                        manager.decide_approval(run_id, approval["id"], "approved")
                pending = [a for a in detail["approvals"] if a["status"] == "pending" and a["action"] == "run_command"]
                if len(pending) == 2:
                    break
                time.sleep(0.02)
            self.assertEqual(len(pending), 2)
            self.assertEqual(manager.get_run_detail(run_id)["status"], "waiting_approval")
            manager.decide_approval(run_id, pending[0]["id"], "rejected")
            time.sleep(0.3)
            # The other approval still waits, so the run does too.
            self.assertEqual(manager.get_run_detail(run_id)["status"], "waiting_approval")
            manager.decide_approval(run_id, pending[1]["id"], "rejected")
            detail = wait_for_run(manager, run_id, timeout=20)
        self.assertEqual(detail["status"], "completed")
        approvals = {cp["agent_id"] for cp in detail["checkpoints"]}
        self.assertIn("integration-test", approvals)

    def test_a_failing_step_stops_its_siblings(self):
        from app.provider import ProviderError
        team = ParallelTeam(slow=("researcher", "investigator"), delay=2.0,
                            fail="analyzer", error=ProviderError("bad request", retryable=False))
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), team)
            started = time.monotonic()
            detail = wait_for_run(manager, manager.create_run("Add a feature")["id"], timeout=30)
        self.assertEqual(detail["status"], "failed")
        self.assertIn("bad request", detail["error"])
        error = [e for e in detail["events"] if e["type"] == "RUN_ERROR"][-1]
        self.assertEqual(error["data"]["reason"], "provider_error")
        self.assertEqual(team.calls.get("developer"), None)
        self.assertLess(time.monotonic() - started, 6)
        self.assertTrue(detail["resumable"])
        # A sibling whose model call was already under way may still finish.
        self.assertIn(detail["resume_from"], ("researcher", "analyzer"))

    def test_fix_loop_after_a_parallel_test_step_fails(self):
        team = ParallelTeam(verdicts={"integration-test": ["FAIL", "PASS"]})
        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), team)
            detail = wait_for_run(manager, manager.create_run("Add a feature")["id"], timeout=30)
        self.assertEqual(detail["status"], "completed")
        fixes = [e for e in detail["events"] if e["type"] == "FIX_ATTEMPT_STARTED"]
        self.assertEqual(len(fixes), 1)
        self.assertEqual(fixes[0]["data"]["failed_agent"], "integration-test")
        self.assertEqual(team.calls["unit-test"], 2)
        self.assertEqual(detail["fix_loop"]["attempts"][0]["failed_agent"], "integration-test")

    def test_resume_inside_a_group_reruns_only_the_unfinished_steps(self):
        team = ParallelTeam(slow=("investigator",), delay=0.3, crash="investigator")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = self._settings(root, snapshots=False)
            (root / "workspace").mkdir(parents=True)
            run_id = self._run_until_crash(settings, team, workflow="feature")
            manager = self._restart(settings, team)
            detail = manager.get_run_detail(run_id)
            self.assertEqual(detail["status"], "interrupted")
            self.assertEqual(detail["resume_from"], "investigator")
            done = {cp["agent_id"] for cp in detail["checkpoints"]}
            self.assertTrue({"researcher", "analyzer"} <= done)
            manager.resume_run(run_id)
            detail = wait_for_run(manager, run_id, timeout=30)
        self.assertEqual(detail["status"], "completed")
        self.assertEqual(team.calls["researcher"], 1)
        self.assertEqual(team.calls["analyzer"], 1)
        self.assertEqual(team.calls["investigator"], 2)
        # The resumed investigator still sees only what came before the group.
        self.assertNotIn("Output from researcher", team.prompts["investigator"])


class WorkspaceLockTests(CrashTestCase):
    def test_lock_is_exclusive_and_released(self):
        from app.locks import WorkspaceLock
        with tempfile.TemporaryDirectory() as tmp:
            first = WorkspaceLock(Path(tmp) / "ws", directory=Path(tmp) / "locks")
            second = WorkspaceLock(Path(tmp) / "ws", directory=Path(tmp) / "locks")
            other = WorkspaceLock(Path(tmp) / "other", directory=Path(tmp) / "locks")
            self.assertTrue(first.acquire({"run_id": "a"}))
            self.assertFalse(second.acquire({"run_id": "b"}))
            self.assertTrue(other.acquire({"run_id": "c"}))
            self.assertEqual(second.holder()["run_id"], "a")
            first.release()
            self.assertTrue(second.acquire({"run_id": "b"}))
            second.release()
            other.release()

    def _manager(self, root: Path, name: str):
        (root / "workspace").mkdir(parents=True, exist_ok=True)
        manager = WorkflowManager(self._settings(root, database=root / f"{name}.db", snapshots=False))
        manager.provider = ScriptedDeveloper()
        return manager

    def test_second_writing_run_waits_for_the_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Two servers (two databases) on one workspace.
            one, two = self._manager(root, "one"), self._manager(root, "two")
            first = one.create_run("First", "bugfix")["id"]
            deadline = time.time() + 10
            while time.time() < deadline and not one.get_run_detail(first)["approvals"]:
                time.sleep(0.02)
            second = two.create_run("Second", "bugfix")["id"]
            deadline = time.time() + 10
            while time.time() < deadline:
                events = [e["type"] for e in two.get_run_detail(second)["events"]]
                if "WORKSPACE_LOCK_WAIT" in events:
                    break
                time.sleep(0.02)
            detail = two.get_run_detail(second)
            self.assertEqual(detail["status"], "queued")
            wait = next(e for e in detail["events"] if e["type"] == "WORKSPACE_LOCK_WAIT")
            self.assertEqual(wait["data"]["holder"]["run_id"], first)
            self.assertNotIn("RUN_STARTED", [e["type"] for e in detail["events"]])
            self.assertEqual(wait_for_run(one, first)["status"], "completed")
            detail = wait_for_run(two, second)
            self.assertEqual(detail["status"], "completed")
            types = [e["type"] for e in detail["events"]]
            self.assertLess(types.index("WORKSPACE_LOCK_ACQUIRED"), types.index("RUN_STARTED"))

    def test_waiting_run_can_be_cancelled_and_read_only_runs_do_not_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            one, two = self._manager(root, "one"), self._manager(root, "two")
            first = one.create_run("First", "bugfix")["id"]
            deadline = time.time() + 10
            while time.time() < deadline and not one.get_run_detail(first)["approvals"]:
                time.sleep(0.02)
            second = two.create_run("Second", "bugfix")["id"]
            deadline = time.time() + 10
            while time.time() < deadline and "WORKSPACE_LOCK_WAIT" not in [
                e["type"] for e in two.get_run_detail(second)["events"]
            ]:
                time.sleep(0.02)
            two.cancel_run(second)
            self.assertEqual(wait_for_run(two, second, approve=False)["status"], "cancelled")
            if HAS_GIT:
                make_git_repo(root / "workspace")
                review = two.create_run("Review", "code-review", "HEAD~1...HEAD")["id"]
                self.assertEqual(wait_for_run(two, review, approve=False)["status"], "completed")
            self.assertEqual(wait_for_run(one, first)["status"], "completed")


class PackagingTests(unittest.TestCase):
    def test_version_matches_pyproject(self):
        import re
        from app import __version__
        text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
        self.assertEqual(re.search(r'^version = "([^"]+)"', text, re.M).group(1), __version__)

    def test_cli_version_and_eval(self):
        from app import __version__
        from app.cli import main
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            main(["--version"])
        self.assertIn(__version__, out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["eval", "--label", "mock"]), 0)
        self.assertIn("== mock:", out.getvalue())

    def test_cli_serve_sets_the_environment(self):
        from app.cli import main
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}), \
                mock.patch("app.server.serve") as serve:
            self.assertEqual(main(["serve", "--port", "9999", "--workspace", tmp, "--mock"]), 0)
            self.assertEqual(os.environ["AGENT_PORT"], "9999")
            self.assertEqual(os.environ["AGENT_WORKSPACE"], tmp)
            self.assertEqual(os.environ["AGENT_MOCK"], "1")
        serve.assert_called_once()


class WriteEverywhereTeam:
    """Every agent asks for write_file and run_command once, then answers.

    Stands for a model that ignores "do not fix": the read-only workflows
    must refuse both calls without asking the user."""

    def __init__(self):
        self.seen_tools = {}

    def chat(self, messages, tools=None, on_activity=None):
        from app.provider import ChatResult
        agent = agent_of(messages)
        self.seen_tools[agent] = sorted(t["function"]["name"] for t in tools or [])
        if any(m.get("role") == "tool" for m in messages):
            return ChatResult(content=f"## {agent} report\n\n- Nothing was changed.")
        return ChatResult(content="", tool_calls=[
            tool_call(f"{agent}-w", "write_file", {"path": "fixed.py", "content": "x = 1\n"}),
            tool_call(f"{agent}-c", "run_command", {"command": "git status"}),
        ])


class AnalysisBrainstormingTests(CrashTestCase):
    """The read-only analysis and brainstorming workflows."""

    def test_both_are_read_only_reports_without_build_agents(self):
        from app.workflows import NO_CHANGES
        for workflow_id in ("analysis", "brainstorming"):
            workflow = WORKFLOWS[workflow_id]
            self.assertTrue(workflow.read_only, workflow_id)
            self.assertFalse(workflow.requires_target, workflow_id)
            self.assertIsNone(workflow.fix_loop, workflow_id)
            self.assertEqual(workflow.result_agent, workflow.steps[-1].agent_id)
            self.assertEqual(len(set(workflow.agent_ids)), len(workflow.steps), workflow_id)
            for agent_id in ("developer", "unit-test", "integration-test", "system-test"):
                self.assertNotIn(agent_id, workflow.agent_ids, workflow_id)
            for step in workflow.steps:
                tools = effective_tools(workflow, step, AGENT_BY_ID[step.agent_id])
                self.assertFalse(set(tools) & APPROVAL_REQUIRED, step.agent_id)
                self.assertIn("read_file", tools, step.agent_id)
                self.assertIn(NO_CHANGES, step.instructions, step.agent_id)
        report = WORKFLOWS["analysis"].steps[-1].instructions
        for heading in ("Root-cause hypotheses", "Fix ideas", "Open questions"):
            self.assertIn(heading, report)
        plan = WORKFLOWS["brainstorming"].steps[-1].instructions
        for heading in ("Feature ideas", "Technology options", "Architecture", "Side effects", "Plan"):
            self.assertIn(heading, plan)
        self.assertEqual(
            WORKFLOWS["brainstorming"].public_dict()["parallel_groups"],
            [["researcher", "analyzer", "investigator"]],
        )

    def test_mock_analysis_runs_its_agents_and_returns_the_report(self):
        from app.reports import run_report
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = WorkflowManager(self._settings(root, snapshots=False))
            run = manager.create_run("Why does average() crash on an empty list?", workflow="analysis")
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["approvals"], [])
            started = [e["agent_id"] for e in detail["events"] if e["type"] == "AGENT_STARTED"]
            self.assertEqual(started, ["analyzer", "researcher", "investigator", "architect", "tech-lead"])
            self.assertEqual(detail["agent_status"]["developer"], "skipped")
            self.assertIn("tech-lead output", detail["result"])
            report = run_report(manager.store.get_run(run["id"]))
            self.assertTrue(report.startswith("# Analysis report\n"))
            self.assertIn("read-only", report)
            self.assertIn("Why does average() crash", report)
            self.assertIn("tech-lead output", report)

    def test_mock_brainstorming_explores_in_parallel(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = WorkflowManager(self._settings(root, snapshots=False))
            run = manager.create_run("Plan an export to CSV feature", workflow="brainstorming")
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["approvals"], [])
            started = [e["agent_id"] for e in detail["events"] if e["type"] == "AGENT_STARTED"]
            self.assertEqual(started[0], "po")
            self.assertEqual(set(started[1:4]), {"researcher", "analyzer", "investigator"})
            self.assertEqual(started[4:], ["architect", "tech-lead"])
            self.assertIn("tech-lead output", detail["result"])
            # A read-only run never waits for the workspace lock.
            self.assertNotIn("WORKSPACE_LOCK_WAIT", [e["type"] for e in detail["events"]])

    def test_a_model_that_tries_to_fix_changes_nothing(self):
        for workflow_id in ("analysis", "brainstorming", "requirement-analysis"):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manager = WorkflowManager(self._settings(root, snapshots=False))
                manager.provider = WriteEverywhereTeam()
                run = manager.create_run("Fix the crash", workflow=workflow_id)
                detail = wait_for_run(manager, run["id"], approve=True)
                self.assertEqual(detail["status"], "completed", detail.get("error"))
                self.assertEqual(detail["approvals"], [], workflow_id)
                self.assertFalse((root / "workspace" / "fixed.py").exists(), workflow_id)
                for agent_id, tools in manager.provider.seen_tools.items():
                    self.assertNotIn("write_file", tools, agent_id)
                    self.assertNotIn("run_command", tools, agent_id)
                errors = [e for e in detail["events"] if e["type"] == "TOOL_CALL_ERROR"]
                self.assertEqual(len(errors), 2 * len(WORKFLOWS[workflow_id].steps), workflow_id)
                self.assertIn("not available", errors[0]["data"]["output"])
                self.assertIn("Nothing was changed", detail["result"])

    def test_read_only_executor_refuses_side_effects_before_asking(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "a.txt").write_text("hello", encoding="utf-8")
            asked = []
            executor = ToolExecutor(
                workspace, approval_callback=lambda *a: asked.append(a) or True, read_only=True
            )
            with self.assertRaises(ToolError) as caught:
                executor.execute("analyzer", "write_file", {"path": "b.txt", "content": "x"})
            self.assertIn("read-only", str(caught.exception))
            with self.assertRaises(ToolError):
                executor.execute("analyzer", "run_command", {"command": "git status"})
            self.assertEqual(asked, [])
            self.assertFalse((workspace / "b.txt").exists())
            self.assertEqual(executor.execute("analyzer", "read_file", {"path": "a.txt"}), "hello")
            # Without read_only the same executor asks as before.
            normal = ToolExecutor(workspace, approval_callback=lambda *a: asked.append(a) or False)
            normal.execute("analyzer", "write_file", {"path": "b.txt", "content": "x"})
            self.assertEqual(len(asked), 1)

    def test_read_only_executor_refuses_mcp_tools_that_need_approval(self):
        from app.mcp import McpTool

        class FakeMcp:
            calls = []

            def call(self, tool, arguments):
                self.calls.append(tool.name)
                return "ok"

        writer = McpTool(name="mcp__fake__write_note", server="fake", tool="write_note",
                         description="", input_schema={}, needs_approval=True)
        reader = McpTool(name="mcp__fake__echo", server="fake", tool="echo",
                         description="", input_schema={}, needs_approval=False)
        mcp = FakeMcp()
        with tempfile.TemporaryDirectory() as tmp:
            executor = ToolExecutor(
                Path(tmp), approval_callback=lambda *a: True, mcp=mcp,
                mcp_tools={writer.name: writer, reader.name: reader}, read_only=True,
            )
            with self.assertRaises(ToolError):
                executor.execute("analyzer", writer.name, {"text": "x"})
            self.assertEqual(executor.execute("analyzer", reader.name, {"text": "x"}), "ok")
            self.assertEqual(mcp.calls, [reader.name])

    def test_report_endpoint(self):
        from app.reports import report_filename, run_report
        self.assertIsNone(run_report({"id": "r1", "workflow": "analysis", "result": ""}))
        failed = run_report({
            "id": "r1", "workflow": "bugfix", "status": "failed", "task": "t",
            "result": "QA report", "error": "QA failed", "created_at": "x",
        })
        self.assertIn("did not complete (QA failed)", failed)
        self.assertEqual(report_filename({"id": "a/b", "workflow": "../x"}), "x-ab.md")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            settings = self._settings(root, snapshots=False, port=port)
            manager = WorkflowManager(settings)
            server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(manager, settings))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def get(path):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
                    response = conn.getresponse()
                    body = response.read().decode("utf-8")
                    headers = dict(response.getheaders())
                    conn.close()
                    return response.status, headers, body

                self.assertEqual(get("/api/runs/nope/report")[0], 404)
                run = manager.create_run("Plan a CSV export", workflow="brainstorming")
                wait_for_run(manager, run["id"], approve=False)
                status, headers, body = get(f"/api/runs/{run['id']}/report")
                self.assertEqual(status, 200, body)
                self.assertTrue(headers["Content-Type"].startswith("text/markdown"))
                self.assertIn(f'filename="brainstorming-{run["id"]}.md"', headers["Content-Disposition"])
                self.assertTrue(body.startswith("# Brainstorming report\n"))
                self.assertIn("Plan a CSV export", body)
            finally:
                server.shutdown()
                server.server_close()
        from app.dashboard import DASHBOARD_HTML
        from app.openapi import OPENAPI
        self.assertIn("/report", DASHBOARD_HTML)
        self.assertIn("/api/runs/{run_id}/report", OPENAPI["paths"])


class QuestionTeam:
    """Mock team whose analyzer asks the user one question, then answers
    with what the tool returned. ``crash_on_turn`` crashes that analyzer
    turn once; every agent's user prompt is kept in ``prompts``."""

    def __init__(self, crash_on_turn=None, tool="ask_user"):
        from app.provider import MockProvider
        self.mock = MockProvider()
        self.crash_on_turn = crash_on_turn
        self.tool = tool
        self.tool_results = []
        self.prompts = {}

    def chat(self, messages, tools=None, on_activity=None):
        from app.provider import ChatResult
        agent = agent_of(messages)
        self.prompts[agent] = next(m["content"] for m in messages if m.get("role") == "user")
        if agent != "analyzer":
            return self.mock.chat(messages, tools, on_activity)
        turn = sum(1 for m in messages if m.get("role") == "assistant")
        if turn == self.crash_on_turn:
            self.crash_on_turn = None
            raise SimulatedCrash()
        if turn == 0:
            return ChatResult(content="", tool_calls=[tool_call(
                "q1", self.tool, {"question": "Which Python version?", "options": ["3.11", "3.12"]})])
        result = next(m["content"] for m in messages if m.get("role") == "tool")
        self.tool_results.append(result)
        return ChatResult(content=f"## analyzer scope\n\n{result}")


def wait_for_pending(manager, run_id, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        pending = [a for a in manager.get_run_detail(run_id)["approvals"] if a["status"] == "pending"]
        if pending:
            return pending[0]
        time.sleep(0.02)
    raise AssertionError("no pending approval")


class AskUserTests(CrashTestCase):
    """ask_user: an agent of analysis or brainstorming asks, the run waits."""

    def _manager(self, root, provider, **extra):
        manager = WorkflowManager(self._settings(root, snapshots=False, **extra))
        manager.provider = provider
        return manager

    def test_only_exploring_steps_may_ask(self):
        for workflow_id in ("analysis", "brainstorming"):
            steps = WORKFLOWS[workflow_id].steps
            for step in steps[:-1]:
                self.assertIn("ask_user", step.tools, step.agent_id)
            self.assertNotIn("ask_user", steps[-1].tools)
        for workflow_id in ("feature", "bugfix", "code-review"):
            for step in WORKFLOWS[workflow_id].steps:
                tools = effective_tools(WORKFLOWS[workflow_id], step, AGENT_BY_ID[step.agent_id])
                self.assertNotIn("ask_user", tools, workflow_id)

    def test_answer_reaches_the_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            team = QuestionTeam()
            manager = self._manager(Path(tmp), team)
            run = manager.create_run("Why does it crash?", workflow="analysis")
            question = wait_for_pending(manager, run["id"])
            self.assertEqual(question["action"], "ask_user")
            self.assertEqual(question["payload"], {"question": "Which Python version?", "options": ["3.11", "3.12"]})
            detail = manager.get_run_detail(run["id"])
            self.assertEqual(detail["status"], "waiting_approval")
            asked = [e for e in detail["events"] if e["type"] == "APPROVAL_REQUESTED"]
            self.assertIn("asks the user: Which Python version?", asked[0]["message"])
            with self.assertRaises(ValueError):
                manager.decide_approval(run["id"], question["id"], "approved", answer="  ")
            self.assertIsNotNone(manager.decide_approval(run["id"], question["id"], "approved", answer="3.12"))
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(team.tool_results, ["The user answered: 3.12"])
            self.assertEqual(detail["approvals"][0]["answer"], "3.12")
            decided = [e for e in detail["events"] if e["type"] == "APPROVAL_DECIDED"]
            self.assertEqual(decided[0]["data"]["answer"], "3.12")

    def test_skipped_question_asks_for_an_assumption(self):
        with tempfile.TemporaryDirectory() as tmp:
            team = QuestionTeam()
            manager = self._manager(Path(tmp), team)
            run = manager.create_run("Plan a feature", workflow="analysis")
            question = wait_for_pending(manager, run["id"])
            manager.decide_approval(run["id"], question["id"], "rejected", answer="ignored")
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertIn("did not answer", team.tool_results[0])
            self.assertIsNone(detail["approvals"][0]["answer"])

    def test_question_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            team = QuestionTeam()
            manager = self._manager(Path(tmp), team, max_questions=0)
            run = manager.create_run("Why?", workflow="analysis")
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["approvals"], [])
            self.assertIn("No more questions", team.tool_results[0])

    def test_answer_is_refused_for_other_approvals(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp), snapshots=False))
            run = manager.create_run("Fix the crash", workflow="bugfix")
            approval = wait_for_pending(manager, run["id"])
            self.assertEqual(approval["action"], "write_file")
            with self.assertRaises(ValueError):
                manager.decide_approval(run["id"], approval["id"], "approved", answer="yes")
            self.assertEqual(wait_for_run(manager, run["id"])["status"], "completed")

    def test_resume_reuses_the_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = self._settings(root, snapshots=False)
            manager = self._manager(root, QuestionTeam(crash_on_turn=1))
            run_id = manager.create_run("Why?", workflow="analysis")["id"]
            question = wait_for_pending(manager, run_id)
            manager.decide_approval(run_id, question["id"], "approved", answer="3.11")
            deadline = time.time() + 15
            while time.time() < deadline:
                with manager._lock:
                    if run_id not in manager._active:
                        break
                time.sleep(0.02)
            team = QuestionTeam()
            restarted = self._restart(settings, team)
            restarted.resume_run(run_id)
            detail = wait_for_run(restarted, run_id, approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(len(detail["approvals"]), 1)
            self.assertEqual(team.tool_results, ["The user answered: 3.11"])
            self.assertIn("TOOL_CALL_REPLAYED", [e["type"] for e in detail["events"]])

    def test_executor_checks_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            with self.assertRaises(ToolError):
                ToolExecutor(workspace, lambda *a: True).execute("po", "ask_user", {"question": "x?"})
            asked = []
            executor = ToolExecutor(
                workspace, lambda *a: True, read_only=True,
                question_callback=lambda agent, payload: asked.append((agent, payload)) or "yes",
            )
            for bad in ({"question": ""}, {"question": "x" * 1001}, {"question": "x?", "options": "a"}):
                with self.assertRaises(ToolError, msg=str(bad)[:40]):
                    executor.execute("po", "ask_user", bad)
            options = [f"o{i}" for i in range(9)] + ["  "]
            self.assertEqual(executor.execute("po", "ask_user", {"question": " x? ", "options": options}), "The user answered: yes")
            self.assertEqual(asked, [("po", {"question": "x?", "options": [f"o{i}" for i in range(6)]})])


class PriorWorkTests(CrashTestCase):
    """A run that starts from earlier analysis: prior text or continue_from."""

    def test_prior_reaches_every_agent_and_the_check_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            team = QuestionTeam(tool="list_files")
            manager = WorkflowManager(self._settings(Path(tmp), snapshots=False))
            manager.provider = team
            run = manager.create_run("Check my analysis", workflow="analysis",
                                     prior="  The cache is never cleared.  ")
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["prior"], "The cache is never cleared.")
            self.assertIsNone(detail["parent_run_id"])
            for step in WORKFLOWS["analysis"].steps:
                prompt = team.prompts[step.agent_id]
                self.assertIn("# Prior analysis or plan", prompt)
                self.assertIn("The cache is never cleared.", prompt)
                self.assertIn(step.prior_instructions, prompt)
            self.assertIn("CONFIRMED, REFUTED or UNVERIFIED", team.prompts["analyzer"])
            self.assertIn("Prior analysis check", team.prompts["tech-lead"])

            team = QuestionTeam(tool="list_files")
            manager.provider = team
            plain = manager.create_run("Why?", workflow="analysis")
            wait_for_run(manager, plain["id"], approve=False)
            self.assertNotIn("# Prior analysis", team.prompts["analyzer"])
            self.assertNotIn("CONFIRMED", team.prompts["analyzer"])

    def test_continue_from_a_finished_run(self):
        from app.reports import run_report
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp), snapshots=False))
            first = manager.create_run("Plan a CSV export", workflow="brainstorming")
            first_result = wait_for_run(manager, first["id"], approve=False)["result"]
            second = manager.create_run(
                "Go deeper on the risks", workflow="analysis",
                continue_from=first["id"], prior="Users are on Windows.",
            )
            detail = wait_for_run(manager, second["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["parent_run_id"], first["id"])
            self.assertTrue(detail["prior"].startswith(f"## Result of run {first['id']} (brainstorming)"))
            self.assertIn(first_result.strip(), detail["prior"])
            self.assertTrue(detail["prior"].endswith("## From the user\n\nUsers are on Windows."))
            self.assertIn(f"Continues run `{first['id']}`", run_report(manager.store.get_run(second["id"])))

            with self.assertRaises(ValueError):
                manager.create_run("x", workflow="analysis", continue_from="nope")
            unfinished = manager.store.create_run("x", "analysis")
            with self.assertRaises(ValueError):
                manager.create_run("x", workflow="analysis", continue_from=unfinished["id"])
            with self.assertRaises(ValueError):
                manager.create_run("x", workflow="analysis", prior="x" * 50_001)

    def test_api_accepts_prior_and_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            settings = self._settings(root, snapshots=False, port=port)
            manager = WorkflowManager(settings)
            manager.provider = QuestionTeam()
            server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(manager, settings))
            threading.Thread(target=server.serve_forever, daemon=True).start()

            def post(path, body):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("POST", path, json.dumps(body), {
                    "Host": f"127.0.0.1:{port}", "Content-Type": "application/json"})
                response = conn.getresponse()
                data = json.loads(response.read() or b"{}")
                conn.close()
                return response.status, data

            try:
                self.assertEqual(post("/api/runs", {"task": "t", "prior": 5})[0], 400)
                self.assertEqual(post("/api/runs", {"task": "t", "continue_from": "nope"})[0], 400)
                status, run = post("/api/runs", {"task": "Why?", "workflow": "analysis", "prior": "old notes"})
                self.assertEqual(status, 201, run)
                self.assertEqual(run["prior"], "old notes")
                question = wait_for_pending(manager, run["id"])
                path = f"/api/runs/{run['id']}/approve"
                self.assertEqual(post(path, {"approval_id": question["id"], "decision": "approved", "answer": 3})[0], 400)
                self.assertEqual(post(path, {"approval_id": question["id"], "decision": "approved"})[0], 400)
                status, decided = post(path, {"approval_id": question["id"], "decision": "approved", "answer": "3.12"})
                self.assertEqual(status, 200, decided)
                self.assertEqual(decided["answer"], "3.12")
                self.assertEqual(wait_for_run(manager, run["id"], approve=False)["status"], "completed")
            finally:
                server.shutdown()
                server.server_close()
        from app.dashboard import DASHBOARD_HTML
        for text in ("questionHtml", "continue_from", "id=\"prior\""):
            self.assertIn(text, DASHBOARD_HTML)


EXAMPLE_WORKFLOWS = Path(__file__).resolve().parent.parent / "examples" / "workflows"


def custom_workflow(**overrides):
    """A small valid custom workflow; overrides replace top-level keys."""
    data = {
        "id": "two-step",
        "name": "Two step",
        "description": "Analyzer then QA.",
        "steps": [
            {"agent": "analyzer", "title": "Look", "instructions": "Look closely.",
             "tools": ["list_files", "read_file"]},
            {"agent": "qa", "title": "Verdict"},
        ],
    }
    data.update(overrides)
    return data


class CustomWorkflowFileTests(unittest.TestCase):
    """Loading and checking AGENT_WORKFLOWS files (app/custom_workflows.py)."""

    def _write(self, folder: Path, name: str, data, encoding="utf-8") -> Path:
        path = folder / name
        text = data if isinstance(data, str) else json.dumps(data)
        path.write_text(text, encoding=encoding)
        return path

    def test_examples_load_and_keep_their_promises(self):
        from app.custom_workflows import load_workflows
        workflows = {w.id: w for w in load_workflows(EXAMPLE_WORKFLOWS)}
        self.assertEqual(set(workflows), {"security-review", "quick-fix"})
        review = workflows["security-review"]
        self.assertTrue(review.read_only)
        self.assertEqual(review.source, "security-review.json")
        self.assertEqual(review.public_dict()["parallel_groups"], [["investigator", "researcher"]])
        for step in review.steps:
            tools = effective_tools(review, step, AGENT_BY_ID[step.agent_id])
            self.assertFalse(set(tools) & APPROVAL_REQUIRED, step.agent_id)
        fix = workflows["quick-fix"]
        self.assertFalse(fix.read_only)
        self.assertEqual(fix.fix_loop.fixer, "developer")
        self.assertEqual(fix.fix_loop.gates, ("unit-test", "qa"))
        self.assertTrue(fix.is_gate(fix.agent_ids.index("qa")))
        self.assertEqual(fix.result_agent, "qa")
        public = fix.public_dict()
        self.assertTrue(public["custom"])
        self.assertEqual(public["source"], "quick-fix.toml")
        # Built-in workflows are unchanged and not marked custom.
        self.assertFalse(WORKFLOWS["feature"].public_dict()["custom"])

    def test_every_problem_is_listed_with_its_step(self):
        from app.custom_workflows import WorkflowFileError, parse_document
        bad = {
            "id": "bad-one",
            "colour": "red",
            "read_only": True,
            "fix_loop": {"fixer": "developer", "gates": ["po"]},
            "result_agent": "architect",
            "steps": [
                {"agent": "po", "title": "Frame", "tools": ["write_file", "fly", "mcp__x__y"]},
                {"agent": "nobody", "title": "Who"},
                {"agent": "po", "title": "Again"},
                {"agent": "developer", "title": "Fix", "group": "g1"},
                {"agent": "analyzer", "title": "Look", "group": "g2"},
                {"agent": "researcher", "title": "Dig", "group": "g1"},
                {"agent": "qa"},
            ],
        }
        with self.assertRaises(WorkflowFileError) as caught:
            parse_document(bad, "bad.json")
        message = str(caught.exception)
        for expected in (
            "unknown key(s) 'colour'",
            "step 1 (po): 'write_file' changes the workspace, so a read_only workflow cannot grant it",
            "step 1 (po): unknown tool 'fly'",
            "MCP tools are not listed here",
            "step 2: 'agent': unknown agent 'nobody'",
            "step 3 (po): agent 'po' is already step 1",
            "group 'g2' has one step",
            "the steps of group 'g1' must be next to each other",
            "step 7 (qa): 'title' is required",
            "'result_agent' 'architect' is not one of the steps",
            "a read_only workflow cannot fix anything",
            "the fixer 'developer' must not be in a parallel group",
            "gate 'po' must come after the fixer 'developer'",
        ):
            self.assertIn(expected, message)
        self.assertTrue(message.startswith("bad.json: "), message)

    def test_ids_are_checked(self):
        from app.custom_workflows import WorkflowFileError, parse_document
        for workflow_id, expected in (
            ("feature", "is a built-in workflow"),
            ("Has Spaces", "'id' is required"),
            (None, "'id' is required"),
        ):
            data = custom_workflow(id=workflow_id)
            with self.assertRaises(WorkflowFileError) as caught:
                parse_document(data, "x.json")
            self.assertIn(expected, str(caught.exception), workflow_id)
        with self.assertRaises(WorkflowFileError) as caught:
            parse_document({"workflows": [custom_workflow(), custom_workflow()]}, "x.json")
        self.assertIn("used twice in this file", str(caught.exception))

    def test_last_parallel_group_needs_a_result_agent(self):
        from app.custom_workflows import WorkflowFileError, parse_document
        steps = [
            {"agent": "analyzer", "title": "A", "group": "end"},
            {"agent": "qa", "title": "B", "group": "end"},
        ]
        with self.assertRaises(WorkflowFileError) as caught:
            parse_document(custom_workflow(steps=steps), "x.json")
        self.assertIn("name 'result_agent'", str(caught.exception))
        [workflow] = parse_document(custom_workflow(steps=steps, result_agent="qa"), "x.json")
        self.assertEqual(workflow.result_agent, "qa")
        self.assertEqual(workflow.unit_end(0), 2)

    def test_bom_utf16_bad_json_and_toml_files(self):
        from app.custom_workflows import WorkflowFileError, load_workflows
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Windows PowerShell 5.1 writes a byte order mark.
            bom = self._write(root, "bom.json", custom_workflow(), encoding="utf-8-sig")
            self.assertEqual(load_workflows(bom)[0].id, "two-step")
            toml = self._write(
                root, "bom.toml",
                'id = "toml-one"\n\n[[steps]]\nagent = "qa"\ntitle = "Check"\n',
                encoding="utf-8-sig",
            )
            [workflow] = load_workflows(toml)
            self.assertEqual((workflow.id, workflow.name, workflow.result_agent), ("toml-one", "toml-one", "qa"))
            utf16 = self._write(root, "wide.json", custom_workflow(), encoding="utf-16")
            with self.assertRaises(WorkflowFileError) as caught:
                load_workflows(utf16)
            self.assertIn("UTF-16; save it as UTF-8", str(caught.exception))
            broken = self._write(root, "broken.json", '{"id": "x",\n  "steps": [}\n')
            with self.assertRaises(WorkflowFileError) as caught:
                load_workflows(broken)
            self.assertIn("not valid JSON", str(caught.exception))
            self.assertIn("line 2", str(caught.exception))
            bad_toml = self._write(root, "broken.toml", "id = \n")
            with self.assertRaises(WorkflowFileError) as caught:
                load_workflows(bad_toml)
            self.assertIn("not valid TOML", str(caught.exception))
            yaml = self._write(root, "flow.yaml", "id: x\n")
            with self.assertRaises(WorkflowFileError) as caught:
                load_workflows(yaml)
            self.assertIn(".json or .toml", str(caught.exception))
            with self.assertRaises(WorkflowFileError) as caught:
                load_workflows(root / "missing")
            self.assertIn("no such file or folder", str(caught.exception))

    def test_folder_loads_in_name_order_and_refuses_a_repeated_id(self):
        from app.custom_workflows import WorkflowFileError, all_workflows, load_workflows
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "b.json", custom_workflow(id="bee"))
            self._write(root, "A.json", {"workflows": [custom_workflow(id="ay")]})
            self._write(root, "notes.txt", "not a workflow")
            self.assertEqual([w.id for w in load_workflows(root)], ["ay", "bee"])
            ids = list(all_workflows(root))
            self.assertEqual(ids[:len(WORKFLOWS)], list(WORKFLOWS))
            self.assertEqual(ids[len(WORKFLOWS):], ["ay", "bee"])
            self._write(root, "c.json", custom_workflow(id="ay"))
            with self.assertRaises(WorkflowFileError) as caught:
                load_workflows(root)
            self.assertIn("'ay' is already used in A.json", str(caught.exception))
            self.assertIn("c.json", str(caught.exception))
            self.assertEqual(load_workflows(Path(tmp) / "b.json")[0].id, "bee")
        self.assertEqual(all_workflows(None), WORKFLOWS)

    def test_cli_checks_files(self):
        import contextlib
        import io
        from app.cli import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["workflows", str(EXAMPLE_WORKFLOWS)]), 0)
        self.assertIn("security-review - Security review (custom, security-review.json; read-only)", out.getvalue())
        self.assertIn("investigator + analyzer -> developer", out.getvalue())
        self.assertIn(f"{len(WORKFLOWS) + 2} workflows (2 custom", out.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            bad = self._write(Path(tmp), "bad.json", custom_workflow(id="feature"))
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["workflows", str(bad)]), 2)
            self.assertIn("is a built-in workflow", err.getvalue())


class CustomWorkflowRunTests(CrashTestCase):
    """Custom workflows run on the same engine with the same safety rules."""

    def _manager(self, root: Path, *workflows, **extra) -> WorkflowManager:
        folder = root / "workflows"
        folder.mkdir(parents=True, exist_ok=True)
        for number, data in enumerate(workflows):
            (folder / f"w{number}.json").write_text(json.dumps(data), encoding="utf-8")
        return WorkflowManager(self._settings(root, snapshots=False, workflows_path=folder, **extra))

    def test_custom_workflow_runs_its_steps_and_is_listed(self):
        from app.reports import run_report
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = self._manager(root, custom_workflow())
            listed = {w["id"]: w for w in manager.workflow_list()}
            self.assertEqual(list(listed)[:len(WORKFLOWS)], list(WORKFLOWS))
            self.assertTrue(listed["two-step"]["custom"])
            self.assertEqual(listed["two-step"]["agents"], ["analyzer", "qa"])
            run = manager.create_run("Check the greeting", workflow="two-step")
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            started = [e for e in detail["events"] if e["type"] == "AGENT_STARTED"]
            self.assertEqual([e["agent_id"] for e in started], ["analyzer", "qa"])
            self.assertEqual(started[0]["message"], "Look")
            self.assertEqual(detail["agent_status"]["developer"], "skipped")
            self.assertIn("qa output", detail["result"])
            report = run_report(manager.store.get_run(run["id"]), manager.workflows)
            self.assertTrue(report.startswith("# Two step report\n"), report[:40])
            with self.assertRaises(ValueError) as caught:
                manager.create_run("t", workflow="nope")
            self.assertIn("two-step", str(caught.exception))

    def test_step_instructions_reach_the_prompt_and_tools_are_limited(self):
        from app.provider import MockProvider

        class Seeing(MockProvider):
            def __init__(self):
                self.prompts, self.tools = {}, {}

            def chat(self, messages, tools=None, on_activity=None):
                agent = agent_of(messages)
                self.prompts[agent] = messages[1]["content"]
                self.tools[agent] = sorted(t["function"]["name"] for t in tools or [])
                return super().chat(messages, tools, on_activity)

        with tempfile.TemporaryDirectory() as tmp:
            manager = self._manager(Path(tmp), custom_workflow())
            manager.provider = Seeing()
            run = manager.create_run("Check it", workflow="two-step")
            self.assertEqual(wait_for_run(manager, run["id"], approve=False)["status"], "completed")
            self.assertIn("# Your stage\nLook\n\nLook closely.", manager.provider.prompts["analyzer"])
            self.assertIn("# Workflow\nTwo step: Analyzer then QA.", manager.provider.prompts["analyzer"])
            self.assertEqual(manager.provider.tools["analyzer"], ["list_files", "read_file"])
            # No tools listed: the agent's own tools.
            self.assertEqual(manager.provider.tools["qa"], sorted(AGENT_BY_ID["qa"].tools))

    def test_read_only_custom_workflow_changes_nothing(self):
        data = custom_workflow(
            id="look-only",
            read_only=True,
            steps=[
                {"agent": "developer", "title": "Suggest a fix"},
                {"agent": "unit-test", "title": "Suggest a test", "tools": ["read_file", "ask_user"]},
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = self._manager(root, data)
            manager.provider = WriteEverywhereTeam()
            run = manager.create_run("Fix the crash", workflow="look-only")
            detail = wait_for_run(manager, run["id"], approve=True)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["approvals"], [])
            self.assertFalse((root / "workspace" / "fixed.py").exists())
            for agent_id, tools in manager.provider.seen_tools.items():
                self.assertNotIn("write_file", tools, agent_id)
                self.assertNotIn("run_command", tools, agent_id)
            self.assertEqual(manager.provider.seen_tools["unit-test"], ["ask_user", "read_file"])
            errors = [e for e in detail["events"] if e["type"] == "TOOL_CALL_ERROR"]
            self.assertEqual(len(errors), 4)
            self.assertNotIn("WORKSPACE_LOCK_WAIT", [e["type"] for e in detail["events"]])

    def test_writes_still_need_approval_and_ungranted_tools_are_refused(self):
        granted = custom_workflow(
            id="build",
            steps=[{"agent": "developer", "title": "Build", "tools": ["read_file", "write_file"]}],
        )
        not_granted = custom_workflow(
            id="build-read",
            steps=[{"agent": "developer", "title": "Build", "tools": ["read_file"]}],
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = self._manager(root, granted, not_granted)
            run = manager.create_run("Make the demo file", workflow="build")
            deadline = time.time() + 10
            pending = []
            while time.time() < deadline and not pending:
                pending = [a for a in manager.get_run_detail(run["id"])["approvals"] if a["status"] == "pending"]
                time.sleep(0.02)
            self.assertEqual([a["action"] for a in pending], ["write_file"])
            output = root / "workspace" / "AGENT_DEMO_OUTPUT.md"
            self.assertFalse(output.exists())
            manager.decide_approval(run["id"], pending[0]["id"], "rejected")
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertFalse(output.exists())

            run = manager.create_run("Make the demo file", workflow="build-read")
            detail = wait_for_run(manager, run["id"], approve=True)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["approvals"], [])
            self.assertFalse(output.exists())
            errors = [e for e in detail["events"] if e["type"] == "TOOL_CALL_ERROR"]
            self.assertIn("Tool not available in this stage: write_file", errors[0]["data"]["output"])

    def test_custom_fix_loop_and_resume(self):
        from app.provider import MockProvider, ProviderError
        data = custom_workflow(
            id="fix-it",
            fix_loop={"fixer": "developer", "gates": ["qa"]},
            steps=[
                {"agent": "developer", "title": "Fix"},
                {"agent": "qa", "title": "Check"},
            ],
        )

        class FailOnceThenBreak(MockProvider):
            def __init__(self):
                self.qa_calls = 0
                self.broke = False

            def chat(self, messages, tools=None, on_activity=None):
                agent = agent_of(messages)
                if agent == "qa":
                    self.qa_calls += 1
                    if self.qa_calls == 1:
                        from app.provider import ChatResult
                        return ChatResult(content="Broken.\n\nVERDICT: FAIL")
                    if not self.broke:
                        self.broke = True
                        raise ProviderError("endpoint broke", retryable=False)
                return super().chat(messages, tools, on_activity)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = self._manager(root, data, max_retries=0)
            manager.provider = FailOnceThenBreak()
            run = manager.create_run("Fix it", workflow="fix-it")
            detail = wait_for_run(manager, run["id"], approve=True)
            self.assertEqual(detail["status"], "failed", detail.get("error"))
            self.assertIn("FIX_ATTEMPT_STARTED", [e["type"] for e in detail["events"]])
            self.assertTrue(detail["resumable"])
            # A new server process reads the same file again and resumes.
            manager = self._manager(root, data)
            manager.provider = MockProvider()
            manager.resume_run(run["id"])
            detail = wait_for_run(manager, run["id"], approve=True)
            self.assertEqual(detail["status"], "completed", detail.get("error"))

    def test_bad_file_stops_the_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError) as caught:
                self._manager(root, custom_workflow(steps=[]))
            self.assertIn("'steps' must be a non-empty list", str(caught.exception))
            self.assertFalse((root / "data" / "test.db").exists())

    def test_api_lists_custom_workflows_and_starts_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            manager = self._manager(root, custom_workflow(), port=port)
            server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(manager, manager.settings))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def call(method, path, body=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    headers = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"}
                    conn.request(method, path, body=json.dumps(body) if body else None, headers=headers)
                    response = conn.getresponse()
                    data = response.read()
                    conn.close()
                    return response.status, data
                status, data = call("GET", "/api/workflows")
                self.assertEqual(status, 200)
                listed = {w["id"]: w for w in json.loads(data)["workflows"]}
                self.assertEqual(listed["two-step"]["source"], "w0.json")
                status, data = call("POST", "/api/runs", {"task": "t", "workflow": "two-step"})
                self.assertEqual(status, 201, data)
                run_id = json.loads(data)["id"]
                self.assertEqual(wait_for_run(manager, run_id)["status"], "completed")
                status, data = call("GET", f"/api/runs/{run_id}/report")
                self.assertEqual(status, 200)
                self.assertTrue(data.decode("utf-8").startswith("# Two step report"))
            finally:
                server.shutdown()
                server.server_close()
        from app.dashboard import DASHBOARD_HTML
        self.assertIn("w.custom", DASHBOARD_HTML)


GEMINI_SIG = {"google": {"thought_signature": "CvcQAdHtim/pKv/c0ClPFkYA=="}}


class GeminiFakeEndpoint:
    """Gemini's OpenAI-compatible endpoint, as far as thought signatures go.

    The analyzer's first answer is a list_files call carrying
    extra_content.google.thought_signature. Like Gemini, a later request whose
    history has that call without its signature gets HTTP 400.
    """

    def __init__(self, stream=True):
        self.stream = stream
        self.payloads = []

    def __call__(self, request, timeout):
        payload = json.loads(request.data)
        self.payloads.append(payload)
        history = [m for m in payload["messages"] if m.get("role") == "assistant"]
        for message in history:
            for call in message.get("tool_calls") or []:
                if call.get("extra_content") != GEMINI_SIG:
                    raise http_error(400, body=json.dumps([{"error": {
                        "code": 400, "status": "INVALID_ARGUMENT",
                        "message": "Function call is missing a thought_signature in functionCall parts.",
                    }}]).encode())
        if not history:
            call = {"extra_content": GEMINI_SIG, "function": {"arguments": "{}", "name": "list_files"},
                    "id": "function-call-1", "type": "function"}
            if not self.stream:
                body = {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                    "role": "assistant", "tool_calls": [call]}}]}
                return FakeHTTPResponse(json.dumps(body).encode())
            lines = sse({"choices": [{"delta": {"role": "assistant", "tool_calls": [call]}, "index": 0}]},
                        {"choices": [{"delta": {}, "finish_reason": "tool_calls", "index": 0}]})
            return FakeHTTPResponse(content_type="text/event-stream", lines=lines)
        text = "## Analysis\n\nDone."
        if not self.stream:
            body = {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}
            return FakeHTTPResponse(json.dumps(body).encode())
        lines = sse({"choices": [{"delta": {"role": "assistant", "content": text,
                                           "extra_content": GEMINI_SIG}, "index": 0}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop", "index": 0}]})
        return FakeHTTPResponse(content_type="text/event-stream", lines=lines)


class AnalyzerOnGemini:
    """Mock team whose analyzer talks to the (fake) Gemini endpoint.

    ``crash_on_call`` makes that analyzer call (counted from 1) crash once.
    """

    def __init__(self, stream=True, crash_on_call=None):
        from app.provider import MockProvider, OpenAICompatibleProvider

        self.mock = MockProvider()
        self.gemini = OpenAICompatibleProvider(Settings(
            mock=False, base_url="https://gemini.invalid/v1beta/openai", api_key="k", stream=stream,
        ))
        self.analyzer_calls = 0
        self.crash_on_call = crash_on_call

    def chat(self, messages, tools=None, on_activity=None):
        if agent_of(messages) != "analyzer":
            return self.mock.chat(messages, tools, on_activity)
        self.analyzer_calls += 1
        if self.analyzer_calls == self.crash_on_call:
            self.crash_on_call = None
            raise SimulatedCrash()
        return self.gemini.chat(messages, tools, on_activity)


class GeminiThoughtSignatureTests(CrashTestCase):
    """Gemini's thought signatures survive streaming, history and resume."""

    def _provider(self, stream=True):
        from app.provider import OpenAICompatibleProvider

        return OpenAICompatibleProvider(Settings(
            mock=False, base_url="http://127.0.0.1:1/v1", api_key="k", stream=stream,
        ))

    def test_streamed_signature_is_kept_on_split_and_parallel_calls(self):
        lines = sse(
            {"choices": [{"delta": {"role": "assistant", "content": "Looking",
                                    "extra_content": GEMINI_SIG}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "fc-1", "type": "function", "extra_content": GEMINI_SIG,
                 "function": {"name": "read_file", "arguments": "{\"path\": "}},
            ]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": "\"a.txt\"}"}},
            ]}}]},
            # A parallel call without an index and without a signature, as
            # Gemini sends it: only the first call of a step is signed.
            {"choices": [{"delta": {"tool_calls": [
                {"id": "fc-2", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
            ]}, "finish_reason": "tool_calls"}]},
        )
        with mock.patch("urllib.request.urlopen",
                        return_value=FakeHTTPResponse(content_type="text/event-stream", lines=lines)):
            result = self._provider().chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result.content, "Looking")
        self.assertEqual(result.tool_calls, [
            {"id": "fc-1", "type": "function", "extra_content": GEMINI_SIG,
             "function": {"name": "read_file", "arguments": "{\"path\": \"a.txt\"}"}},
            {"id": "fc-2", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
        ])
        self.assertEqual(result.extra, {"extra_content": GEMINI_SIG})
        self.assertEqual(result.raw["choices"][0]["message"]["extra_content"], GEMINI_SIG)

    def test_non_streamed_signature_is_kept_and_sent_back_unchanged(self):
        call = {"id": "fc-1", "type": "function", "extra_content": GEMINI_SIG,
                "function": {"name": "list_files", "arguments": "{}"}}
        body = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call],
                                         "extra_content": GEMINI_SIG}}]}
        payloads = []

        def fake_urlopen(request, timeout):
            payloads.append(json.loads(request.data))
            return FakeHTTPResponse(json.dumps(body).encode())

        provider = self._provider(stream=False)
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = provider.chat([{"role": "user", "content": "hi"}])
            self.assertEqual(result.tool_calls, [call])
            self.assertEqual(result.extra, {"extra_content": GEMINI_SIG})
            assistant = {**result.extra, "role": "assistant", "content": "",
                         "tool_calls": result.tool_calls, "anthropic_content": [{"type": "text"}]}
            provider.chat([{"role": "user", "content": "hi"}, assistant,
                           {"role": "tool", "tool_call_id": "fc-1", "content": "a.txt"}])
        sent = payloads[1]["messages"][1]
        self.assertEqual(sent, {"role": "assistant", "content": "", "tool_calls": [call],
                                "extra_content": GEMINI_SIG})

    def test_endpoint_without_extra_fields_gets_none_back(self):
        body = {"choices": [{"message": {"role": "assistant", "content": "plain"}}]}
        with mock.patch("urllib.request.urlopen", return_value=FakeHTTPResponse(json.dumps(body).encode())):
            result = self._provider(stream=False).chat([{"role": "user", "content": "hi"}])
        self.assertIsNone(result.extra)
        lines = sse({"choices": [{"delta": {"content": "plain"}, "finish_reason": "stop"}]})
        with mock.patch("urllib.request.urlopen",
                        return_value=FakeHTTPResponse(content_type="text/event-stream", lines=lines)):
            result = self._provider().chat([{"role": "user", "content": "hi"}])
        self.assertIsNone(result.extra)
        self.assertNotIn("extra_content", result.raw["choices"][0]["message"])

    def _assert_signed_history(self, endpoint):
        later = [p for p in endpoint.payloads
                 if any(m.get("role") == "assistant" for m in p["messages"])]
        self.assertTrue(later)
        for payload in later:
            assistant = next(m for m in payload["messages"] if m.get("role") == "assistant")
            self.assertEqual(assistant["tool_calls"][0]["extra_content"], GEMINI_SIG)

    def test_tool_loop_works_on_gemini_streamed_and_not(self):
        for stream in (True, False):
            with self.subTest(stream=stream), tempfile.TemporaryDirectory() as tmp:
                endpoint = GeminiFakeEndpoint(stream=stream)
                manager = WorkflowManager(self._settings(Path(tmp), snapshots=False))
                manager.provider = AnalyzerOnGemini(stream=stream)
                with mock.patch("urllib.request.urlopen", side_effect=endpoint):
                    run = manager.create_run("Fix it", "bugfix")
                    detail = wait_for_run(manager, run["id"])
                self.assertEqual(detail["status"], "completed", detail.get("error"))
                self.assertEqual(len(endpoint.payloads), 2)
                self._assert_signed_history(endpoint)

    def test_resume_sends_the_journaled_signature_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp), snapshots=False)
            endpoint = GeminiFakeEndpoint()
            with mock.patch("urllib.request.urlopen", side_effect=endpoint):
                run_id = self._run_until_crash(settings, AnalyzerOnGemini(crash_on_call=2))
                journal = [e for e in Store(settings.database).list_journal(run_id)
                           if e["kind"] == "model_result"]
                self.assertEqual(journal[0]["data"]["tool_calls"][0]["extra_content"], GEMINI_SIG)
                provider = AnalyzerOnGemini()
                manager = self._restart(settings, provider)
                manager.resume_run(run_id)
                detail = wait_for_run(manager, run_id)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            # The first answer came from the journal; only the second was asked.
            self.assertEqual(provider.analyzer_calls, 1)
            self.assertEqual(len(endpoint.payloads), 2)
            self._assert_signed_history(endpoint)


CALCULATOR_REQUIREMENT = (
    "Tính năng calculator của app cần hỗ trợ thứ tự: trong ngoặc trước rồi mới tới nhân chia cộng trừ."
)

REQUIREMENT_REPORT = r"""## Summary

Máy tính cần tính trong ngoặc trước, rồi nhân chia, rồi cộng trừ.

## Clarifying questions

| ID | Question | Why it matters | Options | Proposed default | Affects |
| --- | --- | --- | --- | --- | --- |
| Q1 | Chỉ ngoặc tròn hay cả [ ] { }? | Đổi bộ test | ( ) / ( ) [ ] { } | ( ) | R1 |

## 5. Ca kiểm thử

ID | Use case | Requirement | Question | Type | Preconditions | Input / steps | Expected result | Priority
---|:---:|---|---|---|---|---|---|---
**TC-01** | UC-01 | R1 | - | positive | none | `2*(3+4)` | 14 | high
TC-02 | UC-01 | R2 | Q2 | boundary | none | `-3+4` | 1 | medium
TC-03 | UC-02 | R1 | - | error | none | `2 \| 3` | Báo lỗi "Biểu thức không hợp lệ"
TC-04 | UC-02 | R1 | Q1 | negative | none | `=1+1` | Báo lỗi | low

## Traceability

| R | Test cases |
| --- | --- |
| R1 | TC-01, TC-03 |
"""


class TestCaseTableTests(unittest.TestCase):
    """app/testcases.py: the test case table of a result, as CSV and JSON."""

    def test_finds_the_table_under_a_translated_numbered_heading(self):
        from app.testcases import extract_test_cases
        columns, rows = extract_test_cases(REQUIREMENT_REPORT)
        self.assertEqual(columns[0], "ID")
        self.assertEqual(columns[-1], "Priority")
        self.assertEqual([r[0] for r in rows], ["**TC-01**", "TC-02", "TC-03", "TC-04"])
        # An escaped pipe stays in its cell; a short row is padded.
        self.assertEqual(rows[2][6], "`2 | 3`")
        self.assertEqual(rows[2][8], "")
        self.assertEqual(len({len(r) for r in rows}), 1)

    def test_other_tables_and_plain_text_are_no_test_cases(self):
        from app.testcases import extract_test_cases
        self.assertIsNone(extract_test_cases(""))
        self.assertIsNone(extract_test_cases("## Test cases\n\nNone yet."))
        questions = REQUIREMENT_REPORT.split("## 5.")[0]
        self.assertIsNone(extract_test_cases(questions))
        no_ids = "| ID | Name |\n| --- | --- |\n| x | y |\n"
        self.assertIsNone(extract_test_cases(no_ids))
        # Without a heading, the first table of test ids still counts.
        anywhere = "Intro\n\n| ID | Input |\n|---|---|\n| TC-1 | `1` |\n"
        self.assertEqual(extract_test_cases(anywhere)[1], [["TC-1", "`1`"]])

    def test_csv_is_safe_for_spreadsheets(self):
        import csv as csv_module
        import io
        from app.testcases import extract_test_cases, to_csv, to_records
        text = to_csv(*extract_test_cases(REQUIREMENT_REPORT))
        self.assertTrue(text.startswith("\ufeffID,Use case,"))
        rows = list(csv_module.reader(io.StringIO(text[1:])))
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[1][6], "2*(3+4)")      # backticks dropped
        self.assertEqual(rows[1][3], "-")            # a lone dash stays
        self.assertEqual(rows[2][6], "'-3+4")        # would run as a formula
        self.assertEqual(rows[4][6], "'=1+1")
        self.assertEqual(rows[3][6], "2 | 3")
        self.assertIn('"Báo lỗi ""Biểu thức không hợp lệ"""', text)
        records = to_records(*extract_test_cases(REQUIREMENT_REPORT))
        self.assertEqual(records[1]["Input / steps"], "-3+4")
        self.assertEqual(records[0]["Expected result"], "14")


class GeminiRequirementTeam:
    """Every agent of requirement-analysis answers from a fake Gemini
    OpenAI-compatible endpoint: the Requirement Analyst first lists files
    with a signed tool call (HTTP 400 if the signature is not sent back), the
    System Test writes a test case table, the others answer in text."""

    def __init__(self):
        self.payloads = []

    def __call__(self, request, timeout):
        payload = json.loads(request.data)
        self.payloads.append(payload)
        agent = agent_of(payload["messages"])
        for message in payload["messages"]:
            for call in message.get("tool_calls") or []:
                if call.get("extra_content") != GEMINI_SIG:
                    raise http_error(400, body=b'{"error": {"message": "missing thought_signature"}}')
        has_tool = any(m.get("role") == "tool" for m in payload["messages"])
        if agent == "requirement-analyst" and not has_tool:
            delta = {"role": "assistant", "tool_calls": [{
                "extra_content": GEMINI_SIG, "id": "fc-1", "type": "function",
                "function": {"name": "list_files", "arguments": "{}"}}]}
            finish = "tool_calls"
        else:
            text = REQUIREMENT_REPORT if agent == "system-test" else f"## {agent}\n\n- R1: ngoặc trước."
            delta = {"role": "assistant", "content": text, "extra_content": GEMINI_SIG}
            finish = "stop"
        lines = sse({"choices": [{"delta": delta, "index": 0}]},
                    {"choices": [{"delta": {}, "finish_reason": finish, "index": 0}],
                     "usage": {"prompt_tokens": 100, "completion_tokens": 50}})
        return FakeHTTPResponse(content_type="text/event-stream", lines=lines)


class RequirementAnalysisTests(CrashTestCase):
    """The read-only requirement-analysis workflow and its test case export."""

    def test_workflow_shape(self):
        from app.workflows import NO_CHANGES, TEST_CASE_HEADER
        workflow = WORKFLOWS["requirement-analysis"]
        self.assertTrue(workflow.read_only)
        self.assertFalse(workflow.requires_target)
        self.assertIsNone(workflow.fix_loop)
        self.assertEqual(workflow.agent_ids,
                         ("requirement-analyst", "analyzer", "investigator", "qa", "system-test"))
        self.assertEqual(workflow.result_agent, "system-test")
        self.assertEqual(workflow.public_dict()["parallel_groups"], [["analyzer", "investigator"]])
        for index, step in enumerate(workflow.steps):
            tools = effective_tools(workflow, step, AGENT_BY_ID[step.agent_id])
            self.assertFalse(set(tools) & APPROVAL_REQUIRED, step.agent_id)
            self.assertIn("read_file", tools)
            self.assertEqual("ask_user" in tools, index == 0, step.agent_id)
            self.assertIn(NO_CHANGES, step.instructions)
            self.assertIn("language of the task", step.instructions)
        final = workflow.steps[-1].instructions
        self.assertIn(TEST_CASE_HEADER, final)
        for heading in ("Requirement statements", "Clarifying questions", "Use cases",
                        "Test cases", "Traceability", "Open items"):
            self.assertIn(heading, final)
        analyst = AGENT_BY_ID["requirement-analyst"]
        self.assertEqual(analyst.parent_id, "po")
        self.assertFalse(set(analyst.tools) & APPROVAL_REQUIRED)

    def _serve(self, manager, settings):
        server = ThreadingHTTPServer(("127.0.0.1", settings.port), make_handler(manager, settings))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path):
            conn = http.client.HTTPConnection("127.0.0.1", settings.port, timeout=10)
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{settings.port}"})
            response = conn.getresponse()
            body = response.read().decode("utf-8")
            headers = dict(response.getheaders())
            conn.close()
            return response.status, headers, body

        return get

    def _port(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def test_mock_run_exports_test_cases(self):
        from app.reports import run_report
        with tempfile.TemporaryDirectory() as tmp:
            settings = self._settings(Path(tmp), snapshots=False, port=self._port())
            manager = WorkflowManager(settings)
            get = self._serve(manager, settings)
            run = manager.create_run(CALCULATOR_REQUIREMENT, workflow="requirement-analysis")
            detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            self.assertEqual(detail["approvals"], [])
            started = [e["agent_id"] for e in detail["events"] if e["type"] == "AGENT_STARTED"]
            self.assertEqual(started[0], "requirement-analyst")
            self.assertEqual(set(started[1:3]), {"analyzer", "investigator"})
            self.assertEqual(started[3:], ["qa", "system-test"])
            self.assertEqual(detail["agent_status"]["developer"], "skipped")
            self.assertNotIn("WORKSPACE_LOCK_WAIT", [e["type"] for e in detail["events"]])
            self.assertIn("| TC-01 |", detail["result"])
            report = run_report(manager.store.get_run(run["id"]))
            self.assertTrue(report.startswith("# Requirement analysis report\n"))
            self.assertIn(f"- Test cases: 3, also as CSV at `/api/runs/{run['id']}/test-cases.csv`", report)

            status, headers, body = get(f"/api/runs/{run['id']}/test-cases.csv")
            self.assertEqual(status, 200, body)
            self.assertTrue(headers["Content-Type"].startswith("text/csv"))
            self.assertIn(f'filename="test-cases-{run["id"]}.csv"', headers["Content-Disposition"])
            self.assertTrue(body.startswith("\ufeffID,Use case,Requirement,"))
            self.assertIn("TC-02,UC-01,R1,Q1,boundary,none,'-3+4,", body)
            status, _, body = get(f"/api/runs/{run['id']}/test-cases.json")
            self.assertEqual(status, 200, body)
            data = json.loads(body)
            self.assertEqual(data["columns"][0], "ID")
            self.assertEqual([t["ID"] for t in data["test_cases"]], ["TC-01", "TC-02", "TC-03"])
            self.assertEqual(data["test_cases"][2]["Input / steps"], "2 | 3")

            other = manager.create_run("Plan a CSV export", workflow="brainstorming")
            wait_for_run(manager, other["id"], approve=False)
            status, _, body = get(f"/api/runs/{other['id']}/test-cases.csv")
            self.assertEqual(status, 404)
            self.assertIn("no test case table", body)
            self.assertEqual(get("/api/runs/nope/test-cases.json")[0], 404)
            self.assertNotIn("Test cases:", run_report(manager.store.get_run(other["id"])))

    def test_runs_on_gemini_openai_compatible_endpoint(self):
        from app.provider import OpenAICompatibleProvider
        from app.testcases import extract_test_cases
        with tempfile.TemporaryDirectory() as tmp:
            manager = WorkflowManager(self._settings(Path(tmp), snapshots=False))
            manager.provider = OpenAICompatibleProvider(Settings(
                mock=False, base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key="k", model="gemini-2.5-flash",
            ))
            endpoint = GeminiRequirementTeam()
            with mock.patch("urllib.request.urlopen", side_effect=endpoint):
                run = manager.create_run(CALCULATOR_REQUIREMENT, workflow="requirement-analysis")
                detail = wait_for_run(manager, run["id"], approve=False)
            self.assertEqual(detail["status"], "completed", detail.get("error"))
            # Six model calls: the analyst's tool round and one answer per step.
            self.assertEqual(len(endpoint.payloads), 6)
            for payload in endpoint.payloads:
                names = {t["function"]["name"] for t in payload.get("tools") or []}
                self.assertFalse(names & APPROVAL_REQUIRED)
            first = [p for p in endpoint.payloads if agent_of(p["messages"]) == "requirement-analyst"]
            self.assertIn("ask_user", {t["function"]["name"] for t in first[0]["tools"]})
            self.assertIn(CALCULATOR_REQUIREMENT, first[0]["messages"][1]["content"])
            self.assertEqual(len(extract_test_cases(detail["result"])[1]), 4)
            self.assertFalse(detail["token_usage"]["total"].get("estimated"))
