from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    """Small SQLite store for runs, events, approvals, checkpoints and journals.

    The database runs in WAL mode with ``synchronous=FULL``: every committed
    write is on disk before the call returns, so a crash or power cut right
    after a journal entry or checkpoint does not lose it.
    """

    def __init__(self, database: Path):
        self.database = database
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Open a connection, commit or roll back, then always close it.

        sqlite3.Connection's own context manager only ends the transaction;
        it does not close the connection, which keeps the database file
        locked on Windows.
        """
        with self._lock:
            conn = sqlite3.connect(self.database, check_same_thread=False, timeout=30)
            conn.row_factory = sqlite3.Row
            # Durable commits: in WAL mode, NORMAL can lose the last
            # transactions on power loss, FULL cannot.
            conn.execute("PRAGMA synchronous=FULL")
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    def _init_db(self) -> None:
        with self._connection() as conn:
            # WAL is a property of the database file and stays on once set.
            # Some file systems (network drives) cannot use it; SQLite then
            # keeps its default journal, which is still crash-safe.
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    task TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result TEXT,
                    error TEXT,
                    workflow TEXT NOT NULL DEFAULT 'feature',
                    target TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    type TEXT NOT NULL,
                    agent_id TEXT,
                    message TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    decided_at TEXT
                );

                -- One row per finished workflow step: what a resumed run
                -- reuses instead of running the step again.
                CREATE TABLE IF NOT EXISTS checkpoints (
                    run_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    agent_id TEXT NOT NULL,
                    output TEXT NOT NULL,
                    usage_json TEXT NOT NULL,
                    approvals_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, step_index)
                );

                -- Write-ahead journal of the step a run is on: model answers,
                -- tool calls, approvals and tool results, appended as they
                -- happen and deleted with the step's checkpoint. A resumed
                -- run replays it instead of redoing the step from its start.
                CREATE TABLE IF NOT EXISTS step_journal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    agent_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS step_journal_run
                    ON step_journal(run_id, step_index, id);

                -- Git snapshots of the workspace: step_index -1 is the state
                -- before the run started, n the state after step n finished.
                CREATE TABLE IF NOT EXISTS snapshots (
                    run_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    agent_id TEXT,
                    commit_sha TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, step_index)
                );
                """
            )
            # Databases created before workflows existed lack these columns.
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
            if "workflow" not in columns:
                conn.execute(
                    "ALTER TABLE runs ADD COLUMN workflow TEXT NOT NULL DEFAULT 'feature'"
                )
            if "target" not in columns:
                conn.execute("ALTER TABLE runs ADD COLUMN target TEXT")
            # A prior analysis or plan the run starts from, and the run it
            # continues (its result is copied into prior).
            if "prior" not in columns:
                conn.execute("ALTER TABLE runs ADD COLUMN prior TEXT")
            if "parent_run_id" not in columns:
                conn.execute("ALTER TABLE runs ADD COLUMN parent_run_id TEXT")
            # The user's answer to an ask_user question (an approval row).
            approval_columns = {row["name"] for row in conn.execute("PRAGMA table_info(approvals)")}
            if "answer" not in approval_columns:
                conn.execute("ALTER TABLE approvals ADD COLUMN answer TEXT")

    def create_run(
        self,
        task: str,
        workflow: str = "feature",
        target: str | None = None,
        prior: str | None = None,
        parent_run_id: str | None = None,
    ) -> dict:
        run_id = uuid.uuid4().hex[:12]
        now = utc_now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO runs(id, task, status, workflow, target, prior, parent_run_id,
                                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, task, "queued", workflow, target, prior, parent_run_id, now, now),
            )
        return self.get_run(run_id)  # type: ignore[return-value]

    def update_run(
        self,
        run_id: str,
        *,
        status: str | None = None,
        result: str | None = None,
        error: str | None = None,
        clear_error: bool = False,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if result is not None:
            fields.append("result = ?")
            values.append(result)
        if error is not None:
            fields.append("error = ?")
            values.append(error)
        elif clear_error:
            fields.append("error = NULL")
        fields.append("updated_at = ?")
        values.append(utc_now())
        values.append(run_id)
        with self._connection() as conn:
            conn.execute(f"UPDATE runs SET {', '.join(fields)} WHERE id = ?", values)

    def get_run(self, run_id: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def delete_run(self, run_id: str) -> bool:
        """Delete a run and everything stored for it, in one transaction.

        Returns False when there is no such run. Runs that continued from it
        keep their copy of its result (``prior``) and their ``parent_run_id``.
        """
        with self._connection() as conn:
            deleted = conn.execute("DELETE FROM runs WHERE id = ?", (run_id,)).rowcount
            if not deleted:
                return False
            for table in ("events", "approvals", "checkpoints", "step_journal", "snapshots"):
                conn.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,))
        return True

    def list_runs(self, limit: int = 50) -> list[dict]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def add_event(
        self,
        run_id: str,
        event_type: str,
        message: str,
        *,
        agent_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict:
        now = utc_now()
        payload = data or {}
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO events(run_id, type, agent_id, message, data_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, event_type, agent_id, message, json.dumps(payload), now),
            )
            event_id = cursor.lastrowid
        return {
            "id": event_id,
            "run_id": run_id,
            "type": event_type,
            "agent_id": agent_id,
            "message": message,
            "data": payload,
            "created_at": now,
        }

    def list_events(self, run_id: str, after_id: int = 0) -> list[dict]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM events
                WHERE run_id = ? AND id > ?
                ORDER BY id ASC
                """,
                (run_id, after_id),
            ).fetchall()
        events: list[dict] = []
        for row in rows:
            item = dict(row)
            item["data"] = json.loads(item.pop("data_json") or "{}")
            events.append(item)
        return events

    def create_approval(
        self, run_id: str, agent_id: str, action: str, payload: dict[str, Any]
    ) -> dict:
        approval_id = uuid.uuid4().hex[:12]
        now = utc_now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO approvals(id, run_id, agent_id, action, payload_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (approval_id, run_id, agent_id, action, json.dumps(payload), "pending", now),
            )
        return {
            "id": approval_id,
            "run_id": run_id,
            "agent_id": agent_id,
            "action": action,
            "payload": payload,
            "status": "pending",
            "created_at": now,
            "decided_at": None,
            "answer": None,
        }

    def decide_approval(
        self, run_id: str, approval_id: str, decision: str, answer: str | None = None
    ) -> dict | None:
        """Decide a pending approval of this run; ``answer`` is the user's
        reply to an ask_user question.

        Returns None, and changes nothing, if no pending approval with this
        id belongs to the run.
        """
        if decision not in {"approved", "rejected"}:
            raise ValueError("decision must be approved or rejected")
        now = utc_now()
        with self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE approvals SET status = ?, decided_at = ?, answer = ?
                WHERE id = ? AND run_id = ? AND status = 'pending'
                """,
                (decision, now, answer, approval_id, run_id),
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json") or "{}")
        return item

    def list_approvals(self, run_id: str) -> list[dict]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM approvals WHERE run_id = ? ORDER BY created_at ASC",
                (run_id,),
            ).fetchall()
        approvals: list[dict] = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
            approvals.append(item)
        return approvals

    def expire_pending_approvals(self, run_id: str) -> list[str]:
        """Reject this run's pending approvals; nobody is waiting for them any more."""
        now = utc_now()
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT id FROM approvals WHERE run_id = ? AND status = 'pending'", (run_id,)
            ).fetchall()
            conn.execute(
                """
                UPDATE approvals SET status = 'rejected', decided_at = ?
                WHERE run_id = ? AND status = 'pending'
                """,
                (now, run_id),
            )
        return [row["id"] for row in rows]

    def save_checkpoint(
        self,
        run_id: str,
        step_index: int,
        agent_id: str,
        output: str,
        usage: dict[str, Any],
        approvals: list[str],
    ) -> None:
        """Save a finished step and delete its journal in one transaction,
        so a crash leaves either the journal or the checkpoint, never neither."""
        with self._connection() as conn:
            conn.execute(
                "DELETE FROM step_journal WHERE run_id = ? AND step_index = ?",
                (run_id, step_index),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO checkpoints(
                    run_id, step_index, agent_id, output, usage_json, approvals_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    step_index,
                    agent_id,
                    output,
                    json.dumps(usage),
                    json.dumps(approvals),
                    utc_now(),
                ),
            )

    def rewind_for_fix(
        self,
        run_id: str,
        from_step: int,
        event_type: str,
        message: str,
        *,
        agent_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict:
        """Go back to ``from_step`` for a fix attempt, in one transaction:
        delete the checkpoints, journals and snapshot records of that step and
        every later one, and add the event that records the attempt. A crash
        therefore leaves either the old checkpoints or the attempt, never a
        mix, and a resume continues the attempt."""
        now = utc_now()
        payload = data or {}
        with self._connection() as conn:
            for table in ("checkpoints", "step_journal", "snapshots"):
                conn.execute(
                    f"DELETE FROM {table} WHERE run_id = ? AND step_index >= ?",
                    (run_id, from_step),
                )
            cursor = conn.execute(
                """
                INSERT INTO events(run_id, type, agent_id, message, data_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, event_type, agent_id, message, json.dumps(payload), now),
            )
            event_id = cursor.lastrowid
        return {
            "id": event_id,
            "run_id": run_id,
            "type": event_type,
            "agent_id": agent_id,
            "message": message,
            "data": payload,
            "created_at": now,
        }

    def list_checkpoints(self, run_id: str) -> list[dict]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM checkpoints WHERE run_id = ? ORDER BY step_index ASC", (run_id,)
            ).fetchall()
        checkpoints: list[dict] = []
        for row in rows:
            item = dict(row)
            item["usage"] = json.loads(item.pop("usage_json") or "{}")
            item["approvals"] = json.loads(item.pop("approvals_json") or "[]")
            checkpoints.append(item)
        return checkpoints

    def list_runs_with_status(self, statuses: set[str]) -> list[dict]:
        marks = ", ".join("?" for _ in statuses)
        with self._connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM runs WHERE status IN ({marks})", tuple(sorted(statuses))
            ).fetchall()
        return [dict(row) for row in rows]

    # --- Step journal --------------------------------------------------------

    def append_journal(
        self, run_id: str, step_index: int, agent_id: str, kind: str, data: dict[str, Any]
    ) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO step_journal(run_id, step_index, agent_id, kind, data_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, step_index, agent_id, kind, json.dumps(data), utc_now()),
            )

    def list_journal(self, run_id: str, step_index: int | None = None) -> list[dict]:
        query = "SELECT * FROM step_journal WHERE run_id = ?"
        values: list[Any] = [run_id]
        if step_index is not None:
            query += " AND step_index = ?"
            values.append(step_index)
        with self._connection() as conn:
            rows = conn.execute(query + " ORDER BY id ASC", values).fetchall()
        entries: list[dict] = []
        for row in rows:
            item = dict(row)
            item["data"] = json.loads(item.pop("data_json") or "{}")
            entries.append(item)
        return entries

    def clear_journal(
        self,
        run_id: str,
        *,
        step_index: int | None = None,
        keep_step: int | None = None,
        keep_steps: tuple[int, ...] | list[int] | None = None,
    ) -> int:
        """Delete the run's journal: only step_index's entries if given, else
        all of them except keep_step's (or keep_steps')."""
        query = "DELETE FROM step_journal WHERE run_id = ?"
        values: list[Any] = [run_id]
        keep = list(keep_steps or []) + ([keep_step] if keep_step is not None else [])
        if step_index is not None:
            query += " AND step_index = ?"
            values.append(step_index)
        elif keep:
            query += f" AND step_index NOT IN ({', '.join('?' for _ in keep)})"
            values.extend(keep)
        with self._connection() as conn:
            return conn.execute(query, values).rowcount

    def journal_summary(self, run_id: str, step_index: int) -> dict[str, Any] | None:
        """Counts of a step's journal entries by kind, without their contents."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT agent_id, kind, COUNT(*) AS n FROM step_journal
                WHERE run_id = ? AND step_index = ? GROUP BY agent_id, kind
                """,
                (run_id, step_index),
            ).fetchall()
        if not rows:
            return None
        counts = {row["kind"]: row["n"] for row in rows}
        return {"step_index": step_index, "agent_id": rows[0]["agent_id"], "counts": counts}

    def get_approval(self, approval_id: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json") or "{}")
        return item

    # --- Workspace snapshots -------------------------------------------------

    def save_snapshot(
        self, run_id: str, step_index: int, agent_id: str | None, commit_sha: str
    ) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO snapshots(run_id, step_index, agent_id, commit_sha, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, step_index, agent_id, commit_sha, utc_now()),
            )

    def list_snapshots(self, run_id: str) -> list[dict]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM snapshots WHERE run_id = ? ORDER BY step_index ASC", (run_id,)
            ).fetchall()
        return [dict(row) for row in rows]
