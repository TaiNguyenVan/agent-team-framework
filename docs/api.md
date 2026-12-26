# API Documentation

Base URL mặc định:

```text
http://127.0.0.1:8765
```

API v0.1 chỉ nên dùng local. Chưa có authentication, nên server tự bảo vệ bằng các quy tắc sau (vi phạm thì trả `403`):

- Header `Host` phải là `127.0.0.1:<port>`, `localhost:<port>` hoặc `[::1]:<port>`. Điều này chặn DNS rebinding.
- Nếu có header `Origin`, nó phải là `http://` cộng với một trong các host trên. Trang web khác không gọi được API.
- Mọi `POST` phải có `Content-Type: application/json`. Form HTML hoặc `fetch` kiểu no-cors từ trang khác không gửi được kiểu này mà không qua CORS preflight, và server không bao giờ chấp nhận preflight.
- Body tối đa 1 MB.

Gọi API bằng `curl`/PowerShell trên cùng máy vẫn bình thường, miễn là gửi `Content-Type: application/json` khi `POST`.

## GET /health

Kiểm tra server và cấu hình an toàn để hiển thị. API không trả API key.

```http
GET /health
```

Response mẫu:

```json
{
  "status": "ok",
  "version": "0.1.0",
  "host": "127.0.0.1",
  "port": 8765,
  "provider_mode": "mock",
  "model": "deepseek-coder",
  "base_url_configured": false,
  "api_key_configured": false,
  "workspace": "workspace-demo",
  "max_run_tokens": 0,
  "max_tool_steps": 8,
  "max_fix_attempts": 3,
  "stream": true,
  "request_timeout_seconds": 180,
  "max_retries": 3,
  "stuck_after_seconds": 90
}
```

## GET /api/agents

Lấy cây primary agent/subagent.

```json
{
  "agents": [
    {
      "id": "po",
      "name": "Product Owner",
      "parent_id": null,
      "kind": "primary",
      "mission": "...",
      "responsibilities": ["User story"],
      "tools": [],
      "subagents": [
        {
          "id": "scrum-master",
          "name": "Scrum Master",
          "parent_id": "po",
          "kind": "subagent"
        }
      ]
    }
  ]
}
```

## GET /api/mcp

MCP server khai báo trong `AGENT_MCP_CONFIG` ([mcp.md](mcp.md)) và trạng thái của chúng. Server chỉ khởi động khi một agent cần tool của nó, nên lúc đầu `state` là `not_started`.

```json
{
  "servers": [
    {
      "name": "github",
      "transport": "stdio",
      "state": "running",
      "error": null,
      "agents": ["researcher", "analyzer"],
      "tools": [{"name": "mcp__github__search_code", "tool": "search_code", "needs_approval": false}]
    }
  ]
}
```

`state` là `not_started`, `running` hoặc `failed` (kèm `error`).

## GET /api/workflows

Liệt kê các workflow mà một run có thể dùng.

```json
{
  "workflows": [
    {
      "id": "code-review",
      "name": "Code review",
      "description": "Read-only review of a git change ...",
      "agents": ["analyzer", "researcher", "architect", "tech-lead", "qa"],
      "result_agent": "qa",
      "read_only": true,
      "requires_target": true,
      "parallel_groups": [],
      "fix_loop": null,
      "custom": false,
      "source": null
    }
  ]
}
```

Workflow có sẵn đứng trước, rồi tới workflow tự tạo từ `AGENT_WORKFLOWS` (`"custom": true`, `"source"` là tên file khai báo nó). Xem [Workflow tự tạo](workflows.md).

## POST /api/runs

Tạo và bắt đầu một run.

Request:

```json
{
  "task": "Thêm tính năng health check và viết test"
}
```

Trường tùy chọn:

- `workflow`: `feature` (mặc định), `bugfix`, `code-review`, `analysis`, `brainstorming`, hoặc `id` của một workflow tự tạo.
- `target`: git ref hoặc range, vd. `main...dev`, `HEAD~1..HEAD`. Bắt buộc với `code-review`; workspace phải là thư mục gốc của git repository.
- `prior`: phân tích, kế hoạch hoặc ghi chú bạn đã có (tối đa 50.000 ký tự). Mọi agent đều thấy nó trong mục `# Prior analysis or plan`; trong `analysis` và `brainstorming`, các bước được dặn kiểm chứng từng nhận định (CONFIRMED, REFUTED, UNVERIFIED kèm file:line) rồi mới làm tiếp, và báo cáo có thêm mục Prior analysis check / Changes from the prior plan.
- `continue_from`: id của một run đã có `result`. Kết quả đó thành phần việc có sẵn của run mới (đặt trước `prior` nếu có cả hai); run mới có `parent_run_id`.

