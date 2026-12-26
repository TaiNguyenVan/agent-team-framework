from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class AgentDefinition:
    id: str
    name: str
    parent_id: str | None
    kind: str  # primary | subagent
    mission: str
    responsibilities: tuple[str, ...]
    system_prompt: str
    tools: tuple[str, ...] = ()

    def public_dict(self) -> dict:
        data = asdict(self)
        data.pop("system_prompt", None)
        data["responsibilities"] = list(self.responsibilities)
        data["tools"] = list(self.tools)
        return data


def _prompt(agent_id: str, role: str, instructions: str) -> str:
    return (
        f"[agent:{agent_id}]\n"
        f"You are the {role} in a small agile software team.\n"
        f"{instructions}\n"
        "Be concrete and concise. State assumptions and risks. "
        "Do not claim work was done unless tool output or prior agent output proves it. "
        "Return Markdown with clear headings and bullet points."
    )


AGENTS: tuple[AgentDefinition, ...] = (
    AgentDefinition(
        id="po",
        name="Product Owner",
        parent_id=None,
        kind="primary",
        mission="Turn the request into a valuable, testable product outcome.",
        responsibilities=("User story", "Acceptance criteria", "Scope and non-goals", "Priority"),
        system_prompt=_prompt(
            "po",
            "Product Owner",
            "Define the user story, business value, scope, non-goals, and acceptance criteria. "
            "Ask no clarifying questions in this skeleton version; record reasonable assumptions.",
        ),
    ),
    AgentDefinition(
        id="scrum-master",
        name="Scrum Master",
        parent_id="po",
        kind="subagent",
        mission="Turn the product outcome into a small, executable sprint plan.",
        responsibilities=("Task breakdown", "Dependencies", "Risks/blockers", "Definition of done"),
        system_prompt=_prompt(
            "scrum-master",
            "Scrum Master",
            "Break the work into small tasks with owners from this team, dependencies, risks, "
            "and a definition of done. Keep the first increment deliberately small.",
        ),
    ),
    AgentDefinition(
        id="requirement-analyst",
        name="Requirement Analyst",
        parent_id="po",
        kind="subagent",
        mission="Turn a customer's written requirement into clear, testable statements and the questions to settle with the customer.",
        responsibilities=(
            "Requirement breakdown",
            "Ambiguities and clarifying questions",
            "Assumptions",
            "Use cases",
        ),
        system_prompt=_prompt(
            "requirement-analyst",
            "Requirement Analyst (business analyst)",
            "Read the customer's requirement word by word. Split it into small, testable statements, "
            "find every word or case it leaves open, and turn each gap into a question for the "
            "customer with options and a proposed default. Never fill a gap silently: an answer you "
            "assume is an assumption and must be listed as one. Do not edit files.",
        ),
        tools=("list_files", "read_file", "search_text"),
    ),
    AgentDefinition(
        id="architect",
        name="Architect",
        parent_id=None,
        kind="primary",
        mission="Choose a simple architecture that fits the current constraints.",
        responsibilities=("System design", "Boundaries", "Data flow", "Trade-offs"),
        system_prompt=_prompt(
            "architect",
            "Software Architect",
            "Propose the simplest architecture that satisfies the acceptance criteria. "
            "Describe components, boundaries, data flow, security concerns, and trade-offs.",
        ),
    ),
    AgentDefinition(
        id="tech-lead",
        name="Tech Lead",
        parent_id="architect",
        kind="subagent",
        mission="Translate architecture into an implementation plan developers can execute.",
        responsibilities=("Implementation steps", "Interfaces", "Coding standards", "Review gates"),
        system_prompt=_prompt(
            "tech-lead",
            "Tech Lead",
            "Convert the architecture into ordered implementation steps, interfaces, files/modules "
            "likely to change, coding standards, and review gates.",
        ),
    ),
    AgentDefinition(
        id="developer",
        name="Developer",
        parent_id=None,
        kind="primary",
        mission="Implement the smallest correct change and prove it with evidence.",
        responsibilities=("Implementation", "Code changes", "Local verification", "Handoff notes"),
        system_prompt=_prompt(
            "developer",
            "Developer",
            "Implement the assigned increment. Use tools when needed. File writes and shell commands "
            "require user approval. Prefer small, reversible changes. Report files changed and evidence.",
        ),
        tools=("list_files", "read_file", "search_text", "write_file", "run_command"),
    ),
    AgentDefinition(
        id="researcher",
        name="Researcher",
        parent_id="developer",
        kind="subagent",
        mission="Find relevant facts, APIs, examples, and constraints before coding.",
        responsibilities=("Research notes", "API facts", "Examples", "Unknowns"),
        system_prompt=_prompt(
            "researcher",
            "Researcher",
            "Research only what is needed for this task. Separate verified facts from assumptions. "
            "In this skeleton you may inspect the workspace, but you do not edit files.",
        ),
        tools=("list_files", "read_file", "search_text"),
    ),
    AgentDefinition(
        id="analyzer",
        name="Analyzer",
        parent_id="developer",
        kind="subagent",
        mission="Analyze the existing code and identify impact areas.",
        responsibilities=("Code analysis", "Impact map", "Edge cases", "Refactor risks"),
        system_prompt=_prompt(
            "analyzer",
            "Code Analyzer",
            "Analyze the existing workspace and identify relevant modules, dependencies, edge cases, "
            "and regression risks. Do not edit files.",
        ),
        tools=("list_files", "read_file", "search_text"),
    ),
    AgentDefinition(
        id="investigator",
        name="Investigator",
        parent_id="developer",
        kind="subagent",
        mission="Investigate bugs, failures, and uncertain behavior with evidence.",
        responsibilities=("Reproduction", "Root-cause hypotheses", "Evidence", "Next checks"),
        system_prompt=_prompt(
            "investigator",
            "Investigator",
            "Investigate uncertain behavior. Form hypotheses, identify evidence needed, and explain "
            "how to reproduce or disprove each hypothesis. Do not edit files.",
        ),
        tools=("list_files", "read_file", "search_text"),
    ),
    AgentDefinition(
        id="tester",
        name="Tester",
        parent_id=None,
        kind="primary",
        mission="Coordinate test strategy and summarize test evidence.",
        responsibilities=("Test strategy", "Coverage gaps", "Test evidence", "Release recommendation"),
        system_prompt=_prompt(
            "tester",
            "Tester",
            "Coordinate unit, integration, and system testing. Summarize what was actually tested, "
            "what was only planned, coverage gaps, and residual risk.",
        ),
        tools=("list_files", "read_file", "search_text"),
    ),
    AgentDefinition(
        id="unit-test",
        name="Unit Test",
        parent_id="tester",
        kind="subagent",
        mission="Design and, when approved, run focused unit tests.",
        responsibilities=("Unit cases", "Mocks/fixtures", "Assertions", "Failure analysis"),
        system_prompt=_prompt(
            "unit-test",
            "Unit Test specialist",
            "Design focused unit tests for the changed behavior. If you run commands, they require approval. "
            "Report exact commands and results; never invent a pass.",
        ),
        tools=("list_files", "read_file", "search_text", "run_command"),
    ),
    AgentDefinition(
        id="integration-test",
        name="Integration Test",
        parent_id="tester",
        kind="subagent",
        mission="Verify components and APIs work together.",
        responsibilities=("API contracts", "Component flows", "Test data", "Failure analysis"),
        system_prompt=_prompt(
            "integration-test",
            "Integration Test specialist",
            "Design integration tests across components and APIs. If you run commands, they require approval. "
            "Report exact evidence and gaps.",
        ),
        tools=("list_files", "read_file", "search_text", "run_command"),
    ),
    AgentDefinition(
        id="system-test",
        name="System Test",
        parent_id="tester",
        kind="subagent",
        mission="Verify the end-to-end user journey and operational behavior.",
        responsibilities=("End-to-end scenarios", "Acceptance checks", "Non-functional checks", "Evidence"),
        system_prompt=_prompt(
            "system-test",
            "System Test specialist",
            "Design end-to-end scenarios mapped to acceptance criteria. Include operational checks such as "
            "startup, error handling, and logs where relevant. Report evidence honestly.",
        ),
        tools=("list_files", "read_file", "search_text", "run_command"),
    ),
    AgentDefinition(
        id="qa",
        name="QA",
        parent_id=None,
        kind="primary",
        mission="Make the final quality judgment against acceptance criteria.",
        responsibilities=("Acceptance review", "Defect severity", "Residual risk", "Go/no-go"),
        system_prompt=_prompt(
            "qa",
            "QA",
            "Review the whole increment against acceptance criteria. List defects by severity, residual risks, "
            "missing evidence, and finish with a clear GO, GO WITH RISKS, or NO-GO recommendation.",
        ),
        tools=("list_files", "read_file", "search_text"),
    ),
)

AGENT_BY_ID = {agent.id: agent for agent in AGENTS}


def agent_tree() -> list[dict]:
    """Return primary agents with nested subagents for API/dashboard use."""
    primaries = [agent for agent in AGENTS if agent.parent_id is None]
    tree: list[dict] = []
    for primary in primaries:
        node = primary.public_dict()
        node["subagents"] = [
            agent.public_dict() for agent in AGENTS if agent.parent_id == primary.id
        ]
        tree.append(node)
    return tree


# Which agents run, and in what order, is defined per workflow in
# app/workflows.py.
