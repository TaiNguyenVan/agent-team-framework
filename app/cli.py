"""The ``agent-team`` command (installed with pip) and ``python -m agent_team``.

    agent-team                      start the dashboard (same as "serve")
    agent-team serve --workspace ../my-project --port 8765 --mock
    agent-team eval --label my-model
    agent-team workflows [PATH]     check custom workflow files and list all workflows
    agent-team --version

Settings still come from environment variables (docs/configuration.md);
the options of ``serve`` only set the most common ones for this start.
"""
from __future__ import annotations

import argparse
import os
import sys

from . import __version__


def _serve(args: argparse.Namespace) -> int:
    for option, name in (
        ("host", "AGENT_HOST"),
        ("port", "AGENT_PORT"),
        ("workspace", "AGENT_WORKSPACE"),
        ("db", "AGENT_DB"),
        ("mcp_config", "AGENT_MCP_CONFIG"),
        ("workflows", "AGENT_WORKFLOWS"),
    ):
        value = getattr(args, option)
        if value is not None:
            os.environ[name] = str(value)
    if args.mock:
        os.environ["AGENT_MOCK"] = "1"
    from .server import serve

    try:
        serve()
    except ValueError as exc:  # a setting the server cannot start with
        print(f"agent-team: {exc}", file=sys.stderr)
        return 2
    return 0


def _workflows(args: argparse.Namespace) -> int:
    """Check custom workflow files without starting the server."""
    from .custom_workflows import all_workflows, describe

    path = args.path or os.getenv("AGENT_WORKFLOWS") or None
    try:
        workflows = all_workflows(path)
    except ValueError as exc:
        print(f"agent-team: {exc}", file=sys.stderr)
        return 2
    print(describe(workflows.values()))
    custom = sum(1 for w in workflows.values() if w.source)
    print(f"\n{len(workflows)} workflows ({custom} custom" + (f", from {path}" if path else "") + ").")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="agent-team",
        description="Local AI agent team with a dashboard and approval-gated tools.",
    )
    parser.add_argument("--version", action="version", version=f"agent-team-framework {__version__}")
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help="start the dashboard and API (default)")
    serve.add_argument("--host", help="loopback address to listen on (AGENT_HOST)")
    serve.add_argument("--port", type=int, help="port (AGENT_PORT, default 8765)")
    serve.add_argument("--workspace", help="folder the agents may read and write (AGENT_WORKSPACE)")
    serve.add_argument("--db", help="SQLite file for runs and events (AGENT_DB)")
    serve.add_argument("--mcp-config", help="JSON file of MCP servers (AGENT_MCP_CONFIG)")
    serve.add_argument(
        "--workflows", help="custom workflow file (.json/.toml) or folder of them (AGENT_WORKFLOWS)"
    )
    serve.add_argument("--mock", action="store_true", help="use the mock provider (AGENT_MOCK=1)")
    commands.add_parser(
        "eval", help="score sample tasks on recorded model answers (see docs/evals.md)", add_help=False
    )
    workflows = commands.add_parser(
        "workflows", help="check custom workflow files and list every workflow (docs/workflows.md)"
    )
    workflows.add_argument(
        "path", nargs="?", help="file or folder to check (default: AGENT_WORKFLOWS)"
    )
    if argv and argv[0] == "eval":
        from .evals import main as eval_main

        return eval_main(argv[1:], prog="agent-team eval")
    args = parser.parse_args(argv)
    if args.command in (None, "serve"):
        if args.command is None:
            args = serve.parse_args([])
        return _serve(args)
    if args.command == "workflows":
        return _workflows(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