```json
{
  "task": "Phân tích tiếp phần cache",
  "workflow": "analysis",
  "continue_from": "abc123",
  "prior": "Mình nghi cache không bao giờ bị xóa."
}
```

```json
{
  "task": "Review thay đổi workflow profile",
  "workflow": "code-review",
  "target": "main...dev"
}
```

Response `201`: run detail, gồm `id`, `status`, `workflow`, `target`, `events`, `approvals`, `agent_status`, `agents`. Agent không thuộc workflow có trạng thái `skipped`.

Lỗi `400` nếu `task` rỗng, `workflow` không tồn tại, workflow cần `target` mà `target` thiếu/không hợp lệ/workspace không phải git repository, `prior` không phải chuỗi hoặc quá dài, hoặc `continue_from` không tồn tại hay chưa có `result`.

PowerShell:

```powershell
$body = @{ task = "Thêm tính năng health check" } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8765/api/runs `
  -ContentType "application/json" `
  -Body $body
$run.id
```

## GET /api/runs

Liệt kê tối đa 50 run gần nhất.

```json
{
  "runs": [
    {
      "id": "abc123",
      "task": "...",
      "status": "completed",
      "result": "...",
      "error": null,
      "created_at": "2026-12-14T00:00:00+00:00",
      "updated_at": "2026-12-14T00:01:00+00:00"
    }
  ]
}
```

## GET /api/runs/{run_id}

Lấy chi tiết một run.

Các trường chính:

| Trường | Ý nghĩa |
|---|---|
| `id` | Mã run |
| `task` | Yêu cầu ban đầu |
| `status` | `queued`, `running`, `waiting_approval`, `completed`, `failed`, `cancelled`, `interrupted` (server dừng khi run đang chạy) |
| `result` | Output QA cuối cùng khi hoàn thành. Khi run dừng vì test/QA vẫn FAIL sau mọi lần sửa, đây là báo cáo của bước báo FAIL |
| `error` | Lỗi nếu run thất bại/bị hủy |
| `events` | Toàn bộ event theo thứ tự |
| `approvals` | Toàn bộ approval của run. `payload` là tham số của tool; với `run_command` có thêm `sandbox` (`docker` hoặc `host`) cho biết lệnh sẽ chạy ở đâu, với `write_file` có thêm `diff` (xem bên dưới). Lệnh bị danh sách lệnh chặn và đường dẫn ghi bị từ chối không tạo approval |
| `agent_status` | Trạng thái từng agent. Run không chạy trong process hiện tại thì suy ra từ checkpoint |
| `agents` | Cây agent để dashboard render |
| `token_usage` | Số token theo từng agent và tổng của run, xem bên dưới |
| `timing` | Thời gian gọi model và tool theo từng agent, tổng của run và các lần gọi chậm nhất, xem bên dưới |
| `token_speed` | Tốc độ sinh token (tokens/s) theo từng agent, từng model và cả run, xem bên dưới |
| `checkpoints` | Các bước đã xong: `step_index`, `agent_id`, `created_at` |
| `resumable` | `true` nếu run có thể Resume ngay. Run dừng vì vẫn FAIL sau mọi lần sửa thì không Resume được |
| `fix_loop` | Vòng sửa lỗi của workflow, hoặc `null` nếu workflow không có (ví dụ `code-review`), xem bên dưới |
| `resume_from` | Agent mà Resume sẽ chạy tiếp, hoặc `null` |
| `journal` | Khi run Resume được và bước dở có nhật ký: `step_index`, `agent_id`, `counts` (số mục theo loại, ví dụ `model_result`, `tool_result`). Không thì `null` |
| `snapshots` | Snapshot git của workspace: `step_index` (-1 là trước run), `agent_id`, `commit_sha`, `created_at` |
| `restore_point` | Snapshot mà `restore_workspace` sẽ khôi phục, hoặc `null` nếu không có |
| `activity` | Agent đang chạy đang làm gì và lần cuối có tín hiệu, xem bên dưới |
| `stuck_after_seconds` | Ngưỡng cảnh báo treo (`AGENT_STUCK_AFTER`) |

Trả `404` nếu không tìm thấy run.

### Model của từng agent

