import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.agents import AGENT_BY_ID, agent_tree
from app.config import Settings
from app.store import Store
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
                store.decide_approval(approval["id"], "approved")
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


if __name__ == "__main__":
    unittest.main()
