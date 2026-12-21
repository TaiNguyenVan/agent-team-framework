import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.agents import AGENT_BY_ID, agent_tree
from app.config import Settings
from app.store import Store
from app.tools import ToolError, ToolExecutor
from app.workflow import WorkflowManager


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


class StoreTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