`models` là `provider:model` của từng agent trong workflow, ví dụ `{"po": "openai:deepseek-chat", "developer": "anthropic:claude-opus-5-6"}`, lấy từ event của run (`mock` ở mock mode, `replay` khi phát lại recording). Xem `AGENT_MODELS` trong [cấu hình](configuration.md).

### Token usage

`token_usage` có dạng:

```json
{
  "agents": {
    "developer": {
      "input_tokens": 1349,
      "output_tokens": 125,
      "total_tokens": 1474,
      "model_calls": 2,
      "estimated": false
    }
  },
  "total": {
    "input_tokens": 3380,
    "output_tokens": 297,
    "total_tokens": 3677,
    "model_calls": 6,
    "estimated": false
  }
}
```

- Số token lấy từ trường `usage` mà endpoint trả về (`prompt_tokens`/`completion_tokens`, hoặc `input_tokens`/`output_tokens`).
- Khi endpoint không trả `usage`, và luôn luôn ở mock mode, số token được ước tính khoảng 4 ký tự một token. Khi đó `estimated` là `true` và dashboard ghi "(ước tính)".
- `model_calls` là số lần gọi model của agent đó, kể cả các vòng tool call.
- Agent đã xong được tính từ event `AGENT_FINISHED`, nên tổng vẫn còn sau khi restart server. Agent đang chạy được cập nhật sau mỗi lần gọi model.
- `by_model` cộng token theo `provider:model` (xem `models`), để so chi phí khi mỗi vai trò dùng một model. Provider Anthropic tính cả token đọc và ghi cache vào `input_tokens`.

### Diff của write_file

Trước khi hỏi duyệt `write_file`, đường dẫn được kiểm tra (trong workspace, không vào `.git`, không phải thư mục). Đường dẫn bị từ chối thì trả lỗi cho agent và không tạo approval. Nếu hợp lệ, `payload.diff` so nội dung mới với file đang có:

```json
{
  "format": "unified",
  "new_file": false,
  "unchanged": false,
  "added": 1,
  "removed": 1,
  "truncated": false,
  "omitted_lines": 0,
  "note": null,
  "old_size": 391,
  "text": "--- a/app/greet.py\n+++ b/app/greet.py\n@@ -1,2 +1,2 @@\n-def greet():\n+def greet(name):\n     ..."
}
```

- `text` là unified diff, 3 dòng ngữ cảnh. File mới thì so với `/dev/null`, mọi dòng là dòng thêm.
- `added`/`removed` đếm trên toàn bộ diff. Diff dài hơn 400 dòng hoặc 40.000 ký tự bị cắt: `truncated` là `true`, `omitted_lines` là số dòng diff không hiện. Toàn bộ nội dung mới vẫn ở `payload.content`.
- `unchanged` là `true` khi nội dung mới giống hệt file hiện tại.
- `note` giải thích khi diff không hiện được nội dung cũ: file secret (nội dung cũ không bao giờ được đưa vào payload), file lớn hơn 2 MB, file nhị phân, file không phải UTF-8, hoặc đổi xuống dòng CRLF sang LF.

### Timing

`timing` có dạng:

```json
{
  "agents": {
    "developer": {
      "model_ms": 8200, "model_calls": 3, "retry_wait_ms": 2000,
      "tool_ms": 3100, "tool_calls": 2, "approval_wait_ms": 41000,
      "active_ms": 11300, "step_ms": 52600
    }
  },
  "total": {"model_ms": 15400, "model_calls": 9, "retry_wait_ms": 2000, "tool_ms": 3100, "tool_calls": 2, "approval_wait_ms": 41000, "active_ms": 18500},
  "slowest": [
    {"kind": "model", "agent_id": "developer", "turn": 1, "duration_ms": 5100, "attempts": 2, "first_data_ms": 900, "event_id": 41, "at": "2026-12-23T10:00:05+00:00"},
    {"kind": "tool", "agent_id": "developer", "tool": "run_command", "turn": 1, "duration_ms": 3000, "error": false, "event_id": 47, "at": "2026-12-23T10:00:48+00:00"}
  ]
}
```

