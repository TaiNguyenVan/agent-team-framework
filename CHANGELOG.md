# Changelog

## Unreleased

### Added

- A new dashboard look: a status bar with progress, tokens, tokens/s, time and what waits for you; agent cards grouped by team with a status badge and a working indicator; a right panel with tabs for approvals (opens by itself when something waits), a timeline of when each agent ran and waited for approval, events filtered by agent, text or errors, and the result; tokens per agent as bars; a light and a dark theme (remembered in the browser). The page is now plain files in `app/static/` (`dashboard.html`, `dashboard.css`, `dashboard.js`) served at `/` and `/static/`, still with no build step or library.
- `analysis` workflow: a read-only analysis of a bug or behavior that reports evidence, ranked root-cause hypotheses and fix ideas, without fixing anything.
- `brainstorming` workflow: read-only planning help with feature ideas, technology and architecture options, side effects, risks and a phased plan.
- Read-only workflows refuse every tool that needs approval in `ToolExecutor` too, before asking.
- The run's result as a Markdown report: on the dashboard and at `GET /api/runs/{id}/report`.
- `ask_user`: in `analysis` and `brainstorming` an agent can ask you a question when something unclear would change its result; the run waits until you answer or skip it on the dashboard (`AGENT_MAX_QUESTIONS`, default 3 per run). Answers survive a restart and are reused on resume.
- Custom workflows: declare your own workflows in `.json` or `.toml` files (`AGENT_WORKFLOWS`, or `agent-team serve --workflows PATH`), with the agent, title, instructions and tools of each step, parallel groups, a fix loop, `ask_user`, `read_only` and `requires_target`. They run on the same engine, so approvals, the command policy and the read-only guard still apply. Files are checked when the server starts, with every problem listed; `agent-team workflows PATH` checks them without starting it. Examples in `examples/workflows`, docs in `docs/workflows.md`.
- Tokens per second on the dashboard: per agent, per model and for the run, with time to first token and generation speed for streamed calls; marked as estimated when the endpoint reports no token counts. `GET /api/runs/{id}` returns `token_speed`.
- Start a run from earlier work: `prior` (an analysis or plan you paste) or `continue_from` (a finished run's result). The analysis and brainstorming steps check each claim (CONFIRMED, REFUTED, UNVERIFIED) before building on it.

### Fixed

- Google Gemini through its OpenAI-compatible endpoint: tool use no longer fails with HTTP 400 "missing a thought_signature". The OpenAI provider keeps `extra_content` (Gemini's thought signature) on tool calls and messages exactly as received, streamed or not, journals it for resume and sends it back.
- `eval --record` now uses `AGENT_MODELS`: agents routed to another model are recorded with that model, not the default one.
- `AGENT_MCP_CONFIG`, eval case files and recordings saved with a UTF-8 byte order mark (as Windows PowerShell 5.1 writes them) load; a UTF-16 file gets a clear error.

## 0.2.0 (2026-12-23)

Packaging and the first release with a version tag.

### Added

- A new dashboard look: a status bar with progress, tokens, tokens/s, time and what waits for you; agent cards grouped by team with a status badge and a working indicator; a right panel with tabs for approvals (opens by itself when something waits), a timeline of when each agent ran and waited for approval, events filtered by agent, text or errors, and the result; tokens per agent as bars; a light and a dark theme (remembered in the browser). The page is now plain files in `app/static/` (`dashboard.html`, `dashboard.css`, `dashboard.js`) served at `/` and `/static/`, still with no build step or library.
- `pip install` support (`pyproject.toml`): the code installs as the package `agent_team`, with the `agent-team` command (`serve`, `eval`) and `python -m agent_team`. No runtime dependencies. (#16)
- English README; the Vietnamese one is `README.vi.md`. (#16)
- Independent steps run at the same time (Researcher, Analyzer, Investigator; the three test steps), and a lock per workspace so two runs never write the same files at once. (#15)
- MCP client: tools from MCP servers declared in `AGENT_MCP_CONFIG`, over stdio or Streamable HTTP, with approval for every tool not listed as read-only. (#14)
- A model and provider per role (`AGENT_MODELS`), and an Anthropic (Claude) provider. (#13)
- Quality eval: record real model answers, replay them and score sample tasks, including how often test and QA steps write a `VERDICT:` line. (#12)
- Fix loop: a test or QA step that reports `VERDICT: FAIL` sends the work back to the Developer; the last tool round no longer loses its results. (#11)
- A diff on the `write_file` approval card, and timing of every model call, tool call and step. (#10)
- Command policy for `run_command` and an optional Docker sandbox. (#9)
- Resume in the middle of a step: step journal, safe replay, git snapshots of the workspace, optional automatic resume. (#8)
- Retries for model calls, resume from the failed step, streaming and stuck-agent warnings. (#7)
- Token usage per agent and per run. (#5)

### Fixed

- Review findings: ignored folders checked against the absolute path, Windows command splitting, secret files readable by tools, environment secrets passed to commands; a per-run token limit. (#6)

## 0.1.0

The first skeleton: 13 agents, the `feature`, `bugfix` and `code-review` workflows, mock and OpenAI-compatible providers, approval-gated tools, SQLite, the HTTP API and the dashboard. (#1-#4)
