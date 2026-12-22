from __future__ import annotations

import json
import threading
import time
from typing import Any

from .agents import AGENT_BY_ID, agent_tree
from .config import Settings
from .provider import build_provider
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
        self._lock = threading.Lock()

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
        run_id = run["id"]
        with self._lock:
            self._cancel_flags[run_id] = threading.Event()
            # Agents the workflow does not use are shown as skipped.
            self._agent_status[run_id] = {
                agent_id: "idle" if agent_id in definition.agent_ids else "skipped"
                for agent_id in AGENT_BY_ID
            }
        thread = threading.Thread(
            target=self._run_workflow,
            args=(run_id, task, definition, target),
            name=f"agent-run-{run_id}",
            daemon=True,
        )
        thread.start()
        return self.get_run_detail(run_id)  # type: ignore[return-value]

    def get_run_detail(self, run_id: str) -> dict | None:
        run = self.store.get_run(run_id)
        if not run:
            return None
        run["events"] = self.store.list_events(run_id)
        run["approvals"] = self.store.list_approvals(run_id)
        with self._lock:
            statuses = dict(self._agent_status.get(run_id, {}))
        run["agent_status"] = statuses
        run["token_usage"] = self.get_token_usage(run_id, run["events"])
        run["agents"] = agent_tree()
        return run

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
        if not self._is_cancelled(run_id):
            self.store.update_run(run_id, status="running")
        return decision

    def _run_workflow(
        self, run_id: str, task: str, workflow: WorkflowDefinition, target: str | None
    ) -> None:
        context: dict[str, str] = {}
        try:
            self.store.update_run(run_id, status="running")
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

            for step in workflow.steps:
                if self._is_cancelled(run_id):
                    raise InterruptedError("Run cancelled by user")
                output = self._run_agent(run_id, task, context, workflow, step, target)
                context[step.agent_id] = output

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
            self.store.update_run(run_id, status="failed", error=str(exc))
            self.store.add_event(
                run_id, "RUN_ERROR", str(exc), data={"usage": self._run_total_usage(run_id)}
            )

    def _run_agent(
        self,
        run_id: str,
        task: str,
        context: dict[str, str],
        workflow: WorkflowDefinition,
        step: WorkflowStep,
        target: str | None,
    ) -> str:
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
            result = self.provider.chat(messages, tools=tool_schemas)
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
        self.store.add_event(
            run_id,
            "AGENT_FINISHED",
            f"{agent.name} finished",
            agent_id=agent_id,
            data={"output": final_content, "usage": agent_usage},
        )
        return final_content