- Mọi thời gian tính bằng mili giây, đo bằng đồng hồ monotonic.
- `model_ms` gồm cả các lần thử lại và thời gian chờ giữa chúng (`retry_wait_ms`). `first_data_ms` là thời gian từ lúc gửi lần thử cuối tới khi nhận dữ liệu đầu tiên, chỉ có khi provider báo dữ liệu đang tới (streaming).
- `tool_ms` không gồm thời gian chờ người duyệt; thời gian đó nằm ở `approval_wait_ms`. `active_ms` = `model_ms` + `tool_ms`.
- `step_ms` là thời gian thực của lần chạy cuối của bước, từ `AGENT_STARTED` tới `AGENT_FINISHED`, gồm cả chờ duyệt; `null` khi bước chưa xong.
- `slowest` có tối đa 10 lần gọi, lâu nhất trước.
- Tổng được tính từ event `MODEL_CALL_FINISHED`, `TOOL_CALL_FINISHED` và `TOOL_CALL_ERROR`, nên vẫn còn sau khi restart và tính cả thời gian đã chạy trước một lần Resume. Lần gọi được dùng lại từ nhật ký bước không tạo event mới, nên không bị tính hai lần.

### Tốc độ token

`token_speed` có dạng:

```json
{
  "agents": {
    "developer": {
      "output_tokens": 1840, "model_ms": 24500, "model_calls": 3,
      "tokens_per_second": 75.1, "streamed_calls": 3, "first_token_ms": 1900,
      "generation_tokens_per_second": 98.7, "estimated": false
    }
  },
  "by_model": {"openai:gpt-5.1": {"output_tokens": 5200, "model_ms": 70100, "model_calls": 9, "tokens_per_second": 74.2, "streamed_calls": 9, "first_token_ms": 2100, "generation_tokens_per_second": 95.3, "estimated": false}},
  "total": {"output_tokens": 5200, "model_ms": 70100, "model_calls": 9, "tokens_per_second": 74.2, "streamed_calls": 9, "first_token_ms": 2100, "generation_tokens_per_second": 95.3, "estimated": false}
}
```

- `tokens_per_second` = số token ra (`output_tokens`) / thời gian gọi model (`model_ms`). `model_ms` ở đây chỉ tính lần thử đã trả lời (`attempt_ms` của `MODEL_CALL_FINISHED`), không gồm các lần thử lỗi và thời gian chờ thử lại, nên khác `timing.model_ms`. Nó vẫn gồm thời gian model đọc prompt trước token đầu tiên.
- Khi lần gọi được stream, `first_token_ms` là thời gian trung bình tới token đầu tiên và `generation_tokens_per_second` = token ra / (thời gian gọi − thời gian tới token đầu): tốc độ viết câu trả lời. Không stream thì hai trường này là `null`. `streamed_calls` là số lần gọi có đo được.
- Tổng chia tổng token cho tổng thời gian, nên lần gọi dài nặng ký hơn lần gọi ngắn. Thời gian dưới 50 ms thì tốc độ là `null` vì quá ngắn để đo (mock mode trả lời gần như ngay).
- Endpoint không báo `usage` thì số token là ước tính (khoảng 4 ký tự một token) và tốc độ cũng vậy: `estimated` là `true`, dashboard hiện `~` và "(ước tính)".
- `by_model` theo `data.model` của từng lần gọi (`provider:model`).
- Tính từ event `MODEL_CALL_FINISHED`, nên vẫn còn sau khi restart và không tính hai lần lần gọi được dùng lại từ nhật ký bước. Event ghi trước khi có `attempt_ms` thì dùng `duration_ms − retry_wait_ms`, vẫn gồm thời gian của lần thử lỗi.

### Fix loop

Workflow `feature` và `bugfix` có vòng sửa lỗi. Các bước test và QA sau Developer (bước "gate") được yêu cầu kết thúc bằng dòng `VERDICT: PASS` hoặc `VERDICT: FAIL`. Không có dòng đó thì `NO-GO` ở cuối câu trả lời tính là FAIL, `GO` và `GO WITH RISKS` là PASS; không có gì cả thì tính là PASS như trước đây.

Khi một gate báo FAIL và còn lượt sửa (`AGENT_MAX_FIX_ATTEMPTS`, mặc định 3), run quay lại bước Developer: Developer nhận báo cáo lỗi và handoff cũ của mình, rồi mọi bước sau Developer chạy lại. Hết lượt mà vẫn FAIL thì run dừng với `status` `failed`, `RUN_ERROR` có `data.reason` là `verification_failed`.

```json
{
  "fixer": "developer",
  "gates": ["unit-test", "qa"],
  "max_attempts": 3,
  "attempts": [
    {"attempt": 1, "failed_agent": "unit-test", "report": "test_greet failed ... VERDICT: FAIL", "started_at": "2026-12-23T10:00:05+00:00"}
  ],
  "verdicts": {
    "unit-test": {"verdict": "pass", "fix_attempt": 1, "at": "2026-12-23T10:01:10+00:00"}
  },
  "failed": false
}
```

