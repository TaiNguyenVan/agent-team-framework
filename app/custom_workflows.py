"""Workflows that users declare in files (``AGENT_WORKFLOWS``).

``AGENT_WORKFLOWS`` names one file or a folder of files. Each ``.json`` or
``.toml`` file holds one workflow, or several under ``workflows``::

    {
      "id": "security-review",
      "name": "Security review",
      "description": "Read-only look for security problems.",
      "read_only": true,
      "steps": [
        {"agent": "analyzer", "title": "Map inputs", "tools": ["list_files", "read_file", "search_text"]},
        {"agent": "investigator", "title": "Find weaknesses", "group": "look"},
        {"agent": "researcher", "title": "Check dependencies", "group": "look"},
        {"agent": "qa", "title": "Findings and verdict"}
      ]
    }

A custom workflow becomes the same ``WorkflowDefinition`` as a built-in
one and runs on the same engine, so every safety rule still holds:
``read_only`` strips and refuses every tool that needs approval, write
tools and commands still wait for approval, the command policy and the
sandbox still apply, and ``_run_agent`` refuses any tool the step was not
granted. A file can only choose among the built-in agents and tools; it
cannot add a tool, change an agent's role prompt or turn approvals off.

Everything is checked when the server starts. A file with any problem
stops the start with a ``WorkflowFileError`` that lists every problem with
the file and the step it is in. Files are read as UTF-8; a byte order mark
(Windows PowerShell 5.1) is allowed, UTF-16 is refused with a clear error.
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any, Iterable

from .agents import AGENT_BY_ID
from .jsonfiles import read_json_text
from .tools import APPROVAL_REQUIRED, TOOL_SCHEMAS
from .workflows import WORKFLOWS, FixLoop, WorkflowDefinition, WorkflowStep

SUFFIXES = (".json", ".toml")
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
GROUP_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
MAX_STEPS = len(AGENT_BY_ID)
LIMITS = {
    "name": 80,
    "description": 1_000,
    "title": 200,
    "instructions": 20_000,
    "prior_instructions": 20_000,
}

WORKFLOW_KEYS = {
    "id", "name", "description", "steps", "result_agent", "read_only",
    "requires_target", "fix_loop",
}
STEP_KEYS = {"agent", "title", "instructions", "tools", "group", "prior_instructions"}
FIX_LOOP_KEYS = {"fixer", "gates"}


class WorkflowFileError(ValueError):
    """A workflow file that cannot be used. ``problems`` lists each one."""

    def __init__(self, path: Path | str, problems: list[str]):
        self.path = str(path)
        self.problems = list(problems)
        lines = "\n".join(f"  - {p}" for p in self.problems)
        super().__init__(f"{self.path}: {len(self.problems)} problem(s) in the workflow file:\n{lines}")


def workflow_files(path: Path) -> list[Path]:
    """The workflow files ``AGENT_WORKFLOWS`` points at, in name order."""
    if path.is_dir():
        return sorted(
            (p for p in path.iterdir() if p.is_file() and p.suffix.lower() in SUFFIXES),
            key=lambda p: p.name.lower(),
        )
    if path.is_file():
        if path.suffix.lower() not in SUFFIXES:
            raise WorkflowFileError(path, ["the file must end in .json or .toml"])
        return [path]
    raise WorkflowFileError(path, ["no such file or folder (AGENT_WORKFLOWS)"])


def load_workflows(path: Path | str) -> list[WorkflowDefinition]:
    """Read and check every workflow under ``path`` (a file or a folder).

    Raises ``WorkflowFileError`` for the first file with problems, listing
    all of that file's problems, and for an id used twice or an id of a
    built-in workflow."""
    found: list[WorkflowDefinition] = []
    seen: dict[str, str] = {}
    for file in workflow_files(Path(path)):
        for definition in load_file(file):
            if definition.id in seen:
                raise WorkflowFileError(
                    file, [f"workflow id {definition.id!r} is already used in {seen[definition.id]}"]
                )
            seen[definition.id] = file.name
            found.append(definition)
    return found


def all_workflows(path: Path | str | None) -> dict[str, WorkflowDefinition]:
    """The built-in workflows, then the custom ones from ``path`` (if any)."""
    workflows = dict(WORKFLOWS)
    if path:
        for definition in load_workflows(path):
            workflows[definition.id] = definition
    return workflows


def load_file(path: Path) -> list[WorkflowDefinition]:
    try:
        text = read_json_text(path)
    except OSError as exc:
        raise WorkflowFileError(path, [f"cannot read the file: {exc}"]) from exc
    except ValueError as exc:  # not UTF-8
        raise WorkflowFileError(path, [str(exc)]) from exc
    try:
        if path.suffix.lower() == ".toml":
            data: Any = tomllib.loads(text)
        else:
            data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise WorkflowFileError(
            path, [f"not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})"]
        ) from exc
    except tomllib.TOMLDecodeError as exc:
        raise WorkflowFileError(path, [f"not valid TOML: {exc}"]) from exc
    return parse_document(data, path)


def parse_document(data: Any, path: Path | str = "<workflows>") -> list[WorkflowDefinition]:
    """Workflows from the parsed content of one file."""
    if not isinstance(data, dict):
        raise WorkflowFileError(path, ["the file must hold an object (a workflow, or 'workflows')"])
    if "workflows" in data:
        extra = sorted(set(data) - {"workflows"})
        raw_list = data["workflows"]
        problems = [f"unknown key(s) next to 'workflows': {', '.join(extra)}"] if extra else []
        if not isinstance(raw_list, list) or not raw_list:
            problems.append("'workflows' must be a non-empty list of workflows")
            raise WorkflowFileError(path, problems)
    else:
        raw_list, problems = [data], []
    definitions: list[WorkflowDefinition] = []
    ids: set[str] = set()
    for number, raw in enumerate(raw_list, 1):
        where = f"workflow {number}" if len(raw_list) > 1 else "workflow"
        definition, found = parse_workflow(raw, where, source=Path(str(path)).name)
        problems += found
        if definition is not None:
            if definition.id in ids:
                problems.append(f"workflow id {definition.id!r} is used twice in this file")
            ids.add(definition.id)
            definitions.append(definition)
    if problems:
        raise WorkflowFileError(path, problems)
    return definitions


def _text(raw: dict, key: str, where: str, problems: list[str], *, required: bool = False) -> str:
    value = raw.get(key)
    if value is None:
        if required:
            problems.append(f"{where}: '{key}' is required")
        return ""
    if not isinstance(value, str):
        problems.append(f"{where}: '{key}' must be text")
        return ""
    value = value.strip()
    if required and not value:
        problems.append(f"{where}: '{key}' must not be empty")
    limit = LIMITS.get(key)
    if limit and len(value) > limit:
        problems.append(f"{where}: '{key}' is too long ({len(value)} characters, at most {limit})")
    return value


def _bool(raw: dict, key: str, where: str, problems: list[str]) -> bool:
    value = raw.get(key, False)
    if not isinstance(value, bool):
        problems.append(f"{where}: '{key}' must be true or false")
        return False
    return value


def _unknown(raw: dict, allowed: set[str], where: str, problems: list[str]) -> None:
    extra = sorted(set(raw) - allowed)
    if extra:
        problems.append(
            f"{where}: unknown key(s) {', '.join(repr(k) for k in extra)}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )


def _agent(value: Any, where: str, problems: list[str]) -> str | None:
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where}: must name an agent")
        return None
    if value not in AGENT_BY_ID:
        problems.append(
            f"{where}: unknown agent {value!r}; expected one of: {', '.join(AGENT_BY_ID)}"
        )
        return None
    return value


def _tools(raw: Any, where: str, read_only: bool, problems: list[str]) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not all(isinstance(t, str) for t in raw):
        problems.append(f"{where}: 'tools' must be a list of tool names")
        return None
    tools: list[str] = []
    for name in raw:
        if name in tools:
            problems.append(f"{where}: tool {name!r} is listed twice")
        elif name.startswith("mcp__"):
            problems.append(
                f"{where}: {name!r}: MCP tools are not listed here; they come from "
                "AGENT_MCP_CONFIG (its 'agents' choose who gets them)"
            )
        elif name not in TOOL_SCHEMAS:
            problems.append(
                f"{where}: unknown tool {name!r}; expected some of: {', '.join(TOOL_SCHEMAS)}"
            )
        elif read_only and name in APPROVAL_REQUIRED:
            problems.append(
                f"{where}: {name!r} changes the workspace, so a read_only workflow cannot grant it"
            )
        else:
            tools.append(name)
    return tuple(tools)


def parse_workflow(
    raw: Any, where: str = "workflow", source: str | None = None
) -> tuple[WorkflowDefinition | None, list[str]]:
    """One workflow and the problems found in it (empty when it is usable)."""
    problems: list[str] = []
    if not isinstance(raw, dict):
        return None, [f"{where}: must be an object"]
    workflow_id = raw.get("id")
    if not isinstance(workflow_id, str) or not ID_PATTERN.match(workflow_id):
        problems.append(
            f"{where}: 'id' is required: lowercase letters, digits, '-' or '_', at most 48 "
            "characters, starting with a letter or digit"
        )
        workflow_id = None
    else:
        where = f"workflow {workflow_id!r}"
        if workflow_id in WORKFLOWS:
            problems.append(f"{where}: is a built-in workflow; choose another id")
    _unknown(raw, WORKFLOW_KEYS, where, problems)
    name = _text(raw, "name", where, problems) or (workflow_id or "")
    description = _text(raw, "description", where, problems)
    read_only = _bool(raw, "read_only", where, problems)
    requires_target = _bool(raw, "requires_target", where, problems)

    raw_steps = raw.get("steps")
    steps: list[WorkflowStep] = []
    if not isinstance(raw_steps, list) or not raw_steps:
        problems.append(f"{where}: 'steps' must be a non-empty list")
        raw_steps = []
    elif len(raw_steps) > MAX_STEPS:
        problems.append(f"{where}: at most {MAX_STEPS} steps (one per agent)")
    used: dict[str, int] = {}
    for number, raw_step in enumerate(raw_steps, 1):
        at = f"{where}, step {number}"
        if not isinstance(raw_step, dict):
            problems.append(f"{at}: must be an object")
            continue
        agent_id = _agent(raw_step.get("agent"), f"{at}: 'agent'", problems)
        if agent_id:
            at = f"{where}, step {number} ({agent_id})"
            if agent_id in used:
                # Outputs, statuses and checkpoints are kept per agent.
                problems.append(
                    f"{at}: agent {agent_id!r} is already step {used[agent_id]}; each agent "
                    "can run once per workflow"
                )
            used.setdefault(agent_id, number)
        _unknown(raw_step, STEP_KEYS, at, problems)
        title = _text(raw_step, "title", at, problems, required=True)
        instructions = _text(raw_step, "instructions", at, problems)
        prior_instructions = _text(raw_step, "prior_instructions", at, problems)
        tools = _tools(raw_step.get("tools"), at, read_only, problems)
        group = raw_step.get("group")
        if group is not None and (not isinstance(group, str) or not GROUP_PATTERN.match(group)):
            problems.append(
                f"{at}: 'group' must be a short name of letters, digits, '-' or '_'"
            )
            group = None
        if agent_id:
            steps.append(
                WorkflowStep(
                    agent_id, title, instructions, tools, group or None, prior_instructions
                )
            )

    _check_groups(steps, where, problems)
    agent_ids = [s.agent_id for s in steps]

    result_agent = raw.get("result_agent")
    if result_agent is None:
        if steps and steps[-1].group:
            problems.append(
                f"{where}: the last steps run in parallel, so name 'result_agent' (whose output "
                "becomes the result)"
            )
        result_agent = steps[-1].agent_id if steps else None
    elif _agent(result_agent, f"{where}: 'result_agent'", problems) and result_agent not in agent_ids:
        problems.append(f"{where}: 'result_agent' {result_agent!r} is not one of the steps")

    fix_loop = _fix_loop(raw.get("fix_loop"), steps, read_only, where, problems)

    if problems or workflow_id is None:
        return None, problems
    return (
        WorkflowDefinition(
            id=workflow_id,
            name=name,
            description=description,
            steps=tuple(steps),
            result_agent=result_agent,  # type: ignore[arg-type]
            read_only=read_only,
            requires_target=requires_target,
            fix_loop=fix_loop,
            source=source,
        ),
        [],
    )


def _check_groups(steps: list[WorkflowStep], where: str, problems: list[str]) -> None:
    """A group is one run of consecutive steps with at least two members."""
    finished: set[str] = set()
    index = 0
    while index < len(steps):
        group = steps[index].group
        end = index + 1
        while group and end < len(steps) and steps[end].group == group:
            end += 1
        if group:
            if group in finished:
                problems.append(
                    f"{where}: the steps of group {group!r} must be next to each other"
                )
            elif end - index < 2:
                problems.append(
                    f"{where}, step {index + 1} ({steps[index].agent_id}): group {group!r} has one "
                    "step; a group runs two or more steps at the same time"
                )
            finished.add(group)
        index = end


def _fix_loop(
    raw: Any, steps: list[WorkflowStep], read_only: bool, where: str, problems: list[str]
) -> FixLoop | None:
    if raw is None:
        return None
    at = f"{where}: 'fix_loop'"
    if not isinstance(raw, dict):
        problems.append(f"{at} must be an object with 'fixer' and 'gates'")
        return None
    _unknown(raw, FIX_LOOP_KEYS, at, problems)
    if read_only:
        problems.append(f"{at}: a read_only workflow cannot fix anything, so it has no fix loop")
    agent_ids = [s.agent_id for s in steps]
    fixer = _agent(raw.get("fixer"), f"{at}: 'fixer'", problems)
    fixer_index = agent_ids.index(fixer) if fixer in agent_ids else None
    if fixer and fixer_index is None:
        problems.append(f"{at}: the fixer {fixer!r} is not one of the steps")
    if fixer_index is not None and steps[fixer_index].group:
        problems.append(f"{at}: the fixer {fixer!r} must not be in a parallel group")
    gates_raw = raw.get("gates")
    if not isinstance(gates_raw, list) or not gates_raw:
        problems.append(f"{at}: 'gates' must be a non-empty list of agents")
        return None
    gates: list[str] = []
    for gate in gates_raw:
        gate_id = _agent(gate, f"{at}: gate", problems)
        if not gate_id:
            continue
        if gate_id in gates:
            problems.append(f"{at}: gate {gate_id!r} is listed twice")
        elif gate_id not in agent_ids:
            problems.append(f"{at}: gate {gate_id!r} is not one of the steps")
        elif fixer_index is not None and agent_ids.index(gate_id) <= fixer_index:
            problems.append(f"{at}: gate {gate_id!r} must come after the fixer {fixer!r}")
        gates.append(gate_id)
    if not fixer:
        return None
    return FixLoop(fixer=fixer, gates=tuple(gates))


def describe(workflows: Iterable[WorkflowDefinition]) -> str:
    """A short text list for ``agent-team workflows``."""
    lines = []
    for w in workflows:
        flags = [f for f, on in (
            ("read-only", w.read_only),
            ("needs target", w.requires_target),
            (f"fix loop: {w.fix_loop.fixer} <- {', '.join(w.fix_loop.gates)}" if w.fix_loop else "", bool(w.fix_loop)),
        ) if on]
        origin = f"custom, {w.source}" if w.source else "built-in"
        lines.append(f"{w.id} - {w.name} ({origin}{'; ' + '; '.join(flags) if flags else ''})")
        units: list[str] = []
        index = 0
        while index < len(w.steps):
            end = w.unit_end(index)
            units.append(" + ".join(s.agent_id for s in w.steps[index:end]))
            index = end
        lines.append("    " + " -> ".join(units) + f"  => result: {w.result_agent}")
    return "\n".join(lines)
