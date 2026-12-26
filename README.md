# Agile Agent Team Framework

**English** · [Tiếng Việt](README.vi.md)

[![Tests](https://github.com/TaiNguyenVan/agent-team-framework/actions/workflows/tests.yml/badge.svg)](https://github.com/TaiNguyenVan/agent-team-framework/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Version **0.2.0**: a small agile team of AI agents that works through a task on your own machine, with a dashboard and a human approval step for every action with side effects.

It is meant to run right away, to be easy to read, and to grow step by step. Everything is plain Python with no third-party packages.

## Features

- A team of 14 role agents:
  - Product Owner + Scrum Master / Requirement Analyst
  - Architect + Tech Lead
  - Developer + Researcher / Analyzer / Investigator
  - Tester + Unit Test / Integration Test / System Test
  - QA
- Six workflows: `feature`, `bugfix`, `code-review` (read-only review of a git change such as `main...dev`), `analysis` (read-only root-cause analysis with fix ideas), `brainstorming` (read-only planning: feature ideas, technology, architecture, side effects) and `requirement-analysis` (read-only: a customer requirement into clarifying questions, use cases and system test cases, also as CSV)
- A minimal dashboard to start runs, follow each agent, read events and outputs, and approve tools
- A local HTTP API with Server-Sent Events and an OpenAPI description
- Mock mode, to run every workflow without calling a model
- An OpenAI-compatible provider (`/v1/chat/completions`) and an Anthropic (Claude) provider
- A model and provider per role (`AGENT_MODELS`), for example a cheap model for the Product Owner and a strong one for the Developer
- Tools from MCP servers, declared in a JSON file, with no code changes
- Researcher, Analyzer and Investigator run at the same time, and so do the three test steps; a workspace lock keeps two runs from overwriting each other's files
- A fix loop: when a test or QA step reports `VERDICT: FAIL`, the work goes back to the Developer
- Tools to list, read, search and write files and to run commands inside one workspace; writes and commands wait for approval
- Read-only git tools (`git_diff`, `git_log`, `git_show`) for reviews
- SQLite (WAL, durable writes) for runs, events, approvals, a checkpoint after each step and a journal of the step in progress
- Retries with backoff for temporary model errors; failed, cancelled or interrupted runs can be resumed from the middle of a step without calling the model again, rerunning tools or asking for approvals already given
- Git snapshots of the workspace after each step (when the workspace is a git repository), so a resume can restore a clean state; optional automatic resume at startup
- Streaming and a heartbeat: the dashboard shows when data last arrived and warns when an agent may be stuck
- Token counts, timing and tokens per second per agent, per model and per run
- A quality eval on recorded model answers that runs in CI

> This is **version 0.2**, not a finished product. See [Limits](#limits).

## Requirements

- Python 3.11 or later
- No third-party packages
- Windows, macOS or Linux

On Windows, if `python` is missing or points to Python 2, use `py -3` instead of `python` below.

## Install

With pip (it installs nothing else):

```bash
pip install git+https://github.com/TaiNguyenVan/agent-team-framework.git@v0.2.0
agent-team --version
agent-team serve --mock --workspace ./my-project
```

`agent-team` starts the dashboard (`agent-team serve`) or the eval (`agent-team eval`); `python -m agent_team` does the same. Installed with pip, the package is named `agent_team`.

Or run it straight from the source, with nothing to install:

```bash
git clone https://github.com/TaiNguyenVan/agent-team-framework.git
cd agent-team-framework
python main.py
```

## Quick start in mock mode

Mock mode calls no model. Use it to try the workflows, the dashboard and approvals.

```powershell
# Windows PowerShell
$env:AGENT_MOCK = "1"
python main.py
```

```bash
# macOS / Linux
AGENT_MOCK=1 python3 main.py
```

Open `http://127.0.0.1:8765/`, type a request, pick a workflow and press **Run agent team**. When the Developer wants to write its demo file, the dashboard shows an approval card with a diff against the current file. Press **Approve** and the workflow goes on.

Run from the repository root (or pass `--workspace` and `--db` to `agent-team serve`): the default workspace (`workspace-demo`) and database (`data/agent-team.db`) are relative paths.

## Using a model

### An OpenAI-compatible endpoint

Set the base URL, model and key in the environment. Never put the key in code, in git or in the dashboard.

```powershell
# Windows PowerShell
$env:AI_BASE_URL = "https://your-endpoint.example.com/v1"
$env:AI_MODEL = "your-model-id"
$secureKey = Read-Host "AI API key" -AsSecureString
$env:AI_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password
python main.py
```

```bash
# macOS / Linux
export AI_BASE_URL="https://your-endpoint.example.com/v1"
export AI_MODEL="your-model-id"
read -rs AI_API_KEY && export AI_API_KEY
python3 main.py
```

The base URL usually ends in `/v1`; the provider adds `/chat/completions` (a pasted `.../v1/chat/completions` is trimmed). Use `https://` where you can: the key and the prompts, including workspace code, go over the network.

**Google Gemini** works through its OpenAI-compatible endpoint: set `AI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai` (no `/v1`), `AI_API_KEY` to a Gemini API key and `AI_MODEL` to a Gemini model id. Gemini returns a thought signature with each tool call (`extra_content.google.thought_signature`) and refuses the next call with HTTP 400 ("missing a thought_signature") if it is not sent back; the provider keeps these fields exactly as received, streamed or not and across a resume, and sends them back.

### Claude (Anthropic)

```bash
export AI_PROVIDER=anthropic
export ANTHROPIC_API_KEY=...        # from the Claude Console
python3 main.py
```

The default model is `claude-opus-5-6` (`ANTHROPIC_MODEL`), with `ANTHROPIC_EFFORT=medium`. See [docs/configuration.md](docs/configuration.md) for the other `ANTHROPIC_*` settings.

### A model per role

```bash
export AGENT_MODELS="po=deepseek-chat,scrum-master=deepseek-chat,developer=anthropic:claude-opus-5-6"
```

Each entry is `agent=model` (default provider) or `agent=provider:model`; `*=...` sets every agent not listed. Providers are `openai`, `anthropic`, `mock`, or a name of your own configured with `AGENT_PROVIDER_<NAME>_KIND`, `_BASE_URL` and `_API_KEY` (for example a local Ollama for cheap roles). The dashboard shows each agent's model and the tokens per model.

## Tools from MCP servers

Point `AGENT_MCP_CONFIG` at a JSON `mcpServers` file (the shape many MCP clients use) and the agents it names get those servers' tools, over stdio or Streamable HTTP:

```json
{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"},
      "agents": ["researcher", "analyzer"],
      "read_only": ["search_code", "get_file_contents"]
    }
  }
}
```

Every MCP tool waits for approval unless you list it under `read_only`. See [docs/mcp.md](docs/mcp.md).

## Workflows

| Workflow | Agents | Result |
|---|---|---|
| `feature` (default) | The whole team, Product Owner to QA; Researcher, Analyzer and Investigator run at the same time, and so do the three test steps | QA's go/no-go |
| `bugfix` | Investigator → Analyzer → Developer → Unit Test → QA | Root cause, fix and regression test |
| `code-review` | Analyzer → Researcher → Architect → Tech Lead → QA | Findings by severity and a review verdict |
| `analysis` | Analyzer → Researcher → Investigator → Architect → Tech Lead | An analysis report: evidence, ranked root-cause hypotheses and fix ideas; nothing is fixed |
| `brainstorming` | Product Owner → (Researcher, Analyzer, Investigator at the same time) → Architect → Tech Lead | A planning report: feature ideas, technology and architecture options, side effects and risks, a phased plan |
| `requirement-analysis` | Requirement Analyst → (Analyzer, Investigator at the same time) → QA → System Test | For a customer requirement written in plain text: testable requirement statements, clarifying questions with options and a proposed default, use cases, and test cases with concrete inputs and expected results (`GET /api/runs/{id}/test-cases.csv` or `.json`). See [docs/requirement-analysis.md](docs/requirement-analysis.md) |

`code-review`, `analysis`, `brainstorming` and `requirement-analysis` are read-only: their steps get no tool that writes files or runs commands, and a call to one is refused without asking you, whatever the model asks for. The result is a Markdown report, shown on the dashboard and downloadable from `GET /api/runs/{id}/report`.

In `analysis` and `brainstorming` an agent can ask you a question when something unclear would change its result (`ask_user`, at most `AGENT_MAX_QUESTIONS`, default 3, per run): the run waits, the question shows on the dashboard, and you answer or skip it (the agent then states an assumption). If you already have an analysis or plan, paste it into "Phân tích hoặc kế hoạch có sẵn" (API: `prior`), or press "Chạy tiếp từ kết quả này" on an earlier run (API: `continue_from`): the steps check each claim (CONFIRMED, REFUTED or UNVERIFIED, with file:line) before building on it.

`code-review` needs a git `target` (such as `main...dev`) in a workspace that is the root of a git repository. Two runs that write never run at the same time on one workspace: the second waits (`queued`) until the first is done.

### Your own workflows

Declare workflows in a `.json` or `.toml` file (or a folder of them) and point `AGENT_WORKFLOWS` at it, or start with `agent-team serve --workflows PATH`. Each step names one of the 14 agents, a title, optional instructions and the tools it may use; steps with the same `group` run at the same time, and `fix_loop`, `ask_user`, `read_only` and `requires_target` work as in the built-in workflows:

```json
{
  "id": "security-review",
  "name": "Security review",
  "read_only": true,
  "steps": [
    {"agent": "analyzer", "title": "Map entry points", "tools": ["list_files", "read_file", "search_text", "ask_user"]},
    {"agent": "investigator", "title": "Find weaknesses", "group": "look"},
    {"agent": "researcher", "title": "Check dependencies", "group": "look"},
    {"agent": "qa", "title": "Findings and verdict"}
  ]
}
```

Custom workflows show on the dashboard and in `GET /api/workflows`, and run on the same engine, so approvals, the command policy and the read-only guard still apply: a file can only pick among the built-in agents and tools. `agent-team workflows PATH` checks a file and lists every workflow; a file with a problem stops the server from starting and lists each problem. See [examples/workflows](examples/workflows) and [docs/workflows.md](docs/workflows.md).

## Quality eval

`agent-team eval` (or `python -m app.evals`) replays recorded model answers for a few sample tasks with criteria, and reports a score per label (model or prompt version), how often the test and QA steps wrote a `VERDICT:` line, tokens and fix attempts. `--record <label>` records a new label against the configured model. The committed recordings come from the mock provider. See [docs/evals.md](docs/evals.md).

## Tests

```bash
python -m unittest discover -s tests -v
```

GitHub Actions runs the tests on Ubuntu and Windows with Python 3.11 and 3.12 for every push and pull request to `main`, runs the eval on the committed recordings, and checks `pip install .` and the `agent-team` command. CI always uses mock mode and needs no secrets.

## API

```bash
curl http://127.0.0.1:8765/health
curl -X POST http://127.0.0.1:8765/api/runs \
  -H "Content-Type: application/json" \
  -d '{"task": "Add a health check and test it", "workflow": "feature"}'
```

The full API (runs, events, SSE stream, approvals, cancel, resume, MCP status) is in [docs/api.md](docs/api.md), and a running server serves `http://127.0.0.1:8765/openapi.json` and `http://127.0.0.1:8765/docs`.

## Security

- The API has no authentication, so the server only listens on a loopback address and refuses requests whose `Host` or `Origin` is not local, and POST requests that are not JSON. Do not expose it to a network.
- Agents read and write only inside `AGENT_WORKSPACE`; symlinks out of it and paths inside `.git/` are refused.
- `write_file`, `run_command` and MCP tools not listed as read-only always wait for approval. `run_command` runs only allowed programs (test, build and package tools; no shells, `curl` or `git push`) inside the workspace. `AGENT_SANDBOX=docker` runs each run's commands in a container that sees only the workspace, with no network and no secrets.
- Agents cannot read secret files such as `.env`, `*.pem`, `*.key`, `id_rsa`, `.ssh/` or `.aws/`; they are also left out of listings, searches and git diffs. Commands and MCP servers do not get environment variables that look like secrets.
- API keys are read from the environment only and never written to the database, the event log or the dashboard.

Details: [docs/security.md](docs/security.md).

## Documentation

The documentation is in Vietnamese:

- [Architecture](docs/architecture.md)
- [The agile agent team](docs/agent-team.md)
- [API](docs/api.md)
- [Code guide and extending](docs/code-guide.md)
- [Configuration](docs/configuration.md) (every environment variable)
- [Quality eval](docs/evals.md)
- [MCP servers](docs/mcp.md)
- [Custom workflows](docs/workflows.md)
- [Requirement analysis](docs/requirement-analysis.md)
- [Security](docs/security.md)
- [Roadmap](docs/roadmap.md)
- [Changelog](CHANGELOG.md)

## Limits

- Only the parallel groups defined in the workflows run at the same time. You pick the workflow; it is not chosen from the request.
- MCP support covers tools only (no resources or prompts) and no OAuth; skills are not supported yet.
- The Anthropic provider and per-role models are tested with fake HTTP responses, not against real endpoints in CI; the bundled eval only has recordings of the mock provider.
- The dashboard polls for events (the API also has SSE). Streamed model text is not shown, only the number of characters received.
- Context between agents is simple: no long-term memory or retrieval.

## License

Released under the [MIT](LICENSE) license.