- `attempts` là các lần sửa, cũ trước; `report` chỉ có 600 ký tự đầu (bản đầy đủ tới 6.000 ký tự nằm trong event `FIX_ATTEMPT_STARTED`).
- `verdicts` là kết quả mới nhất của từng gate: `pass`, `fail` hoặc `null` (không có verdict); `fix_attempt` là lần sửa mà gate đó chạy sau (0 là lần đầu).
- `failed` là `true` khi run đã dừng vì hết lượt sửa.
- Token và thời gian của mọi lần chạy một bước đều được cộng vào `token_usage` và `timing`.

### Activity

`activity` chỉ có agent đang chạy:

```json
{
  "developer": {
    "phase": "model",
    "tool": null,
    "attempt": 1,
    "streaming": true,
    "received_chars": 1834,
    "phase_started_at": "2026-12-22T10:00:00+00:00",
    "phase_seconds": 42.5,
    "last_activity_at": "2026-12-22T10:00:41+00:00",
    "seconds_since_activity": 1.2,
    "retry_at": null,
    "stuck": false
  }
}
```

- `phase`: `model` (đang chờ hoặc đang nhận câu trả lời), `retry_wait` (gọi model lỗi, chờ thử lại lúc `retry_at`), `tool` (đang chạy `tool`), `approval` (chờ duyệt `tool`).
- `streaming`: `true` nếu câu trả lời đang được stream, `false` nếu endpoint không stream, `null` khi chưa nhận gì.
- `received_chars`: số ký tự đã nhận trong lần gọi này, gồm text trả lời, text suy nghĩ và tham số tool call.
- `stuck`: `true` khi `phase` là `model` và không nhận được dữ liệu nào trong `stuck_after_seconds` giây. Chờ duyệt hay chạy tool không bao giờ là `stuck`.

## GET /api/runs/{run_id}/events

Lấy event, có thể lọc từ một event ID:

```http
GET /api/runs/{run_id}/events?after_id=10
```

Response:

```json
{
  "events": [
    {
      "id": 11,
      "run_id": "abc123",
      "type": "AGENT_STARTED",
      "agent_id": "developer",
      "message": "Implement the smallest correct increment",
      "data": {"parent_id": null, "kind": "primary"},
      "created_at": "2026-12-14T00:00:00+00:00"
    }
  ]
}
```

## GET /api/runs/{run_id}/stream

Stream event bằng Server-Sent Events.

```http
GET /api/runs/{run_id}/stream
Accept: text/event-stream
```

Mỗi event có dạng:

```text
event: AGENT_STARTED
data: {"id":1,"type":"AGENT_STARTED","agent_id":"po"}
```

Stream kết thúc khi run ở trạng thái `completed`, `failed`, `cancelled` hoặc `interrupted` và đã gửi hết event. Sau khi Resume, mở stream mới để theo dõi tiếp.

## GET /api/runs/{run_id}/report

`result` của run (output của `result_agent`) dưới dạng báo cáo Markdown, có thêm phần đầu: workflow, task, run. Dùng cho mọi workflow, nhưng hữu ích nhất với `analysis` và `brainstorming`, vốn chỉ cho ra báo cáo. Dashboard có link "Tải báo cáo (.md)" tới đây.

```http
GET /api/runs/{run_id}/report
```

- `200`, `Content-Type: text/markdown; charset=utf-8`, `Content-Disposition: inline; filename="<workflow>-<run_id>.md"`.
- `404` khi không có run này, hoặc run chưa có `result` (còn đang chạy, bị cancel hoặc lỗi trước khi xong).

```markdown
# Analysis report

- Workflow: Analysis (`analysis`), read-only
- Run: `abc123`, completed, started 2026-12-23T00:00:00+00:00

## Task

Why does average() crash on an empty list?

---

## Summary
...
```

## GET /api/runs/{run_id}/test-cases.csv và .json

Bảng test case trong `result` của run, thường từ workflow `requirement-analysis` (xem `requirement-analysis.md`). Bảng được tìm dưới mục `Test cases` (hoặc `Ca kiểm thử`): một bảng Markdown có cột đầu `ID` và mọi dòng bắt đầu bằng mã như `TC-01`; không có mục đó thì lấy bảng đầu tiên như vậy. `\|` trong ô là dấu `|`; ô chỉ có code (`` `2*(3+4)` ``) bỏ dấu backtick.

