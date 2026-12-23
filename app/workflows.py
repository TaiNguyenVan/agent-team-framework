from __future__ import annotations

from dataclasses import dataclass

from .agents import AgentDefinition
from .tools import APPROVAL_REQUIRED

READ_TOOLS: tuple[str, ...] = ("list_files", "read_file", "search_text")
GIT_TOOLS: tuple[str, ...] = ("git_diff", "git_log", "git_show")
REVIEW_TOOLS: tuple[str, ...] = READ_TOOLS + GIT_TOOLS


@dataclass(frozen=True)
class WorkflowStep:
    agent_id: str
    title: str
    # Step-specific focus, added to the agent's user prompt. The agent's
    # system prompt (its role) stays the same in every workflow.
    instructions: str = ""
    # None means the agent's own tools from agents.py.
    tools: tuple[str, ...] | None = None
    # Consecutive steps with the same group run at the same time
    # (AGENT_PARALLEL). Each sees the outputs from before the group, not
    # each other's.
    group: str | None = None


@dataclass(frozen=True)
class FixLoop:
    """Send the work back to ``fixer`` when a ``gates`` step reports a failure.

    Each gate step is asked to end with ``VERDICT: PASS`` or ``VERDICT: FAIL``
    (see app/verdicts.py). On FAIL the run goes back to the fixer's step with
    the failure report, and every step after the fixer runs again, up to
    ``AGENT_MAX_FIX_ATTEMPTS`` times per run.
    """

    fixer: str
    gates: tuple[str, ...]


@dataclass(frozen=True)
class WorkflowDefinition:
    id: str
    name: str
    description: str
    steps: tuple[WorkflowStep, ...]
    # Whose final output becomes the run's result.
    result_agent: str
    # Strip every tool in APPROVAL_REQUIRED from every step.
    read_only: bool = False
    # Needs a git target such as "main...dev" and a workspace that is the
    # root of a git repository.
    requires_target: bool = False
    # None: a failed test or QA step does not send the work back.
    fix_loop: FixLoop | None = None

    @property
    def agent_ids(self) -> tuple[str, ...]:
        return tuple(step.agent_id for step in self.steps)

    def unit_end(self, index: int) -> int:
        """End (exclusive) of the unit that starts at ``index``: the steps of
        its parallel group, or just that step."""
        group = self.steps[index].group
        end = index + 1
        if group is None:
            return end
        while end < len(self.steps) and self.steps[end].group == group:
            end += 1
        return end

    def unit_start(self, index: int) -> int:
        """First step of the unit that holds ``index``."""
        group = self.steps[index].group
        start = index
        if group is None:
            return start
        while start > 0 and self.steps[start - 1].group == group:
            start -= 1
        return start

    def public_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "agents": list(self.agent_ids),
            "result_agent": self.result_agent,
            "read_only": self.read_only,
            "requires_target": self.requires_target,
            "parallel_groups": [
                [s.agent_id for s in self.steps if s.group == g]
                for g in dict.fromkeys(s.group for s in self.steps if s.group)
            ],
            "fix_loop": (
                {"fixer": self.fix_loop.fixer, "gates": list(self.fix_loop.gates)}
                if self.fix_loop else None
            ),
        }

    def fixer_index(self) -> int | None:
        if not self.fix_loop:
            return None
        return next(
            (i for i, step in enumerate(self.steps) if step.agent_id == self.fix_loop.fixer), None
        )

    def is_gate(self, index: int) -> bool:
        """Whether the step at ``index`` is a gate that can send work back:
        a gate step that comes after the fixer's step."""
        fixer = self.fixer_index()
        return (
            fixer is not None
            and index > fixer
            and self.steps[index].agent_id in self.fix_loop.gates  # type: ignore[union-attr]
        )


def effective_tools(
    workflow: WorkflowDefinition, step: WorkflowStep, agent: AgentDefinition
) -> tuple[str, ...]:
    tools = step.tools if step.tools is not None else agent.tools
    if workflow.read_only:
        tools = tuple(name for name in tools if name not in APPROVAL_REQUIRED)
    return tools


