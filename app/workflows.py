from __future__ import annotations

from dataclasses import dataclass

from .agents import AgentDefinition
from .tools import APPROVAL_REQUIRED

READ_TOOLS: tuple[str, ...] = ("list_files", "read_file", "search_text")
GIT_TOOLS: tuple[str, ...] = ("git_diff", "git_log", "git_show")
REVIEW_TOOLS: tuple[str, ...] = READ_TOOLS + GIT_TOOLS
# History helps a plan; git_diff needs a target, which brainstorming has none of.
BRAINSTORM_TOOLS: tuple[str, ...] = READ_TOOLS + ("git_log", "git_show")
# The steps that explore may ask the user; the report steps only write.
ANALYSIS_ASK_TOOLS: tuple[str, ...] = REVIEW_TOOLS + ("ask_user",)
BRAINSTORM_ASK_TOOLS: tuple[str, ...] = BRAINSTORM_TOOLS + ("ask_user",)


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
    # Added to the instructions when the run starts from a prior analysis or
    # plan (create_run's prior or continue_from).
    prior_instructions: str = ""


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
    # File name of a custom workflow (AGENT_WORKFLOWS, app/custom_workflows.py);
    # None for the built-in ones below.
    source: str | None = None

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
            "custom": self.source is not None,
            "source": self.source,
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

# Both workflows below only look and think: read_only strips every tool with
# side effects from every step, and ToolExecutor(read_only=True) refuses them
# again, so nothing in the workspace can change whatever the model asks for.
NO_CHANGES = (
    "This workflow is read-only: you cannot and must not change files or run commands. "
    "Describe changes in words or short sketches; never claim anything was changed or tested."
)
ASK_WHEN_UNCLEAR = (
    "If something unclear would change your result and neither the task, the prior work nor "
    "the workspace settles it, call ask_user with one short question (offer options when they "
    "help); otherwise state your assumption. Ask at most once in this step."
)
CHECK_CLAIMS = (
    "Mark each claim CONFIRMED, REFUTED or UNVERIFIED, with file:line evidence for each."
)

# Read the code around a problem, collect evidence, then explain it. The
# report gives root-cause hypotheses and fix ideas; nobody applies a fix.
ANALYSIS = WorkflowDefinition(
    id="analysis",
    name="Analysis",
    description=(
        "Read-only analysis of a bug, failure or behavior: evidence, ranked root-cause "
        "hypotheses and fix ideas. Nothing is fixed or changed."
    ),
    result_agent="tech-lead",
    read_only=True,
    steps=(
        WorkflowStep(
            "analyzer",
            "Scope the problem",
            "Restate the reported symptom and what the expected behavior is. Find the code, config, "
            "tests and docs involved: entry points, data flow and the functions on the failing path. "
            "Cite files and lines. Do not guess causes yet. " + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            ANALYSIS_ASK_TOOLS,
            prior_instructions=(
                "The run starts from a prior analysis. First list each of its claims about the "
                "symptom, the code and the cause, and check it against the workspace. "
                + CHECK_CLAIMS + " Then scope what it leaves open."
            ),
        ),
        WorkflowStep(
            "researcher",
            "Collect evidence",
            "Gather facts that bear on the problem: recent history of the involved files (git_log, "
            "git_show), tests that cover or miss the path, related features that share the code, "
            "and documented assumptions. Separate verified facts (with file:line) from guesses. "
            + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            ANALYSIS_ASK_TOOLS,
            prior_instructions=(
                "Look first for evidence on the prior analysis claims still marked UNVERIFIED."
            ),
        ),
        WorkflowStep(
            "investigator",
            "Root-cause hypotheses",
            "List the plausible root causes, most likely first. For each: the mechanism, evidence "
            "for and against it (file:line), a confidence (high, medium, low), and the check that "
            "would confirm or rule it out. " + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            ANALYSIS_ASK_TOOLS,
            prior_instructions=(
                "Keep the prior analysis causes that were confirmed, drop the refuted ones and say "
                "why, and add causes it missed."
            ),
        ),
        WorkflowStep(
            "architect",
            "Fix ideas",
            "For each likely root cause, propose one to three ways to fix it, from the smallest "
            "change to the most thorough. For each idea: what would change (files, functions), "
            "side effects on callers and related features, risks, and the test that would prove "
            "it. Recommend one. " + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            ANALYSIS_ASK_TOOLS,
            prior_instructions="Say which fix ideas in the prior analysis still hold and which do not.",
        ),
        WorkflowStep(
            "tech-lead",
            "Analysis report",
            "Write the final analysis report from the earlier outputs. Drop claims without "
            "evidence and duplicates. Use these headings: Summary (two or three sentences), "
            "Symptom, Evidence, Root-cause hypotheses (ranked, with confidence and how to confirm), "
            "Fix ideas (per cause, with side effects and the recommended one), Suggested next "
            "steps, Open questions. No GO/NO-GO verdict. Include the user's answers to questions "
            "asked during the run where they shaped a conclusion. " + NO_CHANGES,
            REVIEW_TOOLS,
            prior_instructions=(
                "Add a heading Prior analysis check right after Summary: each claim of the prior "
                "analysis with CONFIRMED, REFUTED or UNVERIFIED and its evidence, then what this "
                "run adds."
            ),
        ),
    ),
)