```http
GET /api/runs/{run_id}/test-cases.csv
GET /api/runs/{run_id}/test-cases.json
```

- CSV: `200`, `Content-Type: text/csv; charset=utf-8`, `Content-Disposition: attachment; filename="test-cases-<run_id>.csv"`. UTF-8 có BOM để Excel đọc đúng tiếng Việt. Ô bắt đầu bằng `=`, `+`, `-` hoặc `@` (trừ ô chỉ có `-`) được thêm `'` ở đầu, để bảng tính không chạy nó như công thức.
- JSON: `200`, `{"columns": ["ID", "Use case", ...], "test_cases": [{"ID": "TC-01", "Use case": "UC-01", ...}]}`, giá trị giữ nguyên, không thêm `'`.
- `404` khi không có run này, hoặc `result` không có bảng test case.

```json
{
  "columns": ["ID", "Use case", "Requirement", "Question", "Type", "Preconditions", "Input / steps", "Expected result", "Priority"],
  "test_cases": [
    {"ID": "TC-01", "Use case": "UC-01", "Requirement": "R1", "Question": "-", "Type": "positive",
     "Preconditions": "", "Input / steps": "2*(3+4)", "Expected result": "14", "Priority": "high"}
  ]
}
```

Báo cáo Markdown (`/report`) có thêm dòng `- Test cases: N, also as CSV at ...` khi kết quả có bảng này.

## POST /api/runs/{run_id}/approve

Phê duyệt hoặc từ chối một tool action đang chờ.

Request:

```json
{
  "approval_id": "approval-id",
  "decision": "approved"
}
```

`decision` chỉ nhận:

- `approved`
- `rejected`

Response: approval đã quyết định. Trả `404` nếu approval không tồn tại, không thuộc run này, hoặc đã được quyết định trước đó; khi đó không có gì thay đổi.

### Câu hỏi của agent (`ask_user`)

Trong `analysis` và `brainstorming`, các bước khám phá (mọi bước trừ bước viết báo cáo) có tool `ask_user`. Agent dùng nó khi một điểm chưa rõ làm đổi kết quả mà task, phần việc có sẵn và workspace không trả lời được. Câu hỏi là một approval có `action` `ask_user` và `payload` `{"question": "...", "options": ["..."]}`; run ở trạng thái `waiting_approval` tới khi bạn trả lời.

- Trả lời: `decision` `approved` kèm `answer` (chuỗi không rỗng, tối đa 10.000 ký tự). Agent nhận `The user answered: <answer>`.
- Bỏ qua: `decision` `rejected`. Agent được bảo ghi một giả định rồi làm tiếp.
- `answer` với approval không phải `ask_user`, hoặc `approved` không có `answer`, trả `400`.

```json
{
  "approval_id": "approval-id",
  "decision": "approved",
  "answer": "Python 3.12"
}
```

Câu trả lời được lưu trong approval (`answer`) và trong data của event `APPROVAL_DECIDED`, nên Resume dùng lại mà không hỏi lại. Tối đa `AGENT_MAX_QUESTIONS` câu (mặc định 3) mỗi run; quá số đó tool trả lỗi và agent tự ghi giả định. Câu hỏi cũng hết hạn theo `AGENT_APPROVAL_TIMEOUT` như approval.

## POST /api/runs/{run_id}/cancel

Yêu cầu hủy run.

```json
{}
```

Việc hủy là cooperative: workflow kiểm tra cờ hủy giữa các stage/tool step và trong lúc chờ approval. Một HTTP request tới AI đang chờ response có thể cần tới timeout mới dừng hẳn.

## POST /api/runs/{run_id}/resume

Chạy tiếp một run `failed`, `cancelled` hoặc `interrupted` từ bước đầu tiên chưa xong.

```http
POST /api/runs/{run_id}/resume
Content-Type: application/json

{"restore_workspace": false}
```

| Trường | Bắt buộc | Ý nghĩa |
|---|---|---|
| `restore_workspace` | Không | `true` để khôi phục workspace về `restore_point` rồi chạy lại bước dở từ đầu. Mặc định `false` |

