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
  "max_run_tokens": 0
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
      "requires_target": true
    }
  ]
}
```

## POST /api/runs

Tạo và bắt đầu một run.

Request:

```json
{
  "task": "Thêm tính năng health check và viết test"
}
```

Trường tùy chọn:

- `workflow`: `feature` (mặc định), `bugfix` hoặc `code-review`.
- `target`: git ref hoặc range, vd. `main...dev`, `HEAD~1..HEAD`. Bắt buộc với `code-review`; workspace phải là thư mục gốc của git repository.

```json
{
  "task": "Review thay đổi workflow profile",
  "workflow": "code-review",
  "target": "main...dev"
}
```

Response `201`: run detail, gồm `id`, `status`, `workflow`, `target`, `events`, `approvals`, `agent_status`, `agents`. Agent không thuộc workflow có trạng thái `skipped`.

Lỗi `400` nếu `task` rỗng, `workflow` không tồn tại, hoặc workflow cần `target` mà `target` thiếu/không hợp lệ/workspace không phải git repository.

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
| `status` | `queued`, `running`, `waiting_approval`, `completed`, `failed`, `cancelled` |
| `result` | Output QA cuối cùng khi hoàn thành |
| `error` | Lỗi nếu run thất bại/bị hủy |
| `events` | Toàn bộ event theo thứ tự |
| `approvals` | Toàn bộ approval của run |
| `agent_status` | Trạng thái từng agent trong bộ nhớ |
| `agents` | Cây agent để dashboard render |
| `token_usage` | Số token theo từng agent và tổng của run, xem bên dưới |

Trả `404` nếu không tìm thấy run.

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

Stream kết thúc khi run ở trạng thái `completed`, `failed` hoặc `cancelled` và đã gửi hết event.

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

## POST /api/runs/{run_id}/cancel

Yêu cầu hủy run.

```json
{}
```

Việc hủy là cooperative: workflow kiểm tra cờ hủy giữa các stage/tool step và trong lúc chờ approval. Một HTTP request tới AI đang chờ response có thể cần tới timeout mới dừng hẳn.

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
| `RUN_STARTED` | Run bắt đầu |
| `RUN_FINISHED` | Run hoàn thành, `data.usage` chứa tổng token của run |
| `RUN_ERROR` | Run lỗi, `data.usage` chứa tổng token tới lúc lỗi. Khi run dừng vì chạm `AGENT_MAX_RUN_TOKENS`, `data.reason` là `token_limit` và `data.max_run_tokens` là giới hạn |
| `RUN_CANCEL_REQUESTED` | Người dùng yêu cầu hủy |
| `RUN_CANCELLED` | Run đã hủy, `data.usage` chứa tổng token tới lúc hủy |
| `AGENT_STARTED` | Agent bắt đầu stage |
| `AGENT_FINISHED` | Agent hoàn thành, `data.output` chứa handoff, `data.usage` chứa token của agent |
| `TOOL_CALL_STARTED` | Agent gọi tool |
| `TOOL_CALL_FINISHED` | Tool chạy xong |
| `TOOL_CALL_ERROR` | Tool lỗi |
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
- `500`: lỗi nội bộ
