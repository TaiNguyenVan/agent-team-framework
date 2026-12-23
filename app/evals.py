"""Quality eval: run sample tasks on recorded model answers and score them.

Record once against a real endpoint, then replay as often as you like:

    # Record: every case in evals/cases against the configured model(s).
    python -m app.evals --record my-model

    # Replay every recording under evals/recordings and score it (no model calls).
    python -m app.evals

A case (``evals/cases/<id>.json``) is a task, a workflow, files to seed the
workspace with, and criteria. A recording is
``evals/recordings/<label>/<case id>.jsonl`` (see app/replay.py); one label
per model or prompt version you want to compare. The score says how many
criteria passed; the report also gives, for every label, how often the test
and QA steps wrote an explicit ``VERDICT:`` line, the tokens used and the
fix attempts.

Replaying scores the recorded answers. To measure a prompt change, record a
new label with the new prompts and compare it with the old label; the
``drift`` column counts calls whose prompt differs from the one recorded.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .config import Settings
from .jsonfiles import read_json_text
from .replay import RecordingProvider, ReplayProvider, forget_recording
from .verdicts import has_verdict_line

def _data_dir() -> Path:
    """evals/ of this repository, or the copy installed with the package."""
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "evals", here / "evals_data"):
        if (candidate / "cases").is_dir():
            return candidate
    return Path.cwd() / "evals"


DATA = _data_dir()
DEFAULT_CASES = DATA / "cases"
DEFAULT_RECORDINGS = DATA / "recordings"
APPROVE_MODES = ("none", "writes", "all")
FINAL = {"completed", "failed", "cancelled", "interrupted"}


@dataclass
class Case:
    id: str
    task: str
    workflow: str = "feature"
    description: str = ""
    target: str | None = None
    files: dict[str, str] = field(default_factory=dict)
    # Files written and committed as a second commit (for a review target
    # such as HEAD~1...HEAD). Needs git.
    changes: dict[str, str] = field(default_factory=dict)
    git: bool = False
    # Which approvals the eval grants: "none", "writes" (write_file and the
    # other file tools, never run_command) or "all".
    approve: str = "writes"
    criteria: list[dict[str, Any]] = field(default_factory=list)
    timeout_seconds: int = 300
    path: Path | None = None

    @classmethod
    def load(cls, path: Path) -> "Case":
        data = json.loads(read_json_text(path))
        if not isinstance(data, dict):
            raise ValueError(f"{path}: a case is a JSON object")
        case = cls(
            id=str(data.get("id") or path.stem),
            task=str(data.get("task") or ""),
            workflow=str(data.get("workflow") or "feature"),
            description=str(data.get("description") or ""),
            target=data.get("target"),
            files={str(k): str(v) for k, v in (data.get("files") or {}).items()},
            changes={str(k): str(v) for k, v in (data.get("changes") or {}).items()},
            git=bool(data.get("git") or data.get("target") or data.get("changes")),
            approve=str(data.get("approve") or "writes"),
            criteria=list(data.get("criteria") or []),
            timeout_seconds=int(data.get("timeout_seconds") or 300),
            path=path,
        )
        if not case.task:
            raise ValueError(f"{path}: 'task' is required")
        if case.approve not in APPROVE_MODES:
            raise ValueError(f"{path}: 'approve' must be one of {', '.join(APPROVE_MODES)}")
        for criterion in case.criteria:
            if criterion.get("type") not in CRITERIA:
                raise ValueError(
                    f"{path}: unknown criterion {criterion.get('type')!r}; "
                    f"expected one of {', '.join(sorted(CRITERIA))}"
                )
        return case


def load_cases(directory: Path) -> list[Case]:
    cases = [Case.load(path) for path in sorted(Path(directory).glob("*.json"))]
    ids = [case.id for case in cases]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate case ids: {', '.join(duplicates)}")
    return cases


# ---------------------------------------------------------------- a finished run


@dataclass
class RunFacts:
    """What the criteria look at, taken from a finished run's events."""

    status: str
    error: str | None
    outputs: dict[str, str]
    gates: list[dict[str, Any]]
    tools: list[tuple[str, str]]
    fix_attempts: int
    tokens: int
    tokens_estimated: bool
    model_calls: int
    workspace: Path

    @classmethod
    def from_run(cls, detail: dict[str, Any], events: list[dict[str, Any]], workspace: Path):
        outputs: dict[str, str] = {}
        gates: list[dict[str, Any]] = []
        tools: list[tuple[str, str]] = []
        model_calls = 0
        for event in events:
            data = event.get("data") or {}
            if event["type"] == "AGENT_FINISHED":
                outputs[event["agent_id"]] = data.get("output") or ""
                if data.get("gate"):
                    gates.append(
                        {
                            "agent": event["agent_id"],
                            "verdict": data.get("verdict"),
                            "verdict_line": has_verdict_line(data.get("output")),
                        }
                    )
            elif event["type"] == "TOOL_CALL_STARTED":
                tools.append((event.get("agent_id") or "", data.get("tool") or ""))
            elif event["type"] == "MODEL_CALL_FINISHED":
                model_calls += 1
        total = (detail.get("token_usage") or {}).get("total") or {}
        return cls(
            status=detail["status"],
            error=detail.get("error"),
            outputs=outputs,
            gates=gates,
            tools=tools,
            fix_attempts=sum(1 for e in events if e["type"] == "FIX_ATTEMPT_STARTED"),
            tokens=int(total.get("total_tokens") or 0),
            tokens_estimated=bool(total.get("estimated")),
            model_calls=model_calls,
            workspace=workspace,
        )


