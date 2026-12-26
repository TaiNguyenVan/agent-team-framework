OPENAPI = {
    "openapi": "3.1.0",
    "info": {
        "title": "Agile Agent Team API",
        "version": "0.1.0",
        "description": "Local API for running an agile agent team, observing events, and approving side-effect tools.",
    },
    "servers": [{"url": "http://127.0.0.1:8765"}],
    "paths": {
        "/health": {
            "get": {
                "summary": "Health and safe runtime settings, including max_run_tokens, max_tool_steps, max_fix_attempts, stream, retries and the stuck threshold",
                "responses": {"200": {"description": "Service is running"}},
            }
        },
        "/api/agents": {
            "get": {
                "summary": "List primary agents and subagents",
                "responses": {"200": {"description": "Agent tree"}},
            }
        },
        "/api/mcp": {
            "get": {
                "summary": "List MCP servers from AGENT_MCP_CONFIG with their state and tools",
                "responses": {"200": {"description": "MCP servers"}},
            }
        },
        "/api/workflows": {
            "get": {
                "summary": "List workflows a run can use: built-in (feature, bugfix, code-review, analysis, brainstorming), then custom ones from AGENT_WORKFLOWS (custom: true)",
                "responses": {"200": {"description": "Workflow list"}},
            }
        },
        "/api/runs": {
            "get": {
                "summary": "List recent runs",
                "responses": {"200": {"description": "Run list"}},
            },
            "post": {
                "summary": "Create and start a run",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["task"],
                                "properties": {
                                    "task": {"type": "string"},
                                    "workflow": {
                                        "type": "string",
                                        "enum": ["feature", "bugfix", "code-review", "analysis", "brainstorming", "requirement-analysis"],
                                        "default": "feature",
                                    },
                                    "target": {
                                        "type": "string",
                                        "description": "Git ref or range to review, e.g. main...dev. "
                                        "Required by code-review.",
                                    },
                                    "prior": {
                                        "type": "string",
                                        "description": "Earlier analysis or plan to start from (at most "
                                        "50,000 characters). Every agent sees it; analysis and "
                                        "brainstorming check each claim first.",
                                    },
                                    "continue_from": {
                                        "type": "string",
                                        "description": "Id of a run with a result to continue: its "
                                        "result becomes the prior work (with prior added after it).",
                                    },
                                },
                            },
                            "example": {
                                "task": "Review the workflow profile change",
                                "workflow": "code-review",
                                "target": "main...dev",
                            },
                        }
                    },
                },
                "responses": {
                    "201": {"description": "Run created"},
                    "400": {"description": "Empty task, unknown workflow, or missing/invalid target"},
                },
            },
        },
        "/api/runs/{run_id}": {
            "get": {
                "summary": "Get run detail, events, approvals, agent status, token usage, "
                "timing, tokens per second, checkpoints, resumability, fix loop attempts and live agent activity",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "responses": {
                    "200": {"description": "Run detail"},
                    "404": {"description": "Run not found"},
                },
            }
        },
        "/api/runs/{run_id}/events": {
            "get": {
                "summary": "List run events",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}},
                    {"name": "after_id", "in": "query", "required": False, "schema": {"type": "integer", "default": 0}},
                ],
                "responses": {"200": {"description": "Event list"}},
            }
        },
        "/api/runs/{run_id}/report": {
            "get": {
                "summary": "The run's result as a Markdown report (for example the analysis "
                "or brainstorming report), with the workflow, task and run on top",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "responses": {
                    "200": {"description": "Markdown report", "content": {"text/markdown": {}}},
                    "404": {"description": "Run not found, or it has no result yet"},
                },
            }
        },
        "/api/runs/{run_id}/test-cases.csv": {
            "get": {
                "summary": "The test case table of the run's result (requirement-analysis) as CSV: "
                "UTF-8 with a byte order mark, cells a spreadsheet would run as a formula prefixed with '",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "responses": {
                    "200": {"description": "CSV, one row per test case", "content": {"text/csv": {}}},
                    "404": {"description": "Run not found, or its result has no test case table"},
                },
            }
        },
        "/api/runs/{run_id}/test-cases.json": {
            "get": {
                "summary": "The test case table of the run's result (requirement-analysis) as JSON",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "responses": {
                    "200": {
                        "description": "Columns and one object per test case",
                        "content": {"application/json": {"schema": {
                            "type": "object",
                            "properties": {
                                "columns": {"type": "array", "items": {"type": "string"}},
                                "test_cases": {"type": "array", "items": {
                                    "type": "object", "additionalProperties": {"type": "string"}}},
                            },
                        }}},
                    },
                    "404": {"description": "Run not found, or its result has no test case table"},
                },
            }
        },
        "/api/runs/{run_id}/stream": {
            "get": {
                "summary": "Stream run events as Server-Sent Events",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "responses": {"200": {"description": "SSE event stream"}},
            }
        },
        "/api/runs/{run_id}/approve": {
            "post": {
                "summary": "Approve or reject a pending tool action, or answer or skip an "
                "agent's ask_user question",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["approval_id", "decision"],
                                "properties": {
                                    "approval_id": {"type": "string"},
                                    "decision": {"type": "string", "enum": ["approved", "rejected"]},
                                    "answer": {
                                        "type": "string",
                                        "description": "The answer to an ask_user question, required "
                                        "with approved; rejected skips the question.",
                                    },
                                },
                            }
                        }
                    },
                },
                "responses": {
                    "200": {"description": "Approval decided"},
                    "400": {"description": "Bad decision, or a missing or misplaced answer"},
                },
            }
        },
        "/api/runs/{run_id}/resume": {
            "post": {
                "summary": "Resume a failed, cancelled or interrupted run from its first unfinished step",
                "description": "Outputs and approvals of finished steps are reused. The unfinished step "
                "continues from its journal: recorded model answers, tool results and approvals are "
                "reused; an approved run_command without a recorded result is asked again. With "
                "restore_workspace the workspace is restored to its git snapshot from before the "
                "unfinished step, which then starts over.",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "requestBody": {
                    "required": False,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {"restore_workspace": {"type": "boolean", "default": False}},
                            }
                        }
                    },
                },
                "responses": {
                    "200": {"description": "Run resumed; run detail"},
                    "400": {"description": "restore_workspace is not a boolean"},
                    "404": {"description": "Run not found"},
                    "409": {"description": "Run is in progress, completed, has nothing left to run, "
                            "or its workspace cannot be restored"},
                },
            }
        },
        "/api/runs/{run_id}/cancel": {
            "post": {
                "summary": "Request run cancellation",
                "parameters": [
                    {"name": "run_id", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "responses": {"200": {"description": "Cancellation requested"}},
            }
        },
    },
}
