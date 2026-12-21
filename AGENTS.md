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

Known failure on Windows: `test_mock_workflow_completes_after_approval` errors with `WinError 32` during temp directory cleanup. `Store` uses `with self._connect() as conn`, which commits but does not close the SQLite connection, so `test.db` stays locked.

## Configuration

Settings come only from environment variables (`app/config.py`); `.env` files are not loaded, and `.env.example` is just a reference. Mock mode is the default unless both `COMPANY_AI_BASE_URL` and `COMPANY_AI_API_KEY` are set (`AI_*` equivalents also work); `AGENT_MOCK` overrides either way. The base URL should normally end in `/v1`; the provider appends `/chat/completions`.

## Architecture

`server.py` (HTTP) → `WorkflowManager` in `workflow.py` → provider, `ToolExecutor` and `Store`.

- **Run lifecycle:** `POST /api/runs` starts one daemon thread per run, which walks `WORKFLOW` in `agents.py` in order. Each agent receives the task plus every earlier agent's final output, truncated to 6,000 characters each. The output of `qa` becomes the run's `result`, so `qa` must stay in the pipeline.
- **Team vs. pipeline:** `AGENTS` (with `parent_id`) defines the tree shown in the dashboard; `WORKFLOW` defines what actually runs. Parents do not invoke their subagents. Adding an agent to the pipeline means editing both, and `test_team_structure` asserts the exact tree and agent count.
- **Tool loop:** `_run_agent` calls the provider until it returns no `tool_calls` or `max_tool_steps` is reached. Tool exceptions are returned to the model as text rather than failing the run; provider errors fail the run.
- **Approvals:** for tools in `APPROVAL_REQUIRED`, `ToolExecutor.execute` calls back into `WorkflowManager._request_approval`, which blocks the run thread on a `threading.Event` until the HTTP approve endpoint sets it, the run is cancelled, or the approval times out.
- **State:** runs, events and approvals are in SQLite, but agent statuses, cancel flags and approval waiters exist only in memory. Runs in progress are not recovered after a server restart.
- **Events:** the workflow reports progress through `store.add_event`. The dashboard polls; `/api/runs/{id}/stream` serves the same events over SSE. Event type names are deliberately close to AG-UI for a future adapter, so keep them stable.

## Extending

- **Provider:** implement `chat(messages, tools) -> ChatResult` and select it in `build_provider`. Messages and `tool_calls` use the OpenAI format internally; translate other APIs inside the provider so `workflow.py` stays unchanged.
- **Tool:** add a schema to `TOOL_SCHEMAS` and a `_tool_<name>` method whose parameters match it, add it to `APPROVAL_REQUIRED` if it has side effects, then grant it per agent in `agents.py`. Resolve all paths through `_resolve()`, which enforces the workspace boundary.
- **Prompts:** build them with `_prompt()`. `MockProvider` identifies the agent from the `[agent:<id>]` tag it adds.
- **Endpoint:** routes are matched by hand in `server.py`; update `app/openapi.py` and `docs/api.md` to match.

## Constraints

- The API has no authentication, so keep it bound to `127.0.0.1`.
- `run_command` runs in the workspace directory but is not otherwise sandboxed; approval is its only safeguard. It uses `shell=False`.
- Planned Company and Home profiles must never fall back to each other automatically (`docs/roadmap.md`).