# ---------------------------------------------------------------- criteria
# Each returns (passed, detail). ``detail`` says what was found.


def _run_status(facts: RunFacts, c: dict) -> tuple[bool, str]:
    expected = c.get("equals", "completed")
    return facts.status == expected, f"status {facts.status}"


def _verdict_lines(facts: RunFacts, c: dict) -> tuple[bool, str]:
    wanted = set(c.get("agents") or [])
    gates = [g for g in facts.gates if not wanted or g["agent"] in wanted]
    if not gates:
        return False, "no test or QA step asked for a verdict"
    missing = [g["agent"] for g in gates if not g["verdict_line"]]
    found = len(gates) - len(missing)
    return not missing, f"{found}/{len(gates)} with VERDICT" + (
        f"; missing: {', '.join(missing)}" if missing else ""
    )


def _output_matches(facts: RunFacts, c: dict) -> tuple[bool, str]:
    agent = c.get("agent") or ""
    pattern = c.get("pattern") or ""
    output = facts.outputs.get(agent)
    if output is None:
        return False, f"{agent} did not finish"
    found = re.search(pattern, output) is not None
    return found, "found" if found else "not found"


def _output_excludes(facts: RunFacts, c: dict) -> tuple[bool, str]:
    agent = c.get("agent")
    pattern = c.get("pattern") or ""
    texts = [facts.outputs.get(agent, "")] if agent else list(facts.outputs.values())
    hit = any(re.search(pattern, text) for text in texts)
    return not hit, "found" if hit else "not found"


def _file_contains(facts: RunFacts, c: dict) -> tuple[bool, str]:
    path = facts.workspace / (c.get("path") or "")
    if not path.is_file():
        return False, "file missing"
    text = path.read_text(encoding="utf-8", errors="replace")
    pattern = c.get("pattern")
    if not pattern:
        return True, "file exists"
    found = re.search(pattern, text) is not None
    return found, "found" if found else "not found"


def _tool_called(facts: RunFacts, c: dict) -> tuple[bool, str]:
    agent, tool = c.get("agent"), c.get("tool") or ""
    count = sum(1 for a, t in facts.tools if t == tool and (not agent or a == agent))
    minimum = int(c.get("min", 1))
    return count >= minimum, f"{count} call(s)"


def _max_tokens(facts: RunFacts, c: dict) -> tuple[bool, str]:
    limit = int(c.get("value", 0))
    note = " (estimated)" if facts.tokens_estimated else ""
    return facts.tokens <= limit, f"{facts.tokens} tokens{note}"


