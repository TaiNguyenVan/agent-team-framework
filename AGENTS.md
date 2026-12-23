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
- **Tool loop:** `_run_agent` calls the provider until it returns no `tool_calls` or `max_tool_steps` is reached. Tool exceptions are returned to the model as text rather than failing the run; provider errors fail the run once retries (below) are used up.
- **Approvals:** for tools in `APPROVAL_REQUIRED`, `ToolExecutor.execute` calls back into `WorkflowManager._request_approval`, which blocks the run thread on a `threading.Event` until the HTTP approve endpoint sets it, the run is cancelled, or the approval times out.
- **State:** runs, events, approvals, checkpoints, the step journal and snapshot ids are in SQLite (WAL mode, `synchronous=FULL` on every connection, so a committed write survives a crash or power cut); agent statuses, cancel flags, approval waiters and heartbeat activity exist only in memory. For a run not active in this process, `get_run_detail` derives `agent_status` from checkpoints.
- **Retry:** `_chat()` wraps every model call. It retries a `ProviderError` whose `retryable` is true (network errors, timeouts, a stream cut off, HTTP 408/429/5xx except 501/505) up to `max_retries` times, waiting `retry_delay()` from `app/retry.py` (exponential backoff with jitter, or the server's `Retry-After`; over 600 s it gives up). Each retry adds a `MODEL_CALL_RETRY` event; the wait uses the cancel flag, so Cancel ends it at once. Retry lives in the workflow, not the provider, so any provider gets it by raising `ProviderError(retryable=True)`.
- **Checkpoints and resume:** after each finished step `_run_workflow` saves output, usage and that step's approval ids to `checkpoints`; `save_checkpoint` deletes the step's journal in the same transaction. `resume_run(run_id, restore_workspace=False)` (`POST /api/runs/{id}/resume`, body `{"restore_workspace": bool}`) accepts `failed`, `cancelled` or `interrupted` runs not active in this process, reuses the unbroken prefix of checkpoints that matches the workflow's steps, deletes journals of other steps, rejects leftover pending approvals, seeds `_agent_usage` from events (minus the journaled agent, whose replay re-adds its calls) so the token limit covers the whole run, adds `RUN_RESUMED`, and starts at the first unfinished step. `RunNotResumable` maps to HTTP 409. `RUN_STARTED` is only added on the first start.
- **Step journal:** `_run_agent` appends to `step_journal` as things happen: `step_started` (fingerprint of the first two messages and granted tools), `model_result` per model call (`turn`, content, tool_calls, usage), then per tool call `tool_started`, `approval_requested`, `approval_decided` (only for a user decision, not a cancel or timeout) and `tool_result`. When the step's journal has entries, `StepReplay` reads it back: recorded turns are not sent to the model, recorded tool results are reused (`TOOL_CALL_REPLAYED`), a recorded decision without a result reruns the tool with that decision (`APPROVAL_REUSED`), except tools in `REPLAY_UNSAFE_TOOLS` (`run_command`), which are asked again with `payload.resume_note`. A journal whose `step_started` agent or fingerprint differs is discarded (`STEP_JOURNAL_DISCARDED`). An approval cancelled while waiting raises `InterruptedError` from the approval callback, so no `tool_result` is recorded for it. Keep the journal write before the effect it describes, and keep `turn` numbering stable, or replay will mismatch.
- **Workspace snapshots:** `app/snapshots.py` (`AGENT_SNAPSHOTS`, on by default) commits the workspace with a temporary `GIT_INDEX_FILE` onto `refs/agent-team/runs/<run_id>` before the first step (`step_index` -1) and after each step, recorded in `snapshots`. Secret files are left out (`GIT_SECRET_INCLUDES`/`GIT_SECRET_EXCLUDES`); `.gitignore` is respected; the user's branch, index and files are never touched. Not a git root or no git: `WORKSPACE_SNAPSHOT_SKIPPED`; a failure is `WORKSPACE_SNAPSHOT_FAILED` and never fails the run. `restore_workspace` needs the snapshot of `start_index - 1`, snapshots the current state first (`before_restore`), restores changed/deleted files and deletes added ones, drops the journal, and the step starts over.
- **Auto-resume:** `WorkflowManager.interrupted_on_start` lists the runs marked interrupted at startup; with `AGENT_AUTO_RESUME=1`, `serve()` calls `resume_interrupted_runs()`, which skips a run already auto-resumed `AGENT_AUTO_RESUME_MAX` times (`AUTO_RESUME_SKIPPED`) and never restores the workspace.
- **Restart:** `WorkflowManager.__init__` marks runs left `queued`/`running`/`waiting_approval` as `interrupted` (`RUN_INTERRUPTED`) and rejects their pending approvals, so only one server may use a database file.
- **Streaming and heartbeat:** `OpenAICompatibleProvider` streams by default (`AGENT_STREAM`) and assembles SSE chunks, including `tool_calls` split across chunks, into one `ChatResult`. The socket timeout applies per read, so `AGENT_REQUEST_TIMEOUT` is an idle timeout while streaming. HTTP 400/404/405/415/422/501 on a streamed call triggers one call without streaming, and streaming stays off for that provider once that succeeds. Providers may accept `on_activity(chars, streaming)` (checked with `inspect`, so old providers still work); it updates `_activity`, and `get_run_detail()["activity"]` reports phase (`model`, `retry_wait`, `tool`, `approval`), seconds since last data and `stuck` (only in phase `model`, after `stuck_after_seconds`).
- **Token usage:** after every model call `_run_agent` records the endpoint's reported `usage` (`ChatResult.usage`), or, when there is none (always in mock mode), an estimate of about 4 characters per token marked `estimated`. Per-agent totals go into `AGENT_FINISHED` `data.usage`, the run total into `RUN_FINISHED`/`RUN_ERROR`/`RUN_CANCELLED`/`RUN_INTERRUPTED`, and `get_run_detail` returns `token_usage`, built by `app/usage.py` from those events plus in-memory counts for the agent still running.
- **Token limit:** `AGENT_MAX_RUN_TOKENS` (`Settings.max_run_tokens`, 0 = no limit) is checked by `_check_token_limit` after every model call. Reaching it raises `TokenLimitExceeded`: the requested tool calls are not run, the agent shows `stopped`, and the run fails with a `RUN_ERROR` whose `data.reason` is `token_limit`.
- **Events:** the workflow reports progress through `store.add_event`. The dashboard polls; `/api/runs/{id}/stream` serves the same events over SSE. Event type names are deliberately close to AG-UI for a future adapter, so keep them stable.

## Extending

- **Provider:** implement `chat(messages, tools, on_activity=None) -> ChatResult` (`on_activity` optional) and select it in `build_provider`. Raise `ProviderError(retryable=True, status=..., retry_after=...)` for temporary failures so the workflow retries them. Messages and `tool_calls` use the OpenAI format internally; translate other APIs inside the provider so `workflow.py` stays unchanged.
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
- `run_command` is checked by `CommandPolicy` (`app/sandbox.py`) in `ToolExecutor.execute` before approval is asked, so a refused command never reaches the user: program allowlist/denylist (`AGENT_COMMAND_ALLOW`/`AGENT_COMMAND_DENY`, `+` adds to the defaults, `*` allows any non-denied program; names normalized by `program_name`), refused git options (`-c`, `-C`, `--git-dir`...), a program with a folder must be inside the workspace, no argument may point into `.git`, and on the host no argument may point outside the workspace (a text check only). The approval payload gets `sandbox` (`docker` or `host`).
- **Docker sandbox:** with `AGENT_SANDBOX=docker`, `WorkflowManager._run_sandbox` gives each run one `RunSandbox`. Its first `prepare()` (from the policy check, before approval) checks Docker and runs a container (`--network none` unless `AGENT_SANDBOX_NETWORK`, non-root `--user`, memory/cpus/pids limits, `--cap-drop ALL`, `no-new-privileges`, only the workspace bind-mounted at `/workspace`, `.git` read-only, secret paths from `find_secret_paths` covered by an empty file or tmpfs, no server env). Commands run with `docker exec`; a timeout removes the container and the next command starts a new one. `_run_workflow`'s `finally` removes it. Docker unusable: `SANDBOX_UNAVAILABLE` and host execution, or a `ToolError` with `AGENT_SANDBOX_REQUIRE=1`. Containers carry `agent-team.db=<hash of the database path>`; `WorkflowManager.__init__` removes this database's leftovers. Tests pass a fake `docker_runner` and patch `app.sandbox._which`; `RealDockerTests` runs only with `AGENT_TEST_DOCKER=1`.
- On the host, `run_command` runs in the workspace directory; approval stays its main safeguard. It uses `shell=False`, splits the command with `split_command` (Windows `CommandLineToArgvW` rules on Windows, `shlex` elsewhere), finds the program with `shutil.which` (so `npm.cmd` works on Windows), and passes `command_env()`, which drops variables that look like secrets (`is_secret_env_name`).
- Planned Company and Home profiles must never fall back to each other automatically (`docs/roadmap.md`).