- Output của các bước đã xong được lấy từ checkpoint và gửi cho các agent sau như lần chạy đầu. Các bước này không gọi model lại và approval của chúng không bị hỏi lại.
- Bước chưa xong chạy tiếp từ nhật ký: câu trả lời model, kết quả tool và quyết định approval đã ghi được dùng lại (`STEP_REPLAY`, `TOOL_CALL_REPLAYED`, `APPROVAL_REUSED`). `run_command` đã duyệt mà chưa có kết quả thì được hỏi duyệt lại, payload có `resume_note`. Approval còn treo từ lần trước được chuyển sang `rejected` và hỏi lại.
- Với `restore_workspace: true`, trạng thái workspace hiện tại được snapshot trước rồi mới khôi phục, nên không mất gì (`WORKSPACE_RESTORED`, `data.before_restore`). `409` nếu run không có snapshot để khôi phục.
- Token đã dùng trước đó vẫn được tính vào `AGENT_MAX_RUN_TOKENS`. Run dừng vì chạm giới hạn này sẽ dừng lại ngay nếu Resume mà không tăng giới hạn.
- Có event `RUN_RESUMED` với `data.from_step`, `data.reused_agents`, `data.resume_count`, `data.auto` (tự Resume khi khởi động), `data.restored_workspace` và `data.journal` (số mục nhật ký theo loại).

- Run đang ở giữa một lần sửa thì chạy tiếp lần sửa đó, không tính thêm lần sửa mới.

Response `200`: run detail. `400` nếu `restore_workspace` không phải boolean. `404` nếu không có run. `409` nếu run đang chạy, đã `completed`, workflow của nó không còn, mọi bước đã xong, đã dừng vì vẫn FAIL sau mọi lần sửa, hoặc không khôi phục được workspace.

## GET /openapi.json

Trả OpenAPI 3.1 description của API.

## GET /docs

Trang liệt kê tài liệu Markdown local.

## GET /docs/{file}.md

Đọc một file tài liệu trong thư mục `docs/`, ví dụ:

```text
http://127.0.0.1:8765/docs/architecture.md
```

## Event types