def _max_fix_attempts(facts: RunFacts, c: dict) -> tuple[bool, str]:
    limit = int(c.get("value", 0))
    return facts.fix_attempts <= limit, f"{facts.fix_attempts} fix attempt(s)"


CRITERIA = {
    "run_status": _run_status,
    "verdict_lines": _verdict_lines,
    "output_matches": _output_matches,
    "output_excludes": _output_excludes,
    "file_contains": _file_contains,
    "tool_called": _tool_called,
    "max_tokens": _max_tokens,
    "max_fix_attempts": _max_fix_attempts,
}


def criterion_name(c: dict) -> str:
    if c.get("name"):
        return str(c["name"])
    parts = [c["type"]] + [f"{k}={c[k]}" for k in ("agent", "tool", "path", "equals", "value") if k in c]
    return " ".join(str(p) for p in parts)


def score(case: Case, facts: RunFacts) -> list[dict[str, Any]]:
    results = []
    for criterion in case.criteria:
        try:
            passed, detail = CRITERIA[criterion["type"]](facts, criterion)
        except (re.error, ValueError, TypeError) as exc:
            passed, detail = False, f"bad criterion: {exc}"
        results.append({"name": criterion_name(criterion), "passed": passed, "detail": detail})
    return results


# ---------------------------------------------------------------- running a case


def _approves(mode: str, action: str) -> bool:
    if mode == "all":
        return True
    if mode == "writes":
        return action != "run_command"
    return False


def _write_files(case: Case, workspace: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = (workspace / name).resolve()
        if workspace.resolve() not in path.parents:
            raise ValueError(f"case {case.id}: file {name!r} is outside the workspace")
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="\n": the same bytes on every OS, so recordings match.
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)


def _seed_workspace(case: Case, workspace: Path) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    _write_files(case, workspace, case.files)
    if case.git:
        def git(*args):
            subprocess.run(["git", *args], cwd=workspace, check=True, capture_output=True)
        git("init", "-q")
        git("config", "user.email", "eval@example.com")
        git("config", "user.name", "Eval")
        git("config", "core.autocrlf", "false")
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "eval seed")
        if case.changes:
            _write_files(case, workspace, case.changes)
            git("add", "-A")
            git("commit", "-q", "-m", "eval change")


def run_case(
    case: Case,
    provider,
    *,
    settings: Settings | None = None,
    keep: Path | None = None,
    role_providers: dict[str, tuple[Any, Any]] | None = None,
) -> dict[str, Any]:
    """Run ``case`` with ``provider`` in a fresh temporary workspace and score it.

    ``settings`` gives limits such as max_tool_steps; workspace, database and
    provider always come from the eval. Approvals are answered as the case's
    ``approve`` says. ``keep`` copies the final workspace there.
    ``role_providers`` (agent id -> (provider, ModelChoice), as
    routing.build_roles returns) answers those agents instead of
    ``provider``, as AGENT_MODELS does in a normal run.
    """
    from .workflow import WorkflowManager  # imported late: the CLI loads fast

    base = settings or Settings()
    with tempfile.TemporaryDirectory(prefix=f"eval-{case.id}-") as tmp:
        workspace = Path(tmp) / "workspace"
        _seed_workspace(case, workspace)
        run_settings = replace(
            base,
            workspace=workspace,
            database=Path(tmp) / "eval.db",
            mock=True,
            record_path=None,
            replay_path=None,
            snapshots=False,
            auto_resume=False,
        )
        manager = WorkflowManager(run_settings)
        manager.provider = provider
        manager.role_providers = dict(role_providers or {})
        started = time.monotonic()
        run = manager.create_run(case.task, case.workflow, case.target)
        run_id = run["id"]
        deadline = started + case.timeout_seconds
        timed_out = False
        while True:
            detail = manager.get_run_detail(run_id)
            for approval in detail["approvals"]:
                if approval["status"] == "pending":
                    decision = "approved" if _approves(case.approve, approval["action"]) else "rejected"
                    manager.decide_approval(run_id, approval["id"], decision)
            if detail["status"] in FINAL:
                break
            if time.monotonic() > deadline:
                timed_out = True
                manager.cancel_run(run_id)
                deadline = time.monotonic() + 10
            time.sleep(0.02)
        detail = manager.get_run_detail(run_id)
        events = manager.store.list_events(run_id)
        facts = RunFacts.from_run(detail, events, workspace)
        results = score(case, facts)
        if keep is not None:
            shutil.rmtree(keep, ignore_errors=True)
            shutil.copytree(workspace, keep)
    gates = facts.gates
    return {
        "case": case.id,
        "status": facts.status,
        "error": facts.error,
        "timed_out": timed_out,
        "seconds": round(time.monotonic() - started, 2),
        "criteria": results,
        "passed": sum(1 for r in results if r["passed"]),
        "total": len(results),
        "gates": len(gates),
        "verdict_lines": sum(1 for g in gates if g["verdict_line"]),
        "verdicts": {g["agent"]: g["verdict"] for g in gates},
        "tokens": facts.tokens,
        "tokens_estimated": facts.tokens_estimated,
        "model_calls": facts.model_calls,
        "fix_attempts": facts.fix_attempts,
    }