# The full team, in the same order as v0.1. Use it for new features where
# product, design, implementation and testing all matter.
FEATURE = WorkflowDefinition(
    id="feature",
    name="Feature",
    description="Full team: product, architecture, implementation, testing and QA.",
    result_agent="qa",
    fix_loop=FixLoop(
        fixer="developer",
        gates=("unit-test", "integration-test", "system-test", "tester", "qa"),
    ),
    steps=(
        WorkflowStep("po", "Define product outcome and acceptance criteria"),
        WorkflowStep("scrum-master", "Create sprint plan and definition of done"),
        WorkflowStep("architect", "Design the solution architecture"),
        WorkflowStep("tech-lead", "Create the implementation plan"),
        # Three independent looks at the problem, at the same time.
        WorkflowStep("researcher", "Research facts and constraints", group="discovery"),
        WorkflowStep("analyzer", "Analyze existing code and impact", group="discovery"),
        WorkflowStep("investigator", "Investigate risks and uncertain behavior", group="discovery"),
        WorkflowStep("developer", "Implement the smallest correct increment"),
        # Three test levels of the same change, at the same time.
        WorkflowStep("unit-test", "Design/run unit tests", group="tests"),
        WorkflowStep("integration-test", "Design/run integration tests", group="tests"),
        WorkflowStep("system-test", "Design/run system tests", group="tests"),
        WorkflowStep("tester", "Summarize test strategy and evidence"),
        WorkflowStep("qa", "Final QA review and go/no-go"),
    ),
)

BUGFIX = WorkflowDefinition(
    id="bugfix",
    name="Bug fix",
    description="Find the root cause, fix it, and add a regression test.",
    result_agent="qa",
    fix_loop=FixLoop(fixer="developer", gates=("unit-test", "qa")),
    steps=(
        WorkflowStep(
            "investigator",
            "Reproduce the bug and find the root cause",
            "Describe how to reproduce the bug, the expected and actual behavior, and the most "
            "likely root cause with the evidence for it. Point to the exact files and lines.",
        ),
        WorkflowStep(
            "analyzer",
            "Analyze the impact of the fix",
            "List the code that depends on the faulty behavior and what else a fix could break.",
        ),
        WorkflowStep(
            "developer",
            "Fix the root cause",
            "Fix the root cause, not the symptom, with the smallest change. Report files changed.",
        ),
        WorkflowStep(
            "unit-test",
            "Add a regression test",
            "Add or describe a test that fails before the fix and passes after it.",
        ),
        WorkflowStep(
            "qa",
            "Confirm the fix and go/no-go",
            "Check that the root cause is fixed, a regression test exists, and nothing else broke. "
            "Finish with GO, GO WITH RISKS, or NO-GO.",
        ),
    ),
)

# A review looks at the change, then outwards at the system around it, then
# judges it at both levels. Nobody edits files or runs commands.
CODE_REVIEW = WorkflowDefinition(
    id="code-review",
    name="Code review",
    description=(
        "Read-only review of a git change (e.g. main...dev) against the code around it: "
        "callers, related features, tests and architecture."
    ),
    result_agent="qa",
    read_only=True,
    requires_target=True,
    steps=(
        WorkflowStep(
            "analyzer",
            "Scope the change",
            "Read the diff of the review target with git_diff. List every changed file, function, "
            "class, API, schema or config, and describe how behavior changes. Do not judge yet.",
            REVIEW_TOOLS,
        ),
        WorkflowStep(
            "researcher",
            "Map the surrounding system",
            "Starting from the changed code, find what the diff does not show: callers and "
            "consumers of the changed code, related features that share data or behavior, the "
            "tests that cover it, the docs that describe it, and recent history of the touched "
            "files (git_log). Cite files and lines.",
            REVIEW_TOOLS,
        ),
        WorkflowStep(
            "architect",
            "System-level review",
            "Judge whether the change fits the system: boundaries and responsibilities, data flow, "
            "contracts with the related features found earlier, security, and operational impact. "
            "Name each related feature the change could break and why.",
            REVIEW_TOOLS,
        ),
        WorkflowStep(
            "tech-lead",
            "Code-level review",
            "Review the changed code itself: correctness, edge cases, error handling, concurrency, "
            "naming, and missing or weak tests. Give file:line for every finding.",
            REVIEW_TOOLS,
        ),
        WorkflowStep(
            "qa",
            "Review verdict",
            "Merge the earlier findings, drop duplicates and anything without evidence, and rank "
            "them by severity (blocker, major, minor, nit) with file:line. Finish with APPROVE, "
            "REQUEST CHANGES, or COMMENT.",
            REVIEW_TOOLS,
        ),
    ),
)

WORKFLOWS: dict[str, WorkflowDefinition] = {
    workflow.id: workflow for workflow in (FEATURE, BUGFIX, CODE_REVIEW)
}
DEFAULT_WORKFLOW = FEATURE.id


def workflow_list() -> list[dict]:
    return [workflow.public_dict() for workflow in WORKFLOWS.values()]
