from __future__ import annotations

import hashlib
import inspect
import json
import threading
import time
from datetime import datetime, timezone
from typing import Any

from .agents import AGENT_BY_ID, agent_tree
from .config import Settings
from .provider import ChatResult, ProviderError, build_provider
from . import routing
from .retry import retry_delay
from .snapshots import SnapshotError, WorkspaceSnapshots
from .store import Store
from .sandbox import DockerSandbox, RunSandbox, database_label
from .locks import WorkspaceLock
from .mcp import McpManager, load_config as load_mcp_config
from .tools import (
    ANSWER_MAX_CHARS,
    ToolError,
    ToolExecutor,
    command_env,
    find_secret_paths,
    is_valid_git_target,
)
from . import speed as token_speed
from . import timing
from . import usage as token_usage
from .verdicts import FAIL, VERDICT_INSTRUCTION, parse_verdict
from .custom_workflows import all_workflows
from .workflows import (
    DEFAULT_WORKFLOW,
    WorkflowDefinition,
    WorkflowStep,
    effective_tools,
)


# Statuses of a run whose thread is (or was, before a restart) still working.
ACTIVE_STATUSES = frozenset({"queued", "running", "waiting_approval"})
# Statuses from which a run can be resumed from its first unfinished step.
RESUMABLE_STATUSES = frozenset({"failed", "cancelled", "interrupted"})
FINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted"})


# Tools that are not run again by themselves when a resume finds them
# approved but without a recorded result: the command may already have run
# (and had its effects) before the server stopped, so the user decides again.
REPLAY_UNSAFE_TOOLS = frozenset({"run_command"})
# Earlier analysis or planning a run starts from (create_run's prior or
# continue_from). Its claims are checked, not trusted.
PRIOR_MAX_CHARS = 50_000
PRIOR_NOTE = (
    "The user starts from this earlier work. Treat every claim in it as unverified until "
    "you have checked it against the workspace, and build on what holds."
)

RESUME_NOTE = (
    "The server stopped after this command was approved and before its result was "
    "saved, so it may already have run. Approve only if running it again is safe."
)


# Added as a user message before the last model call of a step, which gets
# no tool calls run: without it the model could ask for a tool on its last
# call and hand over a half-finished answer that never saw the result.
FINAL_TURN_NOTE = (
    "You have used all the tool rounds this stage allows ({rounds}). Do not call any more "
    "tools: tool calls in this answer will not be run. Write your final handoff now from "
    "what you already have, and say what you could not finish or check."
)
TOOL_LIMIT_NOTE = (
    "\n\n> Note: this stage reached its tool limit (AGENT_MAX_TOOL_STEPS={rounds}). The model "
    "asked for {count} more tool call(s) that were not run, so this handoff may be incomplete."
)
TOOL_LIMIT_ONLY = (
    "Stopped after reaching the maximum tool steps ({rounds}) without a final answer. The model "
    "asked for {count} more tool call(s) that were not run."
)
FIX_EVENT = "FIX_ATTEMPT_STARTED"
REPORT_CHARS = 6000


class RunNotResumable(ValueError):
    """The run cannot be resumed now (it is running, completed, or changed)."""


class RunNotDeletable(ValueError):
    """The run cannot be deleted now (it is still in progress)."""


class VerificationFailed(RuntimeError):
    """A test or QA step still reports FAIL and no fix attempts are left."""

    def __init__(self, agent_id: str, attempts: int, max_attempts: int):
        if max_attempts:
            message = (
                f"{agent_id} still reports VERDICT: FAIL after {attempts} fix "
                f"attempt{'s' if attempts != 1 else ''} (limit {max_attempts})"
            )
        else:
            message = f"{agent_id} reports VERDICT: FAIL (fix attempts are off)"
        super().__init__(message)
        self.agent_id = agent_id
        self.attempts = attempts
        self.max_attempts = max_attempts