# Help plan something new: frame it, explore it from three sides at once,
# shape the architecture, then a plan. Nothing is built.
BRAINSTORMING = WorkflowDefinition(
    id="brainstorming",
    name="Brainstorming",
    description=(
        "Read-only planning help for an idea or feature: feature ideas, technology and "
        "architecture options, side effects and risks, and a phased plan. Nothing is built."
    ),
    result_agent="tech-lead",
    read_only=True,
    steps=(
        WorkflowStep(
            "po",
            "Frame the idea",
            "Restate the goal, who it is for and the value. Offer three to five feature ideas or "
            "variants, from a small first version to bolder ones, with scope, non-goals and how "
            "success would be measured. List open questions for the user. "
            + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            BRAINSTORM_ASK_TOOLS,
            prior_instructions=(
                "The run starts from a prior plan. Say what in it you keep, what you change and "
                "why, and what it leaves open, then build on it."
            ),
        ),
        # Three independent looks at the idea, at the same time.
        WorkflowStep(
            "researcher",
            "Technology options",
            "Propose technologies, libraries, patterns or services that fit the idea and this "
            "codebase, with pros, cons and maturity. Say what the workspace already uses that could "
            "be reused. Mark anything you could not verify in the workspace as unverified. "
            + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            BRAINSTORM_ASK_TOOLS,
            group="explore",
            prior_instructions="Check the technology choices in the prior plan against the workspace.",
        ),
        WorkflowStep(
            "analyzer",
            "Impact on existing code",
            "Find the modules, APIs, data and tests the idea would touch, and the side effects on "
            "existing features and users, with file:line. Note migrations and compatibility "
            "concerns. " + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            BRAINSTORM_ASK_TOOLS,
            group="explore",
            prior_instructions=(
                "Check the prior plan's claims about the existing code. " + CHECK_CLAIMS
            ),
        ),
        WorkflowStep(
            "investigator",
            "Risks and side effects",
            "List what could go wrong: security, privacy, performance, cost, reliability, "
            "operations, edge cases and unknowns. For each, how likely and how bad, and a way to "
            "reduce or test it early. " + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            BRAINSTORM_ASK_TOOLS,
            group="explore",
            prior_instructions="Name the risks the prior plan missed or underrated.",
        ),
        WorkflowStep(
            "architect",
            "Architecture options",
            "Sketch two or three architectures for the idea (components, boundaries, data flow), "
            "compare their trade-offs against the risks and impact found earlier, and recommend "
            "one. " + ASK_WHEN_UNCLEAR + " " + NO_CHANGES,
            BRAINSTORM_ASK_TOOLS,
            prior_instructions="Compare your options with the architecture in the prior plan, if it has one.",
        ),
        WorkflowStep(
            "tech-lead",
            "Brainstorming report",
            "Write the final brainstorming report from the earlier outputs. Drop duplicates. Use "
            "these headings: Summary (two or three sentences), Feature ideas, Technology options, "
            "Architecture (options and the recommended one), Side effects and risks, Plan "
            "(phases with a small first increment, and how each is tested), Open questions and "
            "decisions for the user. Include the user's answers to questions asked during the run "
            "where they shaped the plan. " + NO_CHANGES,
            BRAINSTORM_TOOLS,
            prior_instructions=(
                "Add a heading Changes from the prior plan right after Summary: what was kept, "
                "changed or dropped, and why."
            ),
        ),
    ),
)

# The fixed columns of the test case table. app/testcases.py reads the
# table back into CSV, so keep the names stable.
TEST_CASE_COLUMNS: tuple[str, ...] = (
    "ID", "Use case", "Requirement", "Question", "Type", "Preconditions",
    "Input / steps", "Expected result", "Priority",
)
TEST_CASE_HEADER = "| " + " | ".join(TEST_CASE_COLUMNS) + " |"
SAME_LANGUAGE = (
    "Write in the language of the task (the customer's requirement); keep the headings, "
    "table columns and IDs (R1, Q1, UC-01, TC-01) exactly as given here."
)
ASK_ONLY_TO_UNDERSTAND = (
    "Questions meant for the customer go in your list, not to ask_user. Call ask_user only when "
    "you cannot even tell what the requirement is about (which product, feature or screen) and "
    "neither the task nor the workspace says; ask at most once in this step."
)