def replay_case(case: Case, recording: Path, settings: Settings | None = None) -> dict[str, Any]:
    provider = ReplayProvider(recording)
    result = run_case(case, provider, settings=settings)
    result["drift"] = len(provider.drift)
    result["unused_answers"] = provider.unused()
    result["models"] = provider.models
    return result


def record_case(
    case: Case,
    provider,
    recording: Path,
    label: str,
    settings: Settings | None = None,
    role_providers: dict[str, tuple[Any, Any]] | None = None,
) -> dict[str, Any]:
    """Run ``case`` and record every answer to ``recording``.

    ``provider`` answers every agent that ``role_providers`` (from
    routing.build_roles, i.e. AGENT_MODELS) does not route elsewhere. All
    answers go to the same file; lines from a routed agent carry its
    ``provider:model`` as their model.
    """
    recording.parent.mkdir(parents=True, exist_ok=True)
    if recording.exists():
        recording.unlink()
    forget_recording(recording)
    wrapped: dict[int, RecordingProvider] = {}
    roles: dict[str, tuple[Any, Any]] = {}
    for agent_id, (inner, choice) in (role_providers or {}).items():
        if id(inner) not in wrapped:
            wrapped[id(inner)] = RecordingProvider(inner, recording, label=choice.label())
        roles[agent_id] = (wrapped[id(inner)], choice)
    result = run_case(
        case,
        RecordingProvider(provider, recording, label=label),
        settings=settings,
        role_providers=roles,
    )
    result["drift"] = 0
    result["unused_answers"] = 0
    result["models"] = sorted({label} | {choice.label() for _, choice in roles.values()})
    return result


# ---------------------------------------------------------------- reports


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    passed = sum(r["passed"] for r in results)
    total = sum(r["total"] for r in results)
    gates = sum(r["gates"] for r in results)
    lines = sum(r["verdict_lines"] for r in results)
    return {
        "cases": len(results),
        "cases_passed": sum(1 for r in results if r["passed"] == r["total"] and r["total"]),
        "criteria_passed": passed,
        "criteria_total": total,
        "score": round(passed / total, 3) if total else None,
        "verdict_line_rate": round(lines / gates, 3) if gates else None,
        "tokens": sum(r["tokens"] for r in results),
        "model_calls": sum(r["model_calls"] for r in results),
        "fix_attempts": sum(r["fix_attempts"] for r in results),
        "drift": sum(r.get("drift", 0) for r in results),
    }


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def format_report(report: dict[str, Any]) -> str:
    lines = []
    for label, entry in report["labels"].items():
        summary = entry["summary"]
        lines.append(
            f"== {label}: score {_pct(summary['score'])} "
            f"({summary['criteria_passed']}/{summary['criteria_total']} criteria, "
            f"{summary['cases_passed']}/{summary['cases']} cases), "
            f"VERDICT lines {_pct(summary['verdict_line_rate'])}, "
            f"{summary['tokens']} tokens, {summary['model_calls']} model calls, "
            f"{summary['fix_attempts']} fix attempts"
            + (f", drift {summary['drift']}" if summary["drift"] else "")
        )
        for result in entry["results"]:
            lines.append(
                f"  {result['case']}: {result['passed']}/{result['total']} "
                f"status={result['status']} verdict-lines={result['verdict_lines']}/{result['gates']} "
                f"tokens={result['tokens']}{'~' if result['tokens_estimated'] else ''} "
                f"fix={result['fix_attempts']}"
                + (f" drift={result['drift']}" if result.get("drift") else "")
            )
            for criterion in result["criteria"]:
                if not criterion["passed"]:
                    lines.append(f"    FAIL {criterion['name']}: {criterion['detail']}")
            if result.get("error") and result["status"] != "completed":
                lines.append(f"    error: {str(result['error'])[:300]}")
        for case_id in entry.get("missing", []):
            lines.append(f"  {case_id}: no recording")
    return "\n".join(lines) if lines else "No recordings found."


