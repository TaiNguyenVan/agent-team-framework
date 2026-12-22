# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

v0.1 skeleton of a local "agile team" of 13 AI agents that work through a task in sequence, with a dashboard and human approval for side effects. Python 3.11+, standard library only: no dependencies, build step, or linter config. README and `docs/` are written in Vietnamese; code, comments and prompts are in English.

## Commands

On this machine `python` resolves to Python 2.7, which cannot run this code. Use `py -3` (3.12) wherever the docs say `python`.

```powershell
# Run in mock mode (no AI calls); dashboard at http://127.0.0.1:8765/
$env:AGENT_MOCK = "1"; py -3 main.py

# All tests
py -3 -m unittest discover -s tests -v

# Single test
py -3 -m unittest tests.test_framework.ToolTests.test_path_traversal_is_blocked
```

Run from the repo root: the default workspace (`workspace-demo`) and database (`data/agent-team.db`) are relative to the current directory.

## Configuration

Settings come only from environment variables (`app/config.py`); `.env` files are not loaded, and `.env.example` is just a reference. Mock mode is the default unless both `COMPANY_AI_BASE_URL` and `COMPANY_AI_API_KEY` are set (`AI_*` equivalents also work); `AGENT_MOCK` overrides either way. The base URL should normally end in `/v1`; the provider appends `/chat/completions`.

## Architecture

`server.py` (HTTP) → `WorkflowManager` in `workflow.py` → provider, `ToolExecutor` and `Store`.

- **Run lifecycle:** `POST /api/runs` takes a `workflow` (`feature` by default, `bugfix`, `code-review`) and an optional git `target`, then starts one daemon thread per run, which walks that workflow's `steps` in order. Each agent receives the task, workflow, target, its step's instructions, and every earlier agent's final output, truncated to 6,000 characters each. The output of the workflow's `result_agent` becomes the run's `result`.
- **Team vs. workflows:** `AGENTS` (with `parent_id`) in `agents.py` defines the tree shown in the dashboard; `WORKFLOWS` in `workflows.py` defines what actually runs. Agents outside the chosen workflow show as `skipped`. Parents do not invoke their subagents. `test_team_structure` asserts the exact tree and agent count; `test_workflows_are_consistent` checks every step's agent and tool exists.
- **Tool grants:** a step's tools come from `effective_tools()`: the step's `tools` override, else the agent's own; `read_only` workflows drop everything in `APPROVAL_REQUIRED`. `_run_agent` refuses any tool call not granted to the current step.
- **Tool loop:** `_run_agent` calls the provider until it returns no `tool_calls` or `max_tool_steps` is reached. Tool exceptions are returned to the model as text rather than failing the run; provider errors fail the run.
- **Approvals:** for tools in `APPROVAL_REQUIRED`, `ToolExecutor.execute` calls back into `WorkflowManager._request_approval`, which blocks the run thread on a `threading.Event` until the HTTP approve endpoint sets it, the run is cancelled, or the approval times out.
- **State:** runs, events and approvals are in SQLite, but agent statuses, cancel flags and approval waiters exist only in memory. Runs in progress are not recovered after a server restart.
- **Token usage:** after every model call `_run_agent` records the endpoint's reported `usage` (`ChatResult.usage`), or, when there is none (always in mock mode), an estimate of about 4 characters per token marked `estimated`. Per-agent totals go into `AGENT_FINISHED` `data.usage`, the run total into `RUN_FINISHED`/`RUN_ERROR`/`RUN_CANCELLED`, and `get_run_detail` returns `token_usage`, built by `app/usage.py` from those events plus in-memory counts for the agent still running.
- **Token limit:** `AGENT_MAX_RUN_TOKENS` (`Settings.max_run_tokens`, 0 = no limit) is checked by `_check_token_limit` after every model call. Reaching it raises `TokenLimitExceeded`: the requested tool calls are not run, the agent shows `stopped`, and the run fails with a `RUN_ERROR` whose `data.reason` is `token_limit`.
- **Events:** the workflow reports progress through `store.add_event`. The dashboard polls; `/api/runs/{id}/stream` serves the same events over SSE. Event type names are deliberately close to AG-UI for a future adapter, so keep them stable.

## Extending

- **Provider:** implement `chat(messages, tools) -> ChatResult` and select it in `build_provider`. Messages and `tool_calls` use the OpenAI format internally; translate other APIs inside the provider so `workflow.py` stays unchanged.
- **Tool:** add a schema to `TOOL_SCHEMAS` and a `_tool_<name>` method whose parameters match it, add it to `APPROVAL_REQUIRED` if it has side effects, then grant it per agent in `agents.py` or per step in `workflows.py`. Resolve all paths through `_resolve()`, which enforces the workspace boundary.
- **Workflow:** add a `WorkflowDefinition` to `WORKFLOWS` in `workflows.py`; its `result_agent` must be one of its steps. The dashboard and `GET /api/workflows` pick it up automatically.
- **Git tools** (`git_diff`, `git_log`, `git_show`) are read-only and need no approval. They validate refs with `is_valid_git_target` (no leading `-`), pass paths after `--`, disable external diff/textconv/fsmonitor, and refuse to run unless the workspace is the repository root, so git cannot read a parent repository outside the workspace.
- **Prompts:** build them with `_prompt()`. `MockProvider` identifies the agent from the `[agent:<id>]` tag it adds.
- **Endpoint:** routes are matched by hand in `server.py`; update `app/openapi.py` and `docs/api.md` to match.

## Constraints

- The API has no authentication. `serve()` refuses non-loopback `AGENT_HOST`, and `request_rejection()` in `server.py` returns 403 unless `Host` is local, `Origin` (if present) is local, and every POST is `application/json`; this blocks cross-site requests and DNS rebinding. Keep these checks when adding endpoints, and send `Content-Type: application/json` in tests and scripts.
- File tools skip or refuse symlinks that resolve outside the workspace (`_inside_workspace`, `_resolve`); `write_file` refuses paths under `.git/` (case-insensitive).
- Secret files (`is_secret_path`: `.env`, `.env.*` except templates, `*.pem`, `*.key`, SSH keys, `.ssh/`, `.aws/` and similar, case-insensitive, also through symlinks) are refused by `read_file` and left out of `list_files`, `search_text`, `git_diff` and `git_show` (via `GIT_SECRET_EXCLUDES` pathspecs). New tools that read files must check `_is_secret` too.
- `IGNORED_DIRS` are matched against the path inside the workspace only (`_walk_files`), so a workspace under a folder named `build`, `dist` or `venv` still works.
- `Store.decide_approval(run_id, approval_id, decision)` only changes a pending approval of that run; otherwise it returns None and changes nothing.
- `run_command` runs in the workspace directory but is not otherwise sandboxed; approval is its only safeguard. It uses `shell=False`, splits the command with `split_command` (Windows `CommandLineToArgvW` rules on Windows, `shlex` elsewhere), finds the program with `shutil.which` (so `npm.cmd` works on Windows), and passes `command_env()`, which drops variables that look like secrets (`is_secret_env_name`).
- Planned Company and Home profiles must never fall back to each other automatically (`docs/roadmap.md`).