| Type | Ý nghĩa |
|---|---|
| `RUN_STARTED` | Run bắt đầu. `data.models` là model (`provider:model`) của từng agent trong workflow |
| `RUN_FINISHED` | Run hoàn thành, `data.usage` chứa tổng token của run |
| `RUN_ERROR` | Run lỗi, `data.usage` chứa tổng token tới lúc lỗi. Khi run dừng vì chạm `AGENT_MAX_RUN_TOKENS`, `data.reason` là `token_limit` và `data.max_run_tokens` là giới hạn. Khi lỗi từ model, `data.reason` là `provider_error`, kèm `data.retryable` và `data.status` (mã HTTP nếu có). Khi test/QA vẫn FAIL sau mọi lần sửa, `data.reason` là `verification_failed`, kèm `data.failed_agent`, `data.fix_attempts`, `data.max_fix_attempts` |
| `FIX_ATTEMPT_STARTED` | Một gate báo FAIL, run quay lại Developer. `data.attempt`, `data.max_attempts`, `data.failed_agent`, `data.failed_step`, `data.from_step`, `data.report`, `data.previous_output` |
| `TOOL_CALLS_SKIPPED` | Lần gọi model cuối của bước (sau vòng tool thứ `AGENT_MAX_TOOL_STEPS`) vẫn gọi tool; các tool đó không chạy. `data.tools`, `data.max_tool_steps`, `data.turn` |
| `RUN_INTERRUPTED` | Server khởi động lại thấy run còn dở, chuyển nó sang `interrupted`. `data.previous_status`, `data.expired_approvals` |
| `RUN_RESUMED` | Run được Resume, xem `POST /api/runs/{run_id}/resume` |
| `AUTO_RESUME_SKIPPED` | `AGENT_AUTO_RESUME` bật nhưng run không được tự Resume. `data.reason` |
| `STEP_REPLAY` | Bước chạy tiếp từ nhật ký. `data.step_index`, `data.model_calls`, `data.tool_results` |
| `STEP_JOURNAL_DISCARDED` | Nhật ký của bước không khớp prompt hiện tại nên bị bỏ, bước chạy lại từ đầu |
| `TOOL_CALL_REPLAYED` | Kết quả tool đã ghi được dùng lại, tool không chạy lại. `data.tool`, `data.arguments`, `data.output` |
| `APPROVAL_REUSED` | Quyết định approval đã ghi được dùng lại. `data.approval_id`, `data.approved`, `data.action` |
| `WORKSPACE_SNAPSHOT_SKIPPED` | Không snapshot được vì workspace không phải git repo gốc hoặc thiếu git. `data.reason` |
| `WORKSPACE_SNAPSHOT_FAILED` | Một lần snapshot lỗi; run vẫn chạy. `data.step_index`, `data.error` |
| `SANDBOX_STARTED` | Container Docker của run được tạo (lệnh đầu tiên). `data.container`, `data.image`, `data.network`, `data.memory`, `data.cpus`, `data.pids` |
| `SANDBOX_UNAVAILABLE` | `AGENT_SANDBOX=docker` nhưng Docker không dùng được; lệnh chạy trên máy. `data.reason` |
| `SANDBOX_STOPPED` | Container bị xóa khi run kết thúc, hoặc khi một lệnh quá giờ (`data.reason` là `timeout`) |
| `WORKSPACE_RESTORED` | Workspace được khôi phục khi Resume. `data.commit`, `data.step_index`, `data.before_restore`, `data.restored`, `data.deleted` |
| `MODEL_CALL_RETRY` | Gọi model lỗi tạm thời, sẽ thử lại. `data.attempt`, `data.max_attempts`, `data.delay_seconds`, `data.error`, `data.status`, `data.retry_after` |
| `RUN_CANCEL_REQUESTED` | Người dùng yêu cầu hủy |
| `RUN_CANCELLED` | Run đã hủy, `data.usage` chứa tổng token tới lúc hủy |
| `MCP_SERVER_STARTED` | Một MCP server vừa khởi động. `data.server`, `data.transport`, `data.tools` |
| `MCP_SERVER_FAILED` | Một MCP server không khởi động được; bước chạy không có tool của nó. `data.server`, `data.error` |
| `PARALLEL_STARTED` | Các bước của một nhóm song song bắt đầu cùng lúc. `data.agents`, `data.steps` |
| `WORKSPACE_LOCK_WAIT` | Run chờ vì run khác đang dùng workspace. `data.holder` (`run_id`, `pid`, `host` của run đang giữ) |
| `WORKSPACE_LOCK_ACQUIRED` | Workspace đã rảnh, run bắt đầu |
| `AGENT_STARTED` | Agent bắt đầu stage. `data.fix_attempt` là lần sửa đang chạy (0 là lần đầu), `data.model` là `provider:model` agent dùng |
| `AGENT_FINISHED` | Agent hoàn thành, `data.output` chứa handoff, `data.usage` chứa token của agent, `data.timing` chứa thời gian của lần chạy này: `wall_ms`, `model_ms`, `model_calls`, `tool_ms`, `tool_calls`, `retry_wait_ms`, `approval_wait_ms`, `active_ms`, `replayed_model_calls`, `replayed_tool_calls`. `data.gate` (bước này có được hỏi VERDICT không), `data.verdict` (`pass`, `fail` hoặc `null`; chỉ gate mới có), `data.fix_attempt`, `data.tool_calls_skipped` |
| `MODEL_CALL_FINISHED` | Một lần gọi model xong. `data.turn`, `data.duration_ms`, `data.attempts`, `data.retry_wait_ms`, `data.attempt_ms` (thời gian của lần thử đã trả lời), `data.first_data_ms`, `data.streaming`, `data.tool_calls` (số tool call model yêu cầu), `data.usage`, `data.model`, `data.speed` (tốc độ của lần gọi này: `output_tokens`, `call_ms`, `tokens_per_second`, `first_token_ms`, `generation_tokens_per_second`, `estimated`) |
| `TOOL_CALL_STARTED` | Agent gọi tool |
| `TOOL_CALL_FINISHED` | Tool chạy xong. `data.duration_ms` (không gồm chờ duyệt), `data.approval_wait_ms` (`null` nếu tool không cần duyệt), `data.turn` |
| `TOOL_CALL_ERROR` | Tool lỗi. Cùng các trường thời gian như `TOOL_CALL_FINISHED` |
| `APPROVAL_REQUESTED` | Chờ người dùng phê duyệt |
| `APPROVAL_DECIDED` | Đã approve/reject |
| `APPROVAL_TIMEOUT` | Approval hết thời gian chờ |

## Lỗi

Lỗi API dùng JSON:

```json
{
  "error": "run not found"
}
```

Mã trạng thái:

- `400`: request không hợp lệ hoặc body quá 1 MB
- `403`: request không đến từ local hoặc từ dashboard (Host/Origin sai, `POST` không phải JSON)
- `404`: không tìm thấy run/approval/document/route
- `409`: run không Resume được ở trạng thái hiện tại
- `500`: lỗi nội bộ