# From a customer's written requirement to the questions to settle with the
# customer and the use cases and test cases that the system test will use.
# Read-only: the workspace is only read to see how the product behaves today.
REQUIREMENT_ANALYSIS = WorkflowDefinition(
    id="requirement-analysis",
    name="Requirement analysis",
    description=(
        "Read-only analysis of a customer requirement written in plain text: testable "
        "requirement statements, clarifying questions for the customer with proposed defaults, "
        "and use cases that double as system test cases (also as CSV). Nothing is changed."
    ),
    result_agent="system-test",
    read_only=True,
    steps=(
        WorkflowStep(
            "requirement-analyst",
            "Break down the requirement and list what to clarify",
            "The task is a requirement from a customer. Produce: Restatement (one or two "
            "sentences); Requirement statements, each small and testable, numbered R1, R2, ... "
            "and quoting the customer's words it comes from; Glossary of terms that need a "
            "precise meaning; Scope (in, out, unknown); Clarifying questions, numbered Q1, "
            "Q2, ..., one per gap, each with why the answer matters (what would be built or "
            "tested differently), two to four options, a proposed default and the R it affects. "
            "Look for: words with more than one meaning, missing limits and sizes, order and "
            "precedence, combinations and nesting, empty, invalid and extreme input, error "
            "messages, rounding and formats, locale, and what happens to existing behavior. "
            "If the workspace holds specs, docs or code for this feature, read them first and "
            "cite file:line. Assumptions: what you take as given until the customer answers. "
            + ASK_ONLY_TO_UNDERSTAND + " " + SAME_LANGUAGE + " " + NO_CHANGES,
            READ_TOOLS + ("ask_user",),
            prior_instructions=(
                "The run starts from earlier analysis or the customer's answers. Mark each "
                "earlier question ANSWERED (with the answer), STILL OPEN or NO LONGER NEEDED, "
                "turn answers into requirement statements, and ask only what is still open."
            ),
        ),
        # Two independent looks at the statements, at the same time.
        WorkflowStep(
            "analyzer",
            "Current behavior in the workspace",
            "Find the code, tests and docs of the feature this requirement is about. For each R "
            "and Q, say what the product does today (file:line) and whether that already "
            "answers the question, conflicts with the requirement or is missing. If the "
            "workspace has nothing related, say so in one line and stop; do not invent code. "
            + SAME_LANGUAGE + " " + NO_CHANGES,
            READ_TOOLS,
            group="explore",
        ),
        WorkflowStep(
            "investigator",
            "Edge cases and risks",
            "For each requirement statement, list the edge cases a tester must cover: boundary "
            "values, invalid and empty input, combinations and nesting, error handling, very "
            "large or long input, precision and rounding, locale and formats, and non-functional "
            "needs (speed, limits, accessibility) where they matter. Give concrete example "
            "inputs. Name any new question the earlier list misses as N1, N2, ... with options "
            "and a proposed default. " + SAME_LANGUAGE + " " + NO_CHANGES,
            READ_TOOLS,
            group="explore",
        ),
        WorkflowStep(
            "qa",
            "Acceptance criteria and coverage plan",
            "Merge the questions (Q and N) into one list without duplicates, renumbered Q1, "
            "Q2, ..., keeping the options and proposed default of each. For each requirement "
            "statement, write acceptance criteria as Given / When / Then and the test conditions "
            "to cover (positive, negative, boundary, error), and mark which conditions depend on "
            "an open question. Do not write test cases yet. No GO/NO-GO verdict. "
            + SAME_LANGUAGE + " " + NO_CHANGES,
            READ_TOOLS,
        ),
        WorkflowStep(
            "system-test",
            "Use cases and test cases",
            "Write the final document for discussing the requirement with the customer and for "
            "system testing, from the earlier outputs. Use these headings: Summary (two or three "
            "sentences), Requirement statements (R1, ...), Clarifying questions (a table with "
            "ID, Question, Why it matters, Options, Proposed default, Affects; the merged list), "
            "Assumptions, Use cases (UC-01, ...: actor, preconditions, main flow, alternative "
            "and error flows, the R and Q it covers), Test cases, Traceability (each R with its "
            "test cases; each open Q with the test cases whose expected result depends on it), "
            "Open items. Under Test cases put one Markdown table with exactly this header row:\n"
            + TEST_CASE_HEADER + "\n"
            "and one row per test case, IDs TC-01, TC-02, ... Each test case checks one thing "
            "with a concrete input and an exact expected result. Type is positive, negative, "
            "boundary or error; Priority is high, medium or low. When the expected result "
            "depends on an open question, write it for the proposed default and put the Q id "
            "in the Question column; otherwise write -. Cover every acceptance criterion and "
            "test condition from the coverage plan. Write a | inside a cell as \\|. "
            + SAME_LANGUAGE + " " + NO_CHANGES,
            READ_TOOLS,
            prior_instructions=(
                "Add a heading Changes since the earlier analysis right after Summary: questions "
                "answered, requirement statements added or changed, and test cases whose "
                "expected result changed."
            ),
        ),
    ),
)

WORKFLOWS: dict[str, WorkflowDefinition] = {
    workflow.id: workflow
    for workflow in (FEATURE, BUGFIX, CODE_REVIEW, ANALYSIS, BRAINSTORMING, REQUIREMENT_ANALYSIS)
}
DEFAULT_WORKFLOW = FEATURE.id


def workflow_list() -> list[dict]:
    return [workflow.public_dict() for workflow in WORKFLOWS.values()]
