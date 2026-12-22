from __future__ import annotations

import inspect
import json
import threading
import time
from datetime import datetime, timezone
from typing import Any

from .agents import AGENT_BY_ID, agent_tree
from .config import Settings
from .provider import ProviderError, build_provider
from .retry import retry_delay
from .store import Store
from .tools import ToolError, ToolExecutor, is_valid_git_target
from . import usage as token_usage
from .workflows import (
    DEFAULT_WORKFLOW,
    WORKFLOWS,
    WorkflowDefinition,
    WorkflowStep,
    effective_tools,
)


# Statuses of a run whose thread is (or was, before a restart) still working.
ACTIVE_STATUSES = frozenset({"queued", "running", "waiting_approval"})
# Statuses from which a run can be resumed from its first unfinished step.
RESUMABLE_STATUSES = frozenset({"failed", "cancelled", "interrupted"})
FINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted"})


class RunNotResumable(ValueError):
    """The run cannot be resumed now (it is running, completed, or changed)."""


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


_ACTIVITY_SUPPORT: dict[type, bool] = {}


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

    Version 0.1 runs stages sequentially in a background thread. That is a
    deliberate skeleton choice: it is predictable against one company AI
    endpoint and easy to debug. Independent stages can be parallelized later.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = Store(settings.database)
        self.provider = build_provider(settings)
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
        self._step_approvals: dict[str, list[str]] = {}
        # Runs whose thread is working in this process.
        self._active: set[str] = set()
        self._lock = threading.Lock()
        self._mark_interrupted_runs()

    def _mark_interrupted_runs(self) -> None:
        """Runs left in progress by a previous server process cannot continue
        by themselves: mark them interrupted so they can be resumed."""
        for run in self.store.list_runs_with_status(set(ACTIVE_STATUSES)):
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
        self, task: str, workflow: str | None = None, target: str | None = None
    ) -> dict:
        task = task.strip()
        if not task:
            raise ValueError("task must not be empty")
        definition = WORKFLOWS.get(workflow or DEFAULT_WORKFLOW)
        if definition is None:
            raise ValueError(
                f"unknown workflow {workflow!r}; expected one of: {', '.join(WORKFLOWS)}"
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

        run = self.store.create_run(task, definition.id, target)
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
        definition = WORKFLOWS.get(run.get("workflow") or DEFAULT_WORKFLOW)
        if definition is None:
            return None, 0, {}
        by_index = {cp["step_index"]: cp for cp in self.store.list_checkpoints(run["id"])}
        context: dict[str, str] = {}
        index = 0
        while index < len(definition.steps):
            checkpoint = by_index.get(index)
            if not checkpoint or checkpoint["agent_id"] != definition.steps[index].agent_id:
                break
            context[checkpoint["agent_id"]] = checkpoint["output"]
            index += 1
        return definition, index, context

    def resume_run(self, run_id: str) -> dict | None:
        """Continue a failed, cancelled or interrupted run from its first
        unfinished step, reusing the outputs and approvals of finished steps.

        The unfinished step starts over from its beginning: its earlier model
        calls and tool calls are not replayed, so approvals it asked for are
        asked again.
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
        definition, start_index, context = self._resume_plan(run)
        if definition is None:
            raise RunNotResumable(f"workflow {run.get('workflow')!r} no longer exists")
        if start_index >= len(definition.steps):
            raise RunNotResumable("every step already finished; nothing to resume")

        events = self.store.list_events(run_id)
        with self._lock:
            # Count tokens used so far, so AGENT_MAX_RUN_TOKENS covers the
            # whole run and not only what happens after the resume.
            live = self._agent_usage.get(run_id, {})
            self._agent_usage[run_id] = {
                agent_id: dict(usage)
                for agent_id, usage in token_usage.summarize(events, live)["agents"].items()
            }
        expired = self.store.expire_pending_approvals(run_id)
        resumes = sum(1 for event in events if event["type"] == "RUN_RESUMED")
        self.store.update_run(run_id, status="queued", clear_error=True)
        self.store.add_event(
            run_id,
            "RUN_RESUMED",
            f"Run resumed from {definition.steps[start_index].agent_id}",
            agent_id=definition.steps[start_index].agent_id,
            data={
                "previous_status": run["status"],
                "from_step": start_index,
                "reused_agents": list(context),
                "expired_approvals": expired,
                "resume_count": resumes + 1,
            },
        )
        self._start(
            run_id, run["task"], definition, run.get("target"),
            start_index=start_index, context=context,
        )
        return self.get_run_detail(run_id)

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
        run["token_usage"] = self.get_token_usage(run_id, run["events"])
        run["checkpoints"] = [
            {"step_index": cp["step_index"], "agent_id": cp["agent_id"], "created_at": cp["created_at"]}
            for cp in checkpoints
        ]
        run["resumable"] = bool(
            not active
            and run["status"] in RESUMABLE_STATUSES
            and definition is not None
            and resume_index < len(definition.steps)
        )
        run["resume_from"] = (
            definition.steps[resume_index].agent_id if run["resumable"] and definition else None
        )
        run["activity"] = self.get_activity(run_id)
        run["stuck_after_seconds"] = self.settings.stuck_after_seconds
        run["agents"] = agent_tree()
        return run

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

    def decide_approval(self, run_id: str, approval_id: str, decision: str) -> dict | None:
        approval = self.store.decide_approval(run_id, approval_id, decision)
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
            data={"approval_id": approval_id, "decision": decision},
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
        self, run_id: str, agent_id: str, action: str, payload: dict[str, Any]
    ) -> bool:
        approval = self.store.create_approval(run_id, agent_id, action, payload)
        approval_id = approval["id"]
        waiter = threading.Event()
        with self._lock:
            self._approval_waiters[approval_id] = waiter
            self._step_approvals.setdefault(run_id, []).append(approval_id)
        self._set_activity(run_id, agent_id, "approval", tool=action)
        self._set_agent_status(run_id, agent_id, "waiting_approval")
        self.store.update_run(run_id, status="waiting_approval")
        self.store.add_event(
            run_id,
            "APPROVAL_REQUESTED",
            f"{agent_id} requests approval for {action}",
            agent_id=agent_id,
            data={"approval": approval},
        )

        deadline = time.time() + self.settings.approval_timeout_seconds
        while time.time() < deadline:
            if waiter.wait(timeout=0.5):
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
        self._set_agent_status(run_id, agent_id, "running")
        self._set_activity(run_id, agent_id, "tool", tool=action)
        if not self._is_cancelled(run_id):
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
            self.store.update_run(run_id, status="running")
            if start_index == 0 and not context:
                self.store.add_event(
                    run_id,
                    "RUN_STARTED",
                    "Agile agent team run started",
                    data={
                        "provider_mode": self.settings.provider_mode,
                        "model": self.settings.model,
                        "workflow": workflow.id,
                        "target": target,
                    },
                )

            for index, step in enumerate(workflow.steps):
                if index < start_index:
                    continue
                if self._is_cancelled(run_id):
                    raise InterruptedError("Run cancelled by user")
                with self._lock:
                    self._step_approvals[run_id] = []
                output, usage = self._run_agent(run_id, task, context, workflow, step, target)
                context[step.agent_id] = output
                with self._lock:
                    approvals = list(self._step_approvals.get(run_id, []))
                self.store.save_checkpoint(run_id, index, step.agent_id, output, usage, approvals)

            result = context.get(workflow.result_agent, "")
            self.store.update_run(run_id, status="completed", result=result)
            self.store.add_event(
                run_id,
                "RUN_FINISHED",
                "Run completed",
                data={"usage": self._run_total_usage(run_id)},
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
            self._clear_activity(run_id)
            with self._lock:
                self._active.discard(run_id)
                self._step_approvals.pop(run_id, None)
                # An agent that did not finish should not stay "running".
                statuses = self._agent_status.get(run_id, {})
                for agent_id, status in statuses.items():
                    if status in {"running", "waiting_approval"}:
                        statuses[agent_id] = "stopped"

    def _chat(
        self,
        run_id: str,
        agent_id: str,
        messages: list[dict[str, Any]],
        tool_schemas: list[dict] | None,
    ):
        """One model call, retried with backoff when the error is temporary.

        Each retry is recorded as a MODEL_CALL_RETRY event. Cancelling the
        run during the wait stops it at once.
        """
        attempts = self.settings.max_retries + 1
        for attempt in range(1, attempts + 1):
            if self._is_cancelled(run_id):
                raise InterruptedError("Run cancelled by user")
            self._set_activity(run_id, agent_id, "model", attempt=attempt, received_chars=0)
            try:
                if _accepts_on_activity(self.provider):
                    return self.provider.chat(
                        messages,
                        tools=tool_schemas,
                        on_activity=lambda chars, streaming: self._touch_activity(
                            run_id, agent_id, chars, streaming
                        ),
                    )
                return self.provider.chat(messages, tools=tool_schemas)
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
                if flag is not None and flag.wait(delay):
                    raise InterruptedError("Run cancelled by user") from exc
                if flag is None:
                    time.sleep(delay)
        raise AssertionError("unreachable")

    def _run_agent(
        self,
        run_id: str,
        task: str,
        context: dict[str, str],
        workflow: WorkflowDefinition,
        step: WorkflowStep,
        target: str | None,
    ) -> tuple[str, dict[str, Any]]:
        agent_id = step.agent_id
        stage_title = step.title
        agent = AGENT_BY_ID[agent_id]
        self._set_agent_status(run_id, agent_id, "running")
        self.store.add_event(
            run_id,
            "AGENT_STARTED",
            stage_title,
            agent_id=agent_id,
            data={"parent_id": agent.parent_id, "kind": agent.kind},
        )

        prior = "\n\n".join(
            f"## Output from {previous_id}\n{output[:6000]}"
            for previous_id, output in context.items()
        )
        stage = stage_title + (f"\n\n{step.instructions}" if step.instructions else "")
        user_prompt = (
            f"# User task\n{task}\n\n"
            f"# Workflow\n{workflow.name}: {workflow.description}\n\n"
            + (f"# Review target\n{target}\n\n" if target else "")
            + f"# Your stage\n{stage}\n\n"
            f"# Prior team outputs\n{prior or '(none yet)'}\n\n"
            "Produce your handoff for the next stage."
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": agent.system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        executor = ToolExecutor(
            self.settings.workspace,
            approval_callback=lambda aid, action, payload: self._request_approval(
                run_id, aid, action, payload
            ),
        )
        tools = effective_tools(workflow, step, agent)
        tool_schemas = executor.schemas_for(tools) if tools else None

        final_content = ""
        agent_usage = token_usage.empty_usage()
        for _step in range(self.settings.max_tool_steps + 1):
            if self._is_cancelled(run_id):
                raise InterruptedError("Run cancelled by user")
            result = self._chat(run_id, agent_id, messages, tool_schemas)
            call_usage = getattr(result, "usage", None) or token_usage.estimate_call_usage(
                messages, tool_schemas, result.content, result.tool_calls
            )
            agent_usage = self._record_usage(run_id, agent_id, call_usage)
            self._check_token_limit(run_id, agent_id)
            if result.content:
                final_content = result.content
            if not result.tool_calls:
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": result.content or "",
                    "tool_calls": result.tool_calls,
                }
            )
            for call in result.tool_calls:
                function = call.get("function", {})
                tool_name = function.get("name", "")
                raw_args = function.get("arguments") or "{}"
                try:
                    arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    arguments = {}
                self.store.add_event(
                    run_id,
                    "TOOL_CALL_STARTED",
                    f"{agent_id} calls {tool_name}",
                    agent_id=agent_id,
                    data={"tool": tool_name, "arguments": arguments},
                )
                self._set_activity(run_id, agent_id, "tool", tool=tool_name)
                try:
                    # Only tools granted to this step may run, whatever the
                    # model asks for; read-only workflows depend on this.
                    if tool_name not in tools:
                        raise ToolError(f"Tool not available in this stage: {tool_name}")
                    tool_output = executor.execute(agent_id, tool_name, arguments)
                    event_type = "TOOL_CALL_FINISHED"
                except Exception as exc:
                    tool_output = f"Tool error: {exc}"
                    event_type = "TOOL_CALL_ERROR"
                self.store.add_event(
                    run_id,
                    event_type,
                    f"{tool_name} finished",
                    agent_id=agent_id,
                    data={"tool": tool_name, "output": tool_output[:4000]},
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id", tool_name),
                        "content": tool_output,
                    }
                )
        else:
            final_content = final_content or "Stopped after reaching the maximum tool steps."

        self._set_agent_status(run_id, agent_id, "done")
        self._clear_activity(run_id, agent_id)
        self.store.add_event(
            run_id,
            "AGENT_FINISHED",
            f"{agent.name} finished",
            agent_id=agent_id,
            data={"output": final_content, "usage": agent_usage},
        )
        return final_content, agent_usage