def fix_attempts(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The run's fix attempts, oldest first, from its FIX_ATTEMPT_STARTED events."""
    return [
        {**event["data"], "created_at": event.get("created_at")}
        for event in events
        if event["type"] == FIX_EVENT
    ]


def failure_reason(events: list[dict[str, Any]]) -> str | None:
    """``data.reason`` of the run's last RUN_ERROR, unless resumed since."""
    reason = None
    for event in events:
        if event["type"] == "RUN_RESUMED":
            reason = None
        elif event["type"] == "RUN_ERROR":
            reason = (event.get("data") or {}).get("reason")
    return reason


def fix_note(attempt: dict[str, Any], agent_id: str, fixer: str) -> str:
    """Prompt section for a step that runs again during a fix attempt.

    Built only from the attempt's event data, so a resume rebuilds the same
    prompt and the step's journal still matches.
    """
    number, limit = attempt["attempt"], attempt["max_attempts"]
    failed = attempt["failed_agent"]
    if agent_id == fixer:
        return (
            f"# Fix attempt {number} of {limit}\n"
            f"{failed} reported VERDICT: FAIL for the current change. Fix the cause of the "
            "failure with the smallest change, then report the files you changed and why the "
            "check should pass now.\n\n"
            f"## Your earlier handoff\n{attempt.get('previous_output') or '(none)'}\n\n"
            f"## Failure report from {failed}\n{attempt.get('report') or '(empty)'}\n\n"
        )
    return (
        f"# Fix attempt {number} of {limit}\n"
        f"The Developer has just changed the code to fix the failure that {failed} reported. "
        "Check the current state again from the start; do not repeat an earlier result "
        "without new evidence.\n\n"
    )


def _fingerprint(messages: list[dict[str, Any]], tools: tuple[str, ...]) -> str:
    """Identifies a step's starting prompt and tools, so a journal is only
    replayed into the same conversation it was recorded from."""
    payload = json.dumps({"messages": messages, "tools": list(tools)}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class StepReplay:
    """A step's journal, read back for a resume.

    ``models`` maps each model call of the step (``turn``) to its recorded
    answer; ``calls`` maps (turn, index of the tool call) to what is known
    about that tool call: started, approval id and decision, and result.
    """

    def __init__(self, entries: list[dict[str, Any]]):
        self.models: dict[int, dict[str, Any]] = {}
        self.calls: dict[tuple[int, int], dict[str, Any]] = {}
        for entry in entries:
            data = entry["data"]
            kind = entry["kind"]
            if kind == "model_result":
                self.models[data["turn"]] = data
                continue
            if kind not in {"tool_started", "approval_requested", "approval_decided", "tool_result"}:
                continue
            record = self.calls.setdefault((data["turn"], data["index"]), {})
            if kind == "tool_started":
                record["started"] = True
            elif kind == "approval_requested":
                record["approval_id"] = data["approval_id"]
            elif kind == "approval_decided":
                record["approval_id"] = data["approval_id"]
                record["approved"] = bool(data["approved"])
            else:
                record["result"] = data

    @property
    def tool_results(self) -> int:
        return sum(1 for record in self.calls.values() if "result" in record)


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


_ACTIVITY_SUPPORT: dict[type, bool] = {}


def _ms(seconds: float) -> int:
    """A duration in whole milliseconds (never negative)."""
    return max(int(round(seconds * 1000)), 0)


def _accepts_on_activity(provider) -> bool:
    """Whether provider.chat takes on_activity; custom providers may not."""
    kind = type(provider)
    if kind not in _ACTIVITY_SUPPORT:
        try:
            parameters = inspect.signature(provider.chat).parameters
        except (TypeError, ValueError):
            parameters = {}
        _ACTIVITY_SUPPORT[kind] = "on_activity" in parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
        )
    return _ACTIVITY_SUPPORT[kind]


class TokenLimitExceeded(RuntimeError):
    """The run used AGENT_MAX_RUN_TOKENS tokens or more and was stopped."""

    def __init__(self, used: int, limit: int):
        super().__init__(f"Token limit reached: the run used {used} tokens (limit {limit})")
        self.used = used
        self.limit = limit


class WorkflowManager:
    """Runs the agile team workflow and owns approvals/cancellation.

    Each run has a background thread that walks its workflow's steps in
    order; the steps of a parallel group (WorkflowStep.group) run at the same
    time in threads of their own. A run that writes holds a lock on the
    workspace (app/locks.py), so two runs never edit the same files at once.
    """

    def __init__(self, settings: Settings, docker_runner=None):
        self.settings = settings
        # Built-in workflows, then the ones declared in AGENT_WORKFLOWS
        # (app/custom_workflows.py). A bad file stops the start here, before
        # anything else is opened (WorkflowFileError, a ValueError).
        self.workflows: dict[str, WorkflowDefinition] = all_workflows(settings.workflows_path)
        # Runs docker commands (subprocess.run when None); tests pass a fake.
        self.docker_runner = docker_runner
        self.store = Store(settings.database)
        self.provider = build_provider(settings)
        # agent_id -> (provider, ModelChoice) for agents AGENT_MODELS routes
        # away from the default provider; the rest use self.provider.
        self.role_providers = routing.build_roles(settings, AGENT_BY_ID)
        # Tools from MCP servers (AGENT_MCP_CONFIG); servers start on first use.
        self.mcp: McpManager | None = None
        if settings.mcp_config:
            self.mcp = McpManager(
                load_mcp_config(settings.mcp_config, AGENT_BY_ID), settings.workspace, command_env
            )
        self._cancel_flags: dict[str, threading.Event] = {}
        self._approval_waiters: dict[str, threading.Event] = {}
        self._approval_decisions: dict[str, bool] = {}
        self._agent_status: dict[str, dict[str, str]] = {}
        # run_id -> agent_id -> token usage, updated after every model call.
        self._agent_usage: dict[str, dict[str, dict[str, Any]]] = {}
        # run_id -> agent_id -> what the agent is doing and when the model
        # last sent data; see get_run_detail()["activity"].
        self._activity: dict[str, dict[str, dict[str, Any]]] = {}
        # Approvals asked for in the step each run is on, saved with its checkpoint.
        self._step_approvals: dict[tuple[str, int], list[str]] = {}
        # run_id -> approvals it is waiting for right now (parallel steps can
        # wait for several at once).
        self._waiting: dict[str, int] = {}
        # run_id -> the run's workspace lock, while it holds one.
        self._workspace_locks: dict[str, WorkspaceLock] = {}
        # Runs whose thread is working in this process.
        self._active: set[str] = set()
        self._lock = threading.Lock()
        # Runs this process marked interrupted when it started.
        self.interrupted_on_start: list[str] = []
        self.command_policy = settings.command_policy()
        # run_id -> where its run_command calls go (only with AGENT_SANDBOX=docker).
        self._sandboxes: dict[str, RunSandbox] = {}
        self._db_label = database_label(settings.database)
        self.leftover_sandboxes_removed = 0
        if settings.sandbox == "docker":
            # Containers of runs that a stopped server never cleaned up.
            self.leftover_sandboxes_removed = DockerSandbox.remove_leftovers(
                settings.docker_config(), self._db_label, runner=docker_runner
            )
        self._mark_interrupted_runs()

    def workflow_list(self) -> list[dict]:
        """``GET /api/workflows``: built-in workflows first, then custom ones."""
        return [workflow.public_dict() for workflow in self.workflows.values()]

    def close(self) -> None:
        """Stop MCP servers this process started."""
        if self.mcp:
            self.mcp.close()

    def _provider_for(self, agent_id: str):
        role = self.role_providers.get(agent_id)
        return role[0] if role else self.provider

    def model_label(self, agent_id: str) -> str:
        """``provider:model`` of the agent, as shown in events and the dashboard."""
        role = self.role_providers.get(agent_id)
        if role:
            return role[1].label()
        if self.settings.replay_path:
            return "replay"
        if self.settings.mock:
            return "mock"
        return routing.default_choice(self.settings).label()

    def _mark_interrupted_runs(self) -> None:
        """Runs left in progress by a previous server process cannot continue
        by themselves: mark them interrupted so they can be resumed."""
        for run in self.store.list_runs_with_status(set(ACTIVE_STATUSES)):
            self.interrupted_on_start.append(run["id"])
            expired = self.store.expire_pending_approvals(run["id"])
            message = "Server stopped while the run was in progress"
            self.store.update_run(run["id"], status="interrupted", error=message)
            self.store.add_event(
                run["id"],
                "RUN_INTERRUPTED",
                message,
                data={
                    "previous_status": run["status"],
                    "expired_approvals": expired,
                    "usage": self._run_total_usage(run["id"]),
                },
            )

    def create_run(
        self,
        task: str,
        workflow: str | None = None,
        target: str | None = None,
        prior: str | None = None,
        continue_from: str | None = None,
    ) -> dict:
        """Start a run. ``prior`` is earlier analysis or planning the user
        brings; ``continue_from`` names a finished run whose result is used
        the same way. Every agent sees it, and the analysis and brainstorming
        steps check its claims before building on them."""
        task = task.strip()
        if not task:
            raise ValueError("task must not be empty")
        definition = self.workflows.get(workflow or DEFAULT_WORKFLOW)
        if definition is None:
            raise ValueError(
                f"unknown workflow {workflow!r}; expected one of: {', '.join(self.workflows)}"
            )
        target = (target or "").strip() or None
        if definition.requires_target:
            if not target:
                raise ValueError(f"workflow {definition.id!r} requires a git target, e.g. main...dev")
            if not is_valid_git_target(target):
                raise ValueError(f"invalid git target: {target!r}")
            try:
                ToolExecutor(self.settings.workspace, lambda *_: False).require_git_root()
            except ToolError as exc:
                raise ValueError(f"workflow {definition.id!r} needs a git workspace: {exc}") from exc

        prior = (prior or "").strip() or None
        parent_id = (continue_from or "").strip() or None
        if parent_id:
            parent = self.store.get_run(parent_id)
            if parent is None:
                raise ValueError(f"run to continue not found: {parent_id!r}")
            result = (parent.get("result") or "").strip()
            if not result:
                raise ValueError(f"run {parent_id} has no result to continue from yet")
            parts = [f"## Result of run {parent_id} ({parent.get('workflow')})\n\n{result}"]
            if prior:
                parts.append(f"## From the user\n\n{prior}")
            prior = "\n\n".join(parts)
        if prior and len(prior) > PRIOR_MAX_CHARS:
            raise ValueError(
                f"prior analysis is too long ({len(prior)} characters, at most {PRIOR_MAX_CHARS})"
            )

        run = self.store.create_run(task, definition.id, target, prior=prior, parent_run_id=parent_id)
        self._start(run["id"], task, definition, target, start_index=0, context={})
        return self.get_run_detail(run["id"])  # type: ignore[return-value]

    def _start(
        self,
        run_id: str,
        task: str,
        definition: WorkflowDefinition,
        target: str | None,
        *,
        start_index: int,
        context: dict[str, str],
    ) -> None:
        with self._lock:
            self._active.add(run_id)
            self._cancel_flags[run_id] = threading.Event()
            # Agents the workflow does not use are shown as skipped.
            self._agent_status[run_id] = self._initial_statuses(definition, context)
        thread = threading.Thread(
            target=self._run_workflow,
            args=(run_id, task, definition, target, start_index, context),
            name=f"agent-run-{run_id}",
            daemon=True,
        )
        thread.start()

    @staticmethod
    def _initial_statuses(definition: WorkflowDefinition, done: dict[str, str]) -> dict[str, str]:
        return {
            agent_id: (
                "done" if agent_id in done
                else "idle" if agent_id in definition.agent_ids
                else "skipped"
            )
            for agent_id in AGENT_BY_ID
        }

    def _resume_plan(self, run: dict) -> tuple[WorkflowDefinition | None, int, dict[str, str]]:
        """Workflow, index of the first unfinished step, and outputs to reuse.

        Only an unbroken prefix of checkpoints that matches the workflow's
        steps is reused, so a changed workflow cannot mix up outputs.
        """
        definition = self.workflows.get(run.get("workflow") or DEFAULT_WORKFLOW)
        if definition is None:
            return None, 0, {}
        by_index = {cp["step_index"]: cp for cp in self.store.list_checkpoints(run["id"])}
        context: dict[str, str] = {}
        index = 0
        while index < len(definition.steps):
            # A parallel group counts as finished only when all its steps
            # are; the outputs of its finished steps are reused either way.
            end = self._unit_end(definition, index)
            finished = True
            for i in range(index, end):
                checkpoint = by_index.get(i)
                if checkpoint and checkpoint["agent_id"] == definition.steps[i].agent_id:
                    context[checkpoint["agent_id"]] = checkpoint["output"]
                else:
                    finished = False
            if not finished:
                break
            index = end
        return definition, index, context

    def _unfinished(
        self, definition: WorkflowDefinition, start_index: int, context: dict[str, str]
    ) -> list[int]:
        """Steps of the unit at ``start_index`` that a resume runs."""
        end = self._unit_end(definition, start_index)
        return [i for i in range(start_index, end) if definition.steps[i].agent_id not in context]

    def resume_run(
        self, run_id: str, restore_workspace: bool = False, *, auto: bool = False
    ) -> dict | None:
        """Continue a failed, cancelled or interrupted run from its first
        unfinished step, reusing the outputs and approvals of finished steps.

        The unfinished step continues from its journal: recorded model answers,
        tool results and approval decisions are reused, and only what was not
        recorded runs again (see ``_run_agent``).

        With ``restore_workspace`` the workspace is first put back to its git
        snapshot from the end of the last finished step (or from before the
        run, if no step finished), and the unfinished step starts over from
        its beginning, because its journal describes files that are gone.
        The workspace as it was is snapshotted first, so nothing is lost.
        """
        run = self.store.get_run(run_id)
        if not run:
            return None
        with self._lock:
            if run_id in self._active:
                raise RunNotResumable("run is still in progress")
        if run["status"] not in RESUMABLE_STATUSES:
            raise RunNotResumable(
                f"only failed, cancelled or interrupted runs can be resumed (status: {run['status']})"
            )
        events = self.store.list_events(run_id)
        if failure_reason(events) == "verification_failed":
            raise RunNotResumable(
                "the run ended because a check still failed after the fix attempts; start a new run"
            )
        definition, start_index, context = self._resume_plan(run)
        if definition is None:
            raise RunNotResumable(f"workflow {run.get('workflow')!r} no longer exists")
        if start_index >= len(definition.steps):
            raise RunNotResumable("every step already finished; nothing to resume")

        restored: dict[str, Any] | None = None
        if restore_workspace:
            restored = self._restore_workspace(run_id, start_index)
            self.store.clear_journal(run_id)
            # The workspace is back to before this unit, so a parallel
            # group's finished steps run again too.
            context = {
                s.agent_id: context[s.agent_id]
                for s in definition.steps[:start_index]
                if s.agent_id in context
            }
        unfinished = self._unfinished(definition, start_index, context)
        if not restore_workspace:
            # Only the unfinished steps' journals can be replayed.
            self.store.clear_journal(run_id, keep_steps=unfinished)
        journals = {i: self.store.journal_summary(run_id, i) for i in unfinished}
        # Agents whose journal replays model calls (their tokens are re-added).
        replaying = [
            definition.steps[i].agent_id
            for i, journal in journals.items()
            if journal
            and journal["agent_id"] == definition.steps[i].agent_id
            and journal["counts"].get("model_result")
        ]
        journal = journals.get(unfinished[0]) if unfinished else None

        with self._lock:
            # Count tokens used so far, so AGENT_MAX_RUN_TOKENS covers the
            # whole run and not only what happens after the resume.
            live = self._agent_usage.get(run_id, {})
            seeded = {
                agent_id: dict(usage)
                for agent_id, usage in token_usage.summarize(events, live)["agents"].items()
            }
            finished = token_usage.summarize(events)["agents"]
            for step_agent in replaying:
                # Replaying the journal adds that step's recorded calls again,
                # so keep only what the agent used in earlier, finished runs
                # of its step (a fix loop can run a step more than once).
                earlier = finished.get(step_agent)
                if earlier:
                    seeded[step_agent] = dict(earlier)
                else:
                    seeded.pop(step_agent, None)
            self._agent_usage[run_id] = seeded
        expired = self.store.expire_pending_approvals(run_id)
        resumes = sum(1 for event in events if event["type"] == "RUN_RESUMED")
        self.store.update_run(run_id, status="queued", clear_error=True)
        self.store.add_event(
            run_id,
            "RUN_RESUMED",
            f"Run resumed from {definition.steps[unfinished[0]].agent_id}",
            agent_id=definition.steps[unfinished[0]].agent_id,
            data={
                "previous_status": run["status"],
                "from_step": start_index,
                "reused_agents": list(context),
                "expired_approvals": expired,
                "resume_count": resumes + 1,
                "auto": auto,
                "restored_workspace": restored is not None,
                "journal": journal["counts"] if journal else {},
            },
        )
        self._start(
            run_id, run["task"], definition, run.get("target"),
            start_index=start_index, context=context,
        )
        return self.get_run_detail(run_id)

    def _restore_workspace(self, run_id: str, start_index: int) -> dict[str, Any]:
        """Put the workspace back to the snapshot taken right before step
        start_index (after the step before it, or before the run)."""
        point = next(
            (snap for snap in self.store.list_snapshots(run_id)
             if snap["step_index"] == start_index - 1),
            None,
        )
        if point is None:
            raise RunNotResumable("this run has no workspace snapshot to restore")
        snapshots = WorkspaceSnapshots(self.settings.workspace)
        reason = snapshots.unavailable_reason()
        if reason:
            raise RunNotResumable(f"cannot restore the workspace: {reason}")
        try:
            before = snapshots.snapshot(
                run_id, f"agent-team run {run_id}: workspace before restoring step {start_index}"
            )
            counts = snapshots.restore(point["commit_sha"])
        except SnapshotError as exc:
            raise RunNotResumable(f"cannot restore the workspace: {exc}") from exc
        data = {
            "commit": point["commit_sha"],
            "step_index": point["step_index"],
            "agent_id": point["agent_id"],
            "before_restore": before,
            **counts,
        }
        self.store.add_event(
            run_id,
            "WORKSPACE_RESTORED",
            f"Workspace restored to the snapshot {'before the run' if point['step_index'] < 0 else 'after ' + str(point['agent_id'])}",
            data=data,
        )
        return data

    def resume_interrupted_runs(self) -> list[str]:
        """Resume the runs this process found interrupted (AGENT_AUTO_RESUME).

        A run is not resumed automatically after AGENT_AUTO_RESUME_MAX
        automatic resumes, so a step that keeps crashing the server stops.
        The workspace is never restored automatically.
        """
        resumed: list[str] = []
        for run_id in self.interrupted_on_start:
            events = self.store.list_events(run_id)
            autos = sum(
                1 for event in events
                if event["type"] == "RUN_RESUMED" and event["data"].get("auto")
            )
            reason = None
            if autos >= self.settings.auto_resume_max:
                reason = f"already resumed automatically {autos} times"
            else:
                try:
                    self.resume_run(run_id, auto=True)
                except RunNotResumable as exc:
                    reason = str(exc)
                else:
                    resumed.append(run_id)
            if reason:
                self.store.add_event(
                    run_id, "AUTO_RESUME_SKIPPED", f"Not resumed automatically: {reason}",
                    data={"reason": reason},
                )
        return resumed

    def get_run_detail(self, run_id: str) -> dict | None:
        run = self.store.get_run(run_id)
        if not run:
            return None
        run["events"] = self.store.list_events(run_id)
        run["approvals"] = self.store.list_approvals(run_id)
        checkpoints = self.store.list_checkpoints(run_id)
        definition, resume_index, done = self._resume_plan(run)
        with self._lock:
            statuses = dict(self._agent_status.get(run_id, {}))
            active = run_id in self._active
        if not statuses and definition is not None:
            # Not run in this process (e.g. after a restart): show what the
            # checkpoints say is finished.
            statuses = self._initial_statuses(definition, done)
        run["agent_status"] = statuses
        run["models"] = self._run_models(run["events"], definition)
        run["token_usage"] = self.get_token_usage(run_id, run["events"])
        run["token_usage"]["by_model"] = token_usage.by_model(run["token_usage"], run["models"])
        run["timing"] = timing.summarize(run["events"])
        run["token_speed"] = token_speed.summarize(run["events"])
        run["checkpoints"] = [
            {"step_index": cp["step_index"], "agent_id": cp["agent_id"], "created_at": cp["created_at"]}
            for cp in checkpoints
        ]
        run["resumable"] = bool(
            not active
            and run["status"] in RESUMABLE_STATUSES
            and definition is not None
            and resume_index < len(definition.steps)
            and failure_reason(run["events"]) != "verification_failed"
        )
        run["fix_loop"] = self._fix_loop_detail(definition, run["events"])
        unfinished = (
            self._unfinished(definition, resume_index, done)
            if run["resumable"] and definition else []
        )
        run["resume_from"] = definition.steps[unfinished[0]].agent_id if unfinished else None
        snapshots = self.store.list_snapshots(run_id)
        run["snapshots"] = [
            {key: snap[key] for key in ("step_index", "agent_id", "commit_sha", "created_at")}
            for snap in snapshots
        ]
        journal = None
        restore_point = None
        if run["resumable"] and unfinished:
            journal = self.store.journal_summary(run_id, unfinished[0])
            if journal and journal["agent_id"] != run["resume_from"]:
                journal = None
            restore_point = next(
                (snap for snap in run["snapshots"] if snap["step_index"] == resume_index - 1), None
            )
        run["journal"] = journal
        run["restore_point"] = restore_point
        run["activity"] = self.get_activity(run_id)
        run["stuck_after_seconds"] = self.settings.stuck_after_seconds
        run["agents"] = agent_tree()
        return run

    def _run_models(
        self, events: list[dict[str, Any]], definition: WorkflowDefinition | None
    ) -> dict[str, str]:
        """``provider:model`` per agent of the run: what its events recorded,
        else what the settings would use now."""
        models: dict[str, str] = {}
        if definition is not None:
            models.update({a: self.model_label(a) for a in definition.agent_ids})
        for event in events:
            data = event.get("data") or {}
            if event["type"] == "RUN_STARTED" and isinstance(data.get("models"), dict):
                models.update(data["models"])
            elif event["type"] == "AGENT_STARTED" and event.get("agent_id") and data.get("model"):
                models[event["agent_id"]] = data["model"]
        return models

    def _fix_loop_detail(
        self, definition: WorkflowDefinition | None, events: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Fix attempts and each gate's latest verdict, for the dashboard."""
        if definition is None or definition.fix_loop is None:
            return None
        attempts = fix_attempts(events)
        verdicts: dict[str, dict[str, Any]] = {}
        for event in events:
            data = event.get("data") or {}
            if event["type"] == "AGENT_FINISHED" and event.get("agent_id") in definition.fix_loop.gates:
                verdicts[event["agent_id"]] = {
                    "verdict": data.get("verdict"),
                    "fix_attempt": data.get("fix_attempt", 0),
                    "at": event.get("created_at"),
                }
        return {
            "fixer": definition.fix_loop.fixer,
            "gates": list(definition.fix_loop.gates),
            "max_attempts": attempts[-1]["max_attempts"] if attempts else self.settings.max_fix_attempts,
            "attempts": [
                {
                    "attempt": item["attempt"],
                    "failed_agent": item["failed_agent"],
                    "report": item.get("report", "")[:600],
                    "started_at": item.get("created_at"),
                }
                for item in attempts
            ],
            "verdicts": verdicts,
            "failed": failure_reason(events) == "verification_failed",
        }

    def get_activity(self, run_id: str) -> dict[str, dict[str, Any]]:
        """What each working agent is doing and how long since it last got data.

        ``stuck`` is true when the agent is waiting for the model and nothing
        at all has arrived for ``stuck_after_seconds``. A streamed answer, a
        keep-alive or reasoning text all count as data, so a model that is
        thinking out loud is not stuck. Without streaming no data arrives
        until the answer is complete, so a long answer can look stuck.
        """
        now = time.time()
        with self._lock:
            records = {
                agent_id: dict(record)
                for agent_id, record in self._activity.get(run_id, {}).items()
            }
        result: dict[str, dict[str, Any]] = {}
        for agent_id, record in records.items():
            idle = max(now - record["last_activity"], 0.0)
            result[agent_id] = {
                "phase": record["phase"],
                "tool": record.get("tool"),
                "attempt": record.get("attempt", 1),
                "streaming": record.get("streaming"),
                "received_chars": record.get("received_chars", 0),
                "phase_started_at": _iso(record["phase_started"]),
                "phase_seconds": round(max(now - record["phase_started"], 0.0), 1),
                "last_activity_at": _iso(record["last_activity"]),
                "seconds_since_activity": round(idle, 1),
                "retry_at": _iso(record["retry_at"]) if record.get("retry_at") else None,
                "stuck": record["phase"] == "model" and idle >= self.settings.stuck_after_seconds,
            }
        return result

    def _set_activity(self, run_id: str, agent_id: str, phase: str, **fields: Any) -> None:
        now = time.time()
        with self._lock:
            agents = self._activity.setdefault(run_id, {})
            record = {"phase": phase, "phase_started": now, "last_activity": now}
            if phase in {"tool", "approval"} and agent_id in agents:
                record["attempt"] = agents[agent_id].get("attempt", 1)
            record.update(fields)
            agents[agent_id] = record

    def _touch_activity(self, run_id: str, agent_id: str, chars: int, streaming: bool) -> None:
        with self._lock:
            record = self._activity.get(run_id, {}).get(agent_id)
            if record is None:
                return
            record["last_activity"] = time.time()
            record["streaming"] = streaming
            record["received_chars"] = record.get("received_chars", 0) + max(int(chars), 0)

    def _clear_activity(self, run_id: str, agent_id: str | None = None) -> None:
        with self._lock:
            if agent_id is None:
                self._activity.pop(run_id, None)
            else:
                self._activity.get(run_id, {}).pop(agent_id, None)

    def get_token_usage(self, run_id: str, events: list[dict] | None = None) -> dict:
        """Token usage per agent and run total; see app/usage.py."""
        if events is None:
            events = self.store.list_events(run_id)
        with self._lock:
            live = {
                agent_id: dict(usage)
                for agent_id, usage in self._agent_usage.get(run_id, {}).items()
            }
        return token_usage.summarize(events, live)

    def _record_usage(self, run_id: str, agent_id: str, call: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            agents = self._agent_usage.setdefault(run_id, {})
            total = agents.setdefault(agent_id, token_usage.empty_usage())
            token_usage.add_call(total, call)
            return dict(total)

    def _check_token_limit(self, run_id: str, agent_id: str) -> None:
        """Stop the run once it has used the configured token limit.

        Checked after every model call, so the run can go past the limit by
        at most one call; the tool calls that call asked for are not run.
        """
        limit = self.settings.max_run_tokens
        if limit <= 0:
            return
        with self._lock:
            used = sum(
                usage["total_tokens"] for usage in self._agent_usage.get(run_id, {}).values()
            )
        if used >= limit:
            self._set_agent_status(run_id, agent_id, "stopped")
            raise TokenLimitExceeded(used, limit)

    def _run_total_usage(self, run_id: str) -> dict[str, Any]:
        return self.get_token_usage(run_id)["total"]

    def list_runs(self) -> list[dict]:
        return self.store.list_runs()

    def cancel_run(self, run_id: str) -> dict | None:
        run = self.store.get_run(run_id)
        if not run:
            return None
        with self._lock:
            flag = self._cancel_flags.get(run_id)
            if flag:
                flag.set()
        self.store.add_event(run_id, "RUN_CANCEL_REQUESTED", "Cancellation requested")
        return self.get_run_detail(run_id)

    def delete_run(self, run_id: str) -> dict | None:
        """Delete a finished run: its row, events, approvals, checkpoints,
        journal, snapshot rows and its snapshot ref in the workspace.

        A run whose thread is working in this process is refused; cancel it
        first. Returns None when there is no such run.
        """
        with self._lock:
            # Held while deleting so a resume cannot start the run meanwhile.
            if run_id in self._active:
                raise RunNotDeletable("run is still in progress; cancel it first")
            if not self.store.delete_run(run_id):
                return None
            for table in (
                self._cancel_flags, self._agent_status, self._agent_usage, self._activity,
            ):
                table.pop(run_id, None)
        snapshot_ref_deleted = False
        snapshots = WorkspaceSnapshots(self.settings.workspace)
        if snapshots.unavailable_reason() is None:
            try:
                snapshot_ref_deleted = snapshots.delete_ref(run_id)
            except SnapshotError:
                pass  # The run is gone either way; a stray ref is harmless.
        return {"id": run_id, "deleted": True, "snapshot_ref_deleted": snapshot_ref_deleted}

    def decide_approval(
        self, run_id: str, approval_id: str, decision: str, answer: str | None = None
    ) -> dict | None:
        """Approve or reject a pending action. For an ask_user question,
        ``approved`` with ``answer`` answers it and ``rejected`` skips it."""
        existing = self.store.get_approval(approval_id)
        if existing and existing["run_id"] == run_id and existing["status"] == "pending":
            if existing["action"] == "ask_user":
                if decision == "approved":
                    answer = answer.strip() if isinstance(answer, str) else ""
                    if not answer:
                        raise ValueError("answer must not be empty; reject the question to skip it")
                    if len(answer) > ANSWER_MAX_CHARS:
                        raise ValueError(f"answer is too long (at most {ANSWER_MAX_CHARS} characters)")
                else:
                    answer = None
            elif answer is not None:
                raise ValueError("answer is only for ask_user questions")
        else:
            answer = None
        approval = self.store.decide_approval(run_id, approval_id, decision, answer=answer)
        if not approval:
            return None
        with self._lock:
            self._approval_decisions[approval_id] = decision == "approved"
            waiter = self._approval_waiters.get(approval_id)
            if waiter:
                waiter.set()
        self.store.add_event(
            run_id,
            "APPROVAL_DECIDED",
            f"Approval {decision}: {approval['action']}",
            agent_id=approval["agent_id"],
            data={"approval_id": approval_id, "decision": decision,
                  **({"answer": answer} if answer is not None else {})},
        )
        return approval

    def _set_agent_status(self, run_id: str, agent_id: str, status: str) -> None:
        with self._lock:
            self._agent_status.setdefault(run_id, {})[agent_id] = status

    def _is_cancelled(self, run_id: str) -> bool:
        with self._lock:
            flag = self._cancel_flags.get(run_id)
            return bool(flag and flag.is_set())

    def _request_approval(
        self,
        run_id: str,
        agent_id: str,
        action: str,
        payload: dict[str, Any],
        journal: tuple[int, int, int] | None = None,
        created: dict[str, Any] | None = None,
    ) -> bool:
        """Ask the user and wait. ``journal`` is (step_index, turn, index) of
        the tool call, so the request and the user's decision are journaled.
        ``created`` gets the new approval's id (ask_user reads the answer)."""
        approval = self.store.create_approval(run_id, agent_id, action, payload)
        approval_id = approval["id"]
        if created is not None:
            created["approval_id"] = approval_id
        if journal:
            step_index, turn, index = journal
            self.store.append_journal(
                run_id, step_index, agent_id, "approval_requested",
                {"turn": turn, "index": index, "approval_id": approval_id},
            )
        waiter = threading.Event()
        with self._lock:
            self._approval_waiters[approval_id] = waiter
            if journal:
                self._step_approvals.setdefault((run_id, journal[0]), []).append(approval_id)
            self._waiting[run_id] = self._waiting.get(run_id, 0) + 1
        self._set_activity(run_id, agent_id, "approval", tool=action)
        self._set_agent_status(run_id, agent_id, "waiting_approval")
        self.store.update_run(run_id, status="waiting_approval")
        self.store.add_event(
            run_id,
            "APPROVAL_REQUESTED",
            (
                f"{agent_id} asks the user: {payload.get('question', '')}"
                if action == "ask_user"
                else f"{agent_id} requests approval for {action}"
            ),
            agent_id=agent_id,
            data={"approval": approval},
        )

        deadline = time.time() + self.settings.approval_timeout_seconds
        decided = False
        while time.time() < deadline:
            if waiter.wait(timeout=0.5):
                decided = True
                break
            if self._is_cancelled(run_id):
                break
        else:
            self.store.decide_approval(run_id, approval_id, "rejected")
            self.store.add_event(
                run_id,
                "APPROVAL_TIMEOUT",
                f"Approval timed out for {action}",
                agent_id=agent_id,
                data={"approval_id": approval_id},
            )

        with self._lock:
            decision = self._approval_decisions.pop(approval_id, False)
            self._approval_waiters.pop(approval_id, None)
            self._waiting[run_id] = max(self._waiting.get(run_id, 1) - 1, 0)
            still_waiting = self._waiting[run_id] > 0
        if journal and decided:
            step_index, turn, index = journal
            self.store.append_journal(
                run_id, step_index, agent_id, "approval_decided",
                {"turn": turn, "index": index, "approval_id": approval_id, "approved": decision},
            )
        self._set_agent_status(run_id, agent_id, "running")
        self._set_activity(run_id, agent_id, "tool", tool=action)
        if not self._is_cancelled(run_id) and not still_waiting:
            self.store.update_run(run_id, status="running")
        return decision

    def _run_workflow(
        self,
        run_id: str,
        task: str,
        workflow: WorkflowDefinition,
        target: str | None,
        start_index: int = 0,
        context: dict[str, str] | None = None,
    ) -> None:
        context = dict(context or {})
        try:
            self._acquire_workspace(run_id, workflow)
            self.store.update_run(run_id, status="running")
            if start_index == 0 and not context:
                self.store.add_event(
                    run_id,
                    "RUN_STARTED",
                    "Agile agent team run started",
                    data={
                        "provider_mode": self.settings.provider_mode,
                        "model": self.settings.model,
                        "models": {a: self.model_label(a) for a in workflow.agent_ids},
                        "workflow": workflow.id,
                        "target": target,
                    },
                )

            snapshots = self._snapshotter(run_id)
            if snapshots and start_index == 0 and not context:
                self._snapshot(run_id, snapshots, -1, None)

            fixer_index = workflow.fixer_index()
            # A resumed run continues the fix attempt it was in.
            attempts = fix_attempts(self.store.list_events(run_id)) if fixer_index is not None else []
            index = start_index
            while index < len(workflow.steps):
                if self._is_cancelled(run_id):
                    raise InterruptedError("Run cancelled by user")
                end = self._unit_end(workflow, index)
                members = list(range(index, end))
                # Outputs from before this unit, in step order. A resumed
                # parallel group may already have some members' outputs.
                before = {
                    s.agent_id: context[s.agent_id]
                    for s in workflow.steps[:index]
                    if s.agent_id in context
                }
                todo = [i for i in members if workflow.steps[i].agent_id not in context]
                current = attempts[-1] if attempts and index >= (fixer_index or 0) else None
                if len(members) == 1:
                    outputs = {index: self._run_step(run_id, task, before, workflow, index, target, current)}
                else:
                    outputs = self._run_group(run_id, task, before, workflow, todo, target, current)
                context = dict(before)
                for i in members:
                    agent_id = workflow.steps[i].agent_id
                    context[agent_id] = outputs[i] if i in outputs else self._done_output(run_id, i)
                if snapshots:
                    last = workflow.steps[end - 1].agent_id
                    label = None if len(members) == 1 else (
                        "after steps " + ", ".join(workflow.steps[i].agent_id for i in members)
                    )
                    self._snapshot(run_id, snapshots, end - 1, last, label=label)
                failed = next(
                    (
                        i for i in members
                        if workflow.is_gate(i)
                        and parse_verdict(context[workflow.steps[i].agent_id]) == FAIL
                    ),
                    None,
                )
                if failed is not None:
                    agent_id = workflow.steps[failed].agent_id
                    limit = attempts[-1]["max_attempts"] if attempts else self.settings.max_fix_attempts
                    if len(attempts) >= limit:
                        raise VerificationFailed(agent_id, len(attempts), limit)
                    attempt = self._start_fix_attempt(
                        run_id, workflow, failed, context[agent_id], context, len(attempts) + 1,
                        limit, snapshots,
                    )
                    attempts.append(attempt)
                    context = {
                        s.agent_id: context[s.agent_id]
                        for s in workflow.steps[:fixer_index]
                        if s.agent_id in context
                    }
                    index = fixer_index  # type: ignore[assignment]
                    continue
                index = end

            result = context.get(workflow.result_agent, "")
            self.store.update_run(run_id, status="completed", result=result)
            self.store.add_event(
                run_id,
                "RUN_FINISHED",
                "Run completed",
                data={"usage": self._run_total_usage(run_id)},
            )
        except VerificationFailed as exc:
            # The failing step finished: its report is the run's result.
            self.store.update_run(
                run_id, status="failed", error=str(exc), result=context.get(exc.agent_id, "")
            )
            self.store.add_event(
                run_id,
                "RUN_ERROR",
                str(exc),
                agent_id=exc.agent_id,
                data={
                    "usage": self._run_total_usage(run_id),
                    "reason": "verification_failed",
                    "failed_agent": exc.agent_id,
                    "fix_attempts": exc.attempts,
                    "max_fix_attempts": exc.max_attempts,
                },
            )
        except TokenLimitExceeded as exc:
            self.store.update_run(run_id, status="failed", error=str(exc))
            self.store.add_event(
                run_id,
                "RUN_ERROR",
                str(exc),
                data={
                    "usage": self._run_total_usage(run_id),
                    "reason": "token_limit",
                    "max_run_tokens": exc.limit,
                },
            )
        except InterruptedError as exc:
            self.store.update_run(run_id, status="cancelled", error=str(exc))
            self.store.add_event(
                run_id, "RUN_CANCELLED", str(exc), data={"usage": self._run_total_usage(run_id)}
            )
        except Exception as exc:
            data: dict[str, Any] = {"usage": self._run_total_usage(run_id)}
            if isinstance(exc, ProviderError):
                data["reason"] = "provider_error"
                data["retryable"] = exc.retryable
                if exc.status is not None:
                    data["status"] = exc.status
            self.store.update_run(run_id, status="failed", error=str(exc))
            self.store.add_event(run_id, "RUN_ERROR", str(exc), data=data)
        finally:
            self._close_sandbox(run_id)
            self._clear_activity(run_id)
            self._release_workspace(run_id)
            with self._lock:
                self._active.discard(run_id)
                for key in [k for k in self._step_approvals if k[0] == run_id]:
                    self._step_approvals.pop(key, None)
                self._waiting.pop(run_id, None)
                # An agent that did not finish should not stay "running".
                statuses = self._agent_status.get(run_id, {})
                for agent_id, status in statuses.items():
                    if status in {"running", "waiting_approval"}:
                        statuses[agent_id] = "stopped"

    def _unit_end(self, workflow: WorkflowDefinition, index: int) -> int:
        return workflow.unit_end(index) if self.settings.parallel_steps else index + 1

    def _done_output(self, run_id: str, index: int) -> str:
        checkpoint = next(
            (cp for cp in self.store.list_checkpoints(run_id) if cp["step_index"] == index), None
        )
        return checkpoint["output"] if checkpoint else ""

    def _run_step(
        self,
        run_id: str,
        task: str,
        context: dict[str, str],
        workflow: WorkflowDefinition,
        index: int,
        target: str | None,
        fix: dict[str, Any] | None,
    ) -> str:
        """Run one step and save its checkpoint; returns its output."""
        step = workflow.steps[index]
        with self._lock:
            self._step_approvals[(run_id, index)] = []
        output, usage = self._run_agent(
            run_id, task, context, workflow, step, target, step_index=index,
            gate=workflow.is_gate(index), fix=fix,
        )
        with self._lock:
            approvals = list(self._step_approvals.pop((run_id, index), []))
        self.store.save_checkpoint(run_id, index, step.agent_id, output, usage, approvals)
        return output

    def _run_group(
        self,
        run_id: str,
        task: str,
        context: dict[str, str],
        workflow: WorkflowDefinition,
        indexes: list[int],
        target: str | None,
        fix: dict[str, Any] | None,
    ) -> dict[int, str]:
        """Run the steps at ``indexes`` at the same time, each in its own
        thread with the same prior outputs. Waits for all of them.

        If one fails, the others are stopped (as if cancelled) and the first
        failure in step order is raised, so the run ends as that step's
        failure would end it.
        """
        outputs: dict[int, str] = {}
        errors: dict[int, BaseException] = {}

        def member(index: int) -> None:
            try:
                outputs[index] = self._run_step(
                    run_id, task, dict(context), workflow, index, target, fix
                )
            except BaseException as exc:  # handed to the run thread below
                errors[index] = exc
                if not isinstance(exc, InterruptedError):
                    self._abort(run_id)

        if not indexes:
            return outputs
        if len(indexes) == 1:
            member(indexes[0])
        else:
            self.store.add_event(
                run_id,
                "PARALLEL_STARTED",
                "Running at the same time: " + ", ".join(workflow.steps[i].agent_id for i in indexes),
                data={"steps": indexes, "agents": [workflow.steps[i].agent_id for i in indexes]},
            )
            threads = [
                threading.Thread(
                    target=member, args=(i,), name=f"agent-run-{run_id}-step-{i}", daemon=True
                )
                for i in indexes
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        if errors:
            real = [errors[i] for i in sorted(errors) if not isinstance(errors[i], InterruptedError)]
            raise real[0] if real else errors[min(errors)]
        return outputs

    def _abort(self, run_id: str) -> None:
        """Stop the other steps of a parallel group after one failed."""
        with self._lock:
            flag = self._cancel_flags.get(run_id)
        if flag is not None and not flag.is_set():
            flag.set()
            self.store.expire_pending_approvals(run_id)

    def _acquire_workspace(self, run_id: str, workflow: WorkflowDefinition) -> None:
        """Wait until no other run writes this workspace (read-only runs do
        not wait). The run stays queued meanwhile and can be cancelled."""
        if not self.settings.workspace_lock or workflow.read_only:
            return
        lock = WorkspaceLock(self.settings.workspace)
        reported = False
        while not lock.acquire({"run_id": run_id}):
            if not reported:
                holder = lock.holder() or {}
                self.store.update_run(run_id, status="queued")
                self.store.add_event(
                    run_id,
                    "WORKSPACE_LOCK_WAIT",
                    "Waiting for another run to finish with this workspace"
                    + (f" (run {holder['run_id']})" if holder.get("run_id") else ""),
                    data={"holder": {k: holder.get(k) for k in ("run_id", "pid", "host")}},
                )
                reported = True
            with self._lock:
                flag = self._cancel_flags.get(run_id)
            if flag is not None and flag.wait(0.5):
                raise InterruptedError("Run cancelled by user")
            if flag is None:
                time.sleep(0.5)
        with self._lock:
            self._workspace_locks[run_id] = lock
        if reported:
            self.store.add_event(run_id, "WORKSPACE_LOCK_ACQUIRED", "Workspace is free; starting")

    def _release_workspace(self, run_id: str) -> None:
        with self._lock:
            lock = self._workspace_locks.pop(run_id, None)
        if lock is not None:
            lock.release()

    def _start_fix_attempt(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
        gate_index: int,
        report: str,
        context: dict[str, str],
        number: int,
        limit: int,
        snapshots: WorkspaceSnapshots | None,
    ) -> dict[str, Any]:
        """Record fix attempt ``number`` and send the run back to the fixer.

        The fixer's step and every later one run again, so their checkpoints
        and journals are deleted in the same transaction as the event that
        records the attempt (``Store.rewind_for_fix``).
        """
        fixer_index = workflow.fixer_index()
        assert fixer_index is not None
        fixer = workflow.steps[fixer_index].agent_id
        failed = workflow.steps[gate_index].agent_id
        data = {
            "attempt": number,
            "max_attempts": limit,
            "failed_agent": failed,
            "failed_step": gate_index,
            "from_step": fixer_index,
            "report": report[:REPORT_CHARS],
            "previous_output": context.get(fixer, "")[:REPORT_CHARS],
        }
        event = self.store.rewind_for_fix(
            run_id,
            fixer_index,
            FIX_EVENT,
            f"{failed} reports VERDICT: FAIL; {fixer} fix attempt {number} of {limit}",
            agent_id=fixer,
            data=data,
        )
        with self._lock:
            statuses = self._agent_status.get(run_id, {})
            for later in workflow.steps[fixer_index:]:
                statuses[later.agent_id] = "idle"
        if snapshots:
            # The restore point for the fixer's step is now the workspace as
            # the failing check left it, not as it was before the first fix.
            self._snapshot(
                run_id, snapshots, fixer_index - 1, failed,
                label=f"before fix attempt {number} (after {failed} failed)",
            )
        return {**data, "created_at": event["created_at"]}

    def _run_sandbox(self, run_id: str) -> RunSandbox | None:
        """This run's sandbox (created once, started on its first command)."""
        if self.settings.sandbox != "docker":
            return None
        with self._lock:
            sandbox = self._sandboxes.get(run_id)
            if sandbox is None:
                sandbox = RunSandbox(
                    "docker",
                    self.settings.workspace,
                    run_id,
                    config=self.settings.docker_config(),
                    require=self.settings.sandbox_require,
                    db_label=self._db_label,
                    on_event=lambda kind, message, data: self.store.add_event(
                        run_id, kind, message, data=data
                    ),
                    runner=self.docker_runner,
                    hidden_paths=lambda: find_secret_paths(self.settings.workspace),
                )
                self._sandboxes[run_id] = sandbox
            return sandbox

    def _close_sandbox(self, run_id: str) -> None:
        with self._lock:
            sandbox = self._sandboxes.pop(run_id, None)
        if sandbox is not None:
            try:
                sandbox.close()
            except Exception:  # cleanup must never change how the run ended
                pass

    def _snapshotter(self, run_id: str) -> WorkspaceSnapshots | None:
        """Snapshots for this run, or None (with an event saying why)."""
        if not self.settings.snapshots:
            return None
        snapshots = WorkspaceSnapshots(self.settings.workspace)
        reason = snapshots.unavailable_reason()
        if reason:
            self.store.add_event(
                run_id, "WORKSPACE_SNAPSHOT_SKIPPED", f"No workspace snapshots: {reason}",
                data={"reason": reason},
            )
            return None
        return snapshots

    def _snapshot(
        self,
        run_id: str,
        snapshots: WorkspaceSnapshots,
        step_index: int,
        agent_id: str | None,
        label: str | None = None,
    ) -> None:
        """Snapshot the workspace; a failure is reported, never fatal."""
        label = label or (
            "before the run" if step_index < 0 else f"after step {step_index} ({agent_id})"
        )
        try:
            commit = snapshots.snapshot(run_id, f"agent-team run {run_id}: {label}")
        except (SnapshotError, OSError) as exc:
            self.store.add_event(
                run_id, "WORKSPACE_SNAPSHOT_FAILED", f"Workspace snapshot {label} failed: {exc}",
                agent_id=agent_id, data={"step_index": step_index, "error": str(exc)[:1000]},
            )
            return
        self.store.save_snapshot(run_id, step_index, agent_id, commit)

    def _chat(
        self,
        run_id: str,
        agent_id: str,
        messages: list[dict[str, Any]],
        tool_schemas: list[dict] | None,
        stats: dict[str, Any] | None = None,
    ):
        """One model call, retried with backoff when the error is temporary.

        Each retry is recorded as a MODEL_CALL_RETRY event. Cancelling the
        run during the wait stops it at once. ``stats``, if given, gets
        ``attempts``, ``retry_wait_ms``, ``attempt_ms`` (how long the attempt
        that answered took) and, when the provider reports data as it
        arrives, ``first_data_ms`` (from the start of the last attempt to its
        first data) and ``streaming``.
        """
        stats = stats if stats is not None else {}
        stats.update(attempts=0, retry_wait_ms=0)
        attempts = self.settings.max_retries + 1
        for attempt in range(1, attempts + 1):
            if self._is_cancelled(run_id):
                raise InterruptedError("Run cancelled by user")
            self._set_activity(run_id, agent_id, "model", attempt=attempt, received_chars=0)
            stats["attempts"] = attempt
            stats.pop("first_data_ms", None)
            attempt_started = time.monotonic()

            def on_activity(chars: int, streaming: bool) -> None:
                if chars > 0 and "first_data_ms" not in stats:
                    stats["first_data_ms"] = _ms(time.monotonic() - attempt_started)
                stats["streaming"] = streaming
                self._touch_activity(run_id, agent_id, chars, streaming)

            provider = self._provider_for(agent_id)
            try:
                if _accepts_on_activity(provider):
                    result = provider.chat(messages, tools=tool_schemas, on_activity=on_activity)
                else:
                    result = provider.chat(messages, tools=tool_schemas)
                stats["attempt_ms"] = _ms(time.monotonic() - attempt_started)
                return result
            except ProviderError as exc:
                if not exc.retryable or attempt >= attempts:
                    if exc.retryable and attempts > 1:
                        raise ProviderError(
                            f"{exc} (gave up after {attempts} attempts)",
                            retryable=True,
                            status=exc.status,
                        ) from exc
                    raise
                delay = retry_delay(
                    attempt,
                    self.settings.retry_base_delay_seconds,
                    self.settings.retry_max_delay_seconds,
                    exc.retry_after,
                )
                if delay is None:
                    raise ProviderError(
                        f"{exc} (server asked to wait {exc.retry_after:.0f} seconds; not retrying)",
                        retryable=True,
                        status=exc.status,
                    ) from exc
                self.store.add_event(
                    run_id,
                    "MODEL_CALL_RETRY",
                    f"{agent_id}: model call failed, retry {attempt} of {attempts - 1} "
                    f"in {delay:.1f}s",
                    agent_id=agent_id,
                    data={
                        "attempt": attempt,
                        "max_attempts": attempts,
                        "delay_seconds": round(delay, 3),
                        "error": str(exc)[:1000],
                        "status": exc.status,
                        "retry_after": exc.retry_after,
                    },
                )
                self._set_activity(
                    run_id, agent_id, "retry_wait", attempt=attempt, retry_at=time.time() + delay
                )
                with self._lock:
                    flag = self._cancel_flags.get(run_id)
                wait_started = time.monotonic()
                if flag is not None and flag.wait(delay):
                    raise InterruptedError("Run cancelled by user") from exc
                if flag is None:
                    time.sleep(delay)
                stats["retry_wait_ms"] += _ms(time.monotonic() - wait_started)
        raise AssertionError("unreachable")

    def _open_journal(
        self, run_id: str, step_index: int, agent_id: str, fingerprint: str
    ) -> StepReplay | None:
        """The step's journal to replay, or None for a fresh start.

        A journal from another agent or from a different starting prompt
        (the workflow or prompts changed) is discarded, not replayed.
        """
        entries = self.store.list_journal(run_id, step_index)
        started = next((e for e in entries if e["kind"] == "step_started"), None)
        if entries and (
            started is None
            or started["agent_id"] != agent_id
            or started["data"].get("fingerprint") != fingerprint
        ):
            self.store.clear_journal(run_id, step_index=step_index)
            self.store.add_event(
                run_id,
                "STEP_JOURNAL_DISCARDED",
                f"{agent_id}: saved progress of this step no longer matches; starting it over",
                agent_id=agent_id,
                data={"step_index": step_index, "entries": len(entries)},
            )
            entries = []
        if not entries:
            self.store.append_journal(
                run_id, step_index, agent_id, "step_started", {"fingerprint": fingerprint}
            )
            return None
        replay = StepReplay(entries)
        self.store.add_event(
            run_id,
            "STEP_REPLAY",
            f"{agent_id} continues from saved progress: {len(replay.models)} model calls, "
            f"{replay.tool_results} tool results",
            agent_id=agent_id,
            data={
                "step_index": step_index,
                "model_calls": len(replay.models),
                "tool_results": replay.tool_results,
            },
        )
        return replay

    def _run_agent(
        self,
        run_id: str,
        task: str,
        context: dict[str, str],
        workflow: WorkflowDefinition,
        step: WorkflowStep,
        target: str | None,
        step_index: int = 0,
        gate: bool = False,
        fix: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Run one step: call the model and the tools it asks for.

        The step gets at most ``max_tool_steps`` rounds of tool calls. The
        model call after the last round is told that no more tools will run,
        and any tool calls it still asks for are not run, so the step's
        output never stops at a tool call whose result the model did not see.

        ``gate`` asks the step for a final VERDICT line (fix loop); ``fix`` is
        the fix attempt the step runs in, if any, which adds the failure
        report (for the fixer) or a note (for the steps after it).

        Every model answer, tool call, approval decision and tool result is
        journaled as it happens (see Store.append_journal). If the step's
        journal already has entries, the step continues from them: recorded
        answers and tool results are reused instead of calling the model or
        running the tool again, and recorded decisions are reused instead of
        asking the user again. A tool call that started but has no recorded
        result runs again, except run_command (REPLAY_UNSAFE_TOOLS), whose
        approval is asked again because the command may already have run.
        """
        agent_id = step.agent_id
        stage_title = step.title
        agent = AGENT_BY_ID[agent_id]
        self._set_agent_status(run_id, agent_id, "running")
        fix_number = fix["attempt"] if fix else 0
        self.store.add_event(
            run_id,
            "AGENT_STARTED",
            stage_title + (f" (fix attempt {fix_number})" if fix_number else ""),
            agent_id=agent_id,
            data={
                "parent_id": agent.parent_id,
                "kind": agent.kind,
                "fix_attempt": fix_number,
                "model": self.model_label(agent_id),
            },
        )

        prior = "\n\n".join(
            f"## Output from {previous_id}\n{output[:6000]}"
            for previous_id, output in context.items()
        )
        prior_work = (self.store.get_run(run_id) or {}).get("prior")
        stage = stage_title + (f"\n\n{step.instructions}" if step.instructions else "")
        if prior_work and step.prior_instructions:
            stage += f"\n\n{step.prior_instructions}"
        user_prompt = (
            f"# User task\n{task}\n\n"
            f"# Workflow\n{workflow.name}: {workflow.description}\n\n"
            + (f"# Review target\n{target}\n\n" if target else "")
            + (f"# Prior analysis or plan\n{PRIOR_NOTE}\n\n{prior_work}\n\n" if prior_work else "")
            + f"# Your stage\n{stage}\n\n"
            + (fix_note(fix, agent_id, workflow.fix_loop.fixer) if fix and workflow.fix_loop else "")
            + f"# Prior team outputs\n{prior or '(none yet)'}\n\n"
            + (f"# Verdict\n{VERDICT_INSTRUCTION}\n\n" if gate else "")
            + "Produce your handoff for the next stage."
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": agent.system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        # How the current tool call's approval is handled: asked normally,
        # answered from the journal (preset), or asked again with a note.
        approval_plan: dict[str, Any] = {}

        def approve(aid: str, action: str, payload: dict[str, Any]) -> bool:
            preset = approval_plan.get("preset")
            if preset is not None:
                approval_id = approval_plan.get("approval_id")
                if approval_id:
                    with self._lock:
                        self._step_approvals.setdefault((run_id, step_index), []).append(approval_id)
                self.store.add_event(
                    run_id,
                    "APPROVAL_REUSED",
                    f"{aid} reuses the earlier {'approval' if preset else 'rejection'} of {action}",
                    agent_id=aid,
                    data={"approval_id": approval_id, "approved": preset, "action": action},
                )
                return preset
            if approval_plan.get("note"):
                payload = {**payload, "resume_note": approval_plan["note"]}
            asked = time.monotonic()
            try:
                decision = self._request_approval(
                    run_id, aid, action, payload, journal=approval_plan.get("journal"),
                    created=approval_plan,
                )
            finally:
                # Time spent waiting for the user is not the tool's time.
                approval_plan["wait_seconds"] = (
                    approval_plan.get("wait_seconds", 0.0) + time.monotonic() - asked
                )
            if not decision and self._is_cancelled(run_id):
                # Not the user's answer: leave the call unrecorded so a resume asks again.
                raise InterruptedError("Run cancelled by user")
            return decision

        def ask(aid: str, payload: dict[str, Any]) -> str | None:
            """ask_user: wait for the user's answer like an approval, so the
            question survives a restart and a resume reuses the answer."""
            if approval_plan.get("preset") is None:
                asked = sum(
                    1 for a in self.store.list_approvals(run_id) if a["action"] == "ask_user"
                )
                if asked >= self.settings.max_questions:
                    raise ToolError(
                        f"No more questions in this run (AGENT_MAX_QUESTIONS="
                        f"{self.settings.max_questions}). State an assumption and continue."
                    )
            if not approve(aid, "ask_user", payload):
                return None
            stored = self.store.get_approval(approval_plan.get("approval_id") or "")
            return ((stored or {}).get("answer") or "").strip() or None

        tools = effective_tools(workflow, step, agent)
        mcp_tools = (
            self.mcp.tools_for(
                agent_id,
                read_only=workflow.read_only,
                on_event=lambda kind, message, data: self.store.add_event(
                    run_id, kind, message, agent_id=agent_id, data=data
                ),
            )
            if self.mcp
            else []
        )
        tools = tools + tuple(t.name for t in mcp_tools if t.name not in tools)
        executor = ToolExecutor(
            self.settings.workspace,
            approval_callback=approve,
            policy=self.command_policy,
            sandbox=self._run_sandbox(run_id),
            command_timeout_seconds=self.settings.command_timeout_seconds,
            mcp=self.mcp,
            mcp_tools={t.name: t for t in mcp_tools},
            sandbox_require=self.settings.sandbox == "docker" and self.settings.sandbox_require,
            read_only=workflow.read_only,
            question_callback=ask,
        )
        tool_schemas = executor.schemas_for(tools) if tools else None
        replay = self._open_journal(run_id, step_index, agent_id, _fingerprint(messages, tools))

        def journal(kind: str, data: dict[str, Any]) -> None:
            self.store.append_journal(run_id, step_index, agent_id, kind, data)

        final_content = ""
        agent_usage = token_usage.empty_usage()
        step_started = time.monotonic()
        step_timing = timing.empty_timing()
        last_turn = self.settings.max_tool_steps
        skipped_calls = 0
        for turn in range(last_turn + 1):
            if self._is_cancelled(run_id):
                raise InterruptedError("Run cancelled by user")
            if turn == last_turn and tool_schemas:
                # Tools stay in the request: some endpoints refuse earlier
                # tool calls in the history without them.
                messages.append(
                    {"role": "user", "content": FINAL_TURN_NOTE.format(rounds=last_turn)}
                )
            recorded = replay.models.get(turn) if replay else None
            if recorded is not None:
                result = ChatResult(
                    content=recorded.get("content") or "",
                    tool_calls=recorded.get("tool_calls"),
                    extra=recorded.get("extra"),
                )
                call_usage = recorded.get("usage") or token_usage.empty_usage()
                step_timing["replayed_model_calls"] += 1
            else:
                stats: dict[str, Any] = {}
                call_started = time.monotonic()
                result = self._chat(run_id, agent_id, messages, tool_schemas, stats=stats)
                duration_ms = _ms(time.monotonic() - call_started)
                call_usage = getattr(result, "usage", None) or token_usage.estimate_call_usage(
                    messages, tool_schemas, result.content, result.tool_calls
                )
                journal(
                    "model_result",
                    {
                        "turn": turn,
                        "content": result.content or "",
                        "tool_calls": result.tool_calls,
                        "usage": call_usage,
                        "duration_ms": duration_ms,
                        "extra": getattr(result, "extra", None),
                    },
                )
                call_timing = {
                    "turn": turn,
                    "duration_ms": duration_ms,
                    "attempts": stats.get("attempts", 1),
                    "retry_wait_ms": stats.get("retry_wait_ms", 0),
                    "attempt_ms": stats.get("attempt_ms", duration_ms),
                    "first_data_ms": stats.get("first_data_ms"),
                    "streaming": stats.get("streaming"),
                    "tool_calls": len(result.tool_calls or []),
                }
                timing.add_model_call(step_timing, call_timing)
                call_data = {**call_timing, "usage": call_usage, "model": self.model_label(agent_id)}
                call_data["speed"] = token_speed.call_speed(call_data)
                self.store.add_event(
                    run_id,
                    "MODEL_CALL_FINISHED",
                    f"{agent_id}: model call {turn + 1} took {duration_ms / 1000:.1f}s",
                    agent_id=agent_id,
                    data=call_data,
                )
            agent_usage = self._record_usage(run_id, agent_id, call_usage)
            self._check_token_limit(run_id, agent_id)
            if result.content:
                final_content = result.content
            if not result.tool_calls:
                break
            if turn == last_turn:
                # Its results could never reach the model, so nothing runs.
                skipped_calls = len(result.tool_calls)
                names = [c.get("function", {}).get("name", "") for c in result.tool_calls]
                self.store.add_event(
                    run_id,
                    "TOOL_CALLS_SKIPPED",
                    f"{agent_id} reached the tool limit ({last_turn} rounds); "
                    f"{skipped_calls} tool call(s) not run: {', '.join(names)}",
                    agent_id=agent_id,
                    data={"tools": names, "max_tool_steps": last_turn, "turn": turn},
                )
                if result.content:
                    final_content = result.content.rstrip() + TOOL_LIMIT_NOTE.format(
                        rounds=last_turn, count=skipped_calls
                    )
                elif final_content:
                    final_content = final_content.rstrip() + TOOL_LIMIT_NOTE.format(
                        rounds=last_turn, count=skipped_calls
                    )
                else:
                    final_content = TOOL_LIMIT_ONLY.format(rounds=last_turn, count=skipped_calls)
                break

            messages.append(
                {
                    # Provider fields first, so they never replace the standard ones.
                    **(getattr(result, "extra", None) or {}),
                    "role": "assistant",
                    "content": result.content or "",
                    "tool_calls": result.tool_calls,
                }
            )
            for index, call in enumerate(result.tool_calls):
                function = call.get("function", {})
                tool_name = function.get("name", "")
                raw_args = function.get("arguments") or "{}"
                try:
                    arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    arguments = {}
                known = dict(replay.calls.get((turn, index), {})) if replay else {}

                if "result" in known:
                    # Finished before the stop: the model already built on
                    # this result, so reuse it exactly.
                    tool_output = known["result"]["output"]
                    if known.get("approval_id"):
                        with self._lock:
                            self._step_approvals.setdefault((run_id, step_index), []).append(
                                known["approval_id"]
                            )
                    step_timing["replayed_tool_calls"] += 1
                    self.store.add_event(
                        run_id,
                        "TOOL_CALL_REPLAYED",
                        f"{tool_name} result reused",
                        agent_id=agent_id,
                        data={"tool": tool_name, "arguments": arguments, "output": tool_output[:4000]},
                    )
                    messages.append(
                        {"role": "tool", "tool_call_id": call.get("id", tool_name), "content": tool_output}
                    )
                    continue

                approval_plan.clear()
                approval_plan["journal"] = (step_index, turn, index)
                if known.get("approval_id") and "approved" not in known:
                    # The decision may have been saved just before the stop
                    # without its journal entry. A rejection is not trusted
                    # here: pending approvals are rejected on restart.
                    stored = self.store.get_approval(known["approval_id"])
                    if stored and stored["status"] == "approved":
                        known["approved"] = True
                if known.get("approved") is False:
                    approval_plan.update(preset=False, approval_id=known["approval_id"])
                elif known.get("approved") is True:
                    # An MCP tool with side effects may have run already, too.
                    if tool_name in REPLAY_UNSAFE_TOOLS or (
                        tool_name in executor.mcp_tools and executor.needs_approval(tool_name)
                    ):
                        approval_plan["note"] = RESUME_NOTE
                    else:
                        approval_plan.update(preset=True, approval_id=known["approval_id"])
                if not known.get("started"):
                    journal("tool_started", {"turn": turn, "index": index, "tool": tool_name, "arguments": arguments})

                self.store.add_event(
                    run_id,
                    "TOOL_CALL_STARTED",
                    f"{agent_id} calls {tool_name}",
                    agent_id=agent_id,
                    data={"tool": tool_name, "arguments": arguments},
                )
                self._set_activity(run_id, agent_id, "tool", tool=tool_name)
                tool_started = time.monotonic()
                try:
                    # Only tools granted to this step may run, whatever the
                    # model asks for; read-only workflows depend on this.
                    if tool_name not in tools:
                        raise ToolError(f"Tool not available in this stage: {tool_name}")
                    tool_output = executor.execute(agent_id, tool_name, arguments)
                    event_type = "TOOL_CALL_FINISHED"
                except InterruptedError:
                    raise
                except Exception as exc:
                    tool_output = f"Tool error: {exc}"
                    event_type = "TOOL_CALL_ERROR"
                waited = approval_plan.get("wait_seconds")
                tool_timing = {
                    "duration_ms": _ms(time.monotonic() - tool_started - (waited or 0.0)),
                    "approval_wait_ms": _ms(waited) if waited is not None else None,
                }
                timing.add_tool_call(step_timing, tool_timing)
                journal(
                    "tool_result",
                    {"turn": turn, "index": index, "tool": tool_name, "output": tool_output,
                     "event_type": event_type, **tool_timing},
                )
                self.store.add_event(
                    run_id,
                    event_type,
                    f"{tool_name} finished in {tool_timing['duration_ms'] / 1000:.1f}s",
                    agent_id=agent_id,
                    data={"tool": tool_name, "turn": turn, "output": tool_output[:4000], **tool_timing},
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id", tool_name),
                        "content": tool_output,
                    }
                )

        verdict = parse_verdict(final_content) if gate else None
        self._set_agent_status(run_id, agent_id, "done")
        self._clear_activity(run_id, agent_id)
        self.store.add_event(
            run_id,
            "AGENT_FINISHED",
            f"{agent.name} finished",
            agent_id=agent_id,
            data={
                "output": final_content,
                "usage": agent_usage,
                "timing": {**step_timing, "wall_ms": _ms(time.monotonic() - step_started)},
                "fix_attempt": fix_number,
                "gate": gate,
                "verdict": verdict,
                "tool_calls_skipped": skipped_calls,
            },
        )
        return final_content, agent_usage