def evaluate(
    cases: list[Case],
    recordings: Path,
    labels: list[str] | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Replay every (label, case) pair that has a recording."""
    recordings = Path(recordings)
    found = sorted(p.name for p in recordings.iterdir() if p.is_dir()) if recordings.is_dir() else []
    chosen = [label for label in found if not labels or label in labels]
    report: dict[str, Any] = {"labels": {}}
    for label in chosen:
        results, missing = [], []
        for case in cases:
            recording = recordings / label / f"{case.id}.jsonl"
            if recording.is_file():
                results.append(replay_case(case, recording, settings))
            else:
                missing.append(case.id)
        report["labels"][label] = {
            "summary": summarize(results),
            "results": results,
            "missing": missing,
        }
    return report


def main(argv: list[str] | None = None, prog: str = "python -m app.evals") -> int:
    parser = argparse.ArgumentParser(prog=prog, description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="folder of case files")
    parser.add_argument("--recordings", type=Path, default=DEFAULT_RECORDINGS, help="folder of labels")
    parser.add_argument("--label", action="append", help="only these labels (repeatable)")
    parser.add_argument("--case", action="append", help="only these case ids (repeatable)")
    parser.add_argument(
        "--record", metavar="LABEL",
        help="call the configured model(s) and save the answers as this label",
    )
    parser.add_argument(
        "--allow-mock", action="store_true", help="let --record use the mock provider"
    )
    parser.add_argument("--json", type=Path, help="also write the full report to this file")
    parser.add_argument(
        "--fail-under", type=float, metavar="SCORE",
        help="exit with status 1 if a label's score (0-1) is lower",
    )
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    if args.case:
        cases = [c for c in cases if c.id in set(args.case)]
    settings = Settings.from_env()

    if args.record:
        from .provider import build_provider

        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.record):
            parser.error("--record LABEL may use letters, digits, '.', '_' and '-'")
        if settings.mock and not args.allow_mock:
            parser.error(
                "no model is configured (mock mode); set AI_BASE_URL and AI_API_KEY, "
                "or pass --allow-mock to record the mock provider"
            )
        from . import routing
        from .agents import AGENT_BY_ID

        live = replace(settings, record_path=None, replay_path=None)
        results = []
        for case in cases:
            print(f"recording {case.id}...", file=sys.stderr, flush=True)
            target = args.recordings / args.record / f"{case.id}.jsonl"
            # AGENT_MODELS: agents routed to another model are recorded with it.
            roles = routing.build_roles(live, AGENT_BY_ID)
            results.append(
                record_case(case, build_provider(live), target, args.record, settings, role_providers=roles)
            )
        report = {"labels": {args.record: {"summary": summarize(results), "results": results, "missing": []}}}
    else:
        report = evaluate(cases, args.recordings, args.label, settings)

    print(format_report(report))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.fail_under is not None:
        for entry in report["labels"].values():
            value = entry["summary"]["score"]
            if value is not None and value < args.fail_under:
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
