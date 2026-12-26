"""The run's result as a Markdown report (``GET /api/runs/{id}/report``).

The result is the final output of the workflow's ``result_agent``: for
``analysis`` the analysis report, for ``brainstorming`` the plan, for
``requirement-analysis`` the questions, use cases and test cases. This adds
a short header (workflow, task, run) so the file makes sense on its own.
"""
from __future__ import annotations

import re
from typing import Mapping

from .testcases import extract_test_cases
from .workflows import WORKFLOWS, WorkflowDefinition


def report_filename(run: dict) -> str:
    workflow = re.sub(r"[^A-Za-z0-9_-]", "", str(run.get("workflow") or "run")) or "run"
    run_id = re.sub(r"[^A-Za-z0-9_-]", "", str(run.get("id") or "")) or "report"
    return f"{workflow}-{run_id}.md"


def run_report(run: dict, workflows: Mapping[str, WorkflowDefinition] | None = None) -> str | None:
    """Markdown for a run with a result, or None while it has none.
    ``workflows`` is the manager's (custom ones included); built-ins by default."""
    result = (run.get("result") or "").strip()
    if not result:
        return None
    definition = (WORKFLOWS if workflows is None else workflows).get(run.get("workflow") or "")
    name = definition.name if definition else str(run.get("workflow") or "Run")
    lines = [
        f"# {name} report",
        "",
        f"- Workflow: {name} (`{run.get('workflow')}`)"
        + (", read-only" if definition and definition.read_only else ""),
        f"- Run: `{run.get('id')}`, {run.get('status')}, started {run.get('created_at')}",
    ]
    if run.get("target"):
        lines.append(f"- Target: `{run['target']}`")
    if run.get("parent_run_id"):
        lines.append(f"- Continues run `{run['parent_run_id']}`")
    elif run.get("prior"):
        lines.append("- Started from a prior analysis or plan given by the user")
    table = extract_test_cases(result)
    if table:
        lines.append(
            f"- Test cases: {len(table[1])}, also as CSV at `/api/runs/{run.get('id')}/test-cases.csv`"
        )
    if run.get("status") != "completed":
        # verification_failed: the result is the failing gate's report.
        lines.append(f"- Note: the run did not complete ({run.get('error') or run.get('status')}).")
    lines += ["", "## Task", "", str(run.get("task") or "").strip(), "", "---", "", result, ""]
    return "\n".join(lines)
