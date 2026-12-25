# Giải thích code và cách mở rộng

## 1. Điểm bắt đầu

`main.py` chỉ gọi `app.server.serve()`.

```python
from app.server import serve

if __name__ == "__main__":
    serve()
```

`serve()` đọc cấu hình, tạo `WorkflowManager`, rồi mở HTTP server.

## 2. Bản đồ module

| File | Trách nhiệm | Khi nào sửa |
|---|---|---|
| `app/config.py` | Đọc biến môi trường, mock/company mode | Thêm profile, model, timeout, workspace |
| `app/agents.py` | Định nghĩa agent, prompt, tool quyền, workflow | Thêm/sửa vai trò hoặc thứ tự stage |
| `app/provider.py` | Gọi AI, streaming, phân loại lỗi có thử lại được không | Thêm Claude, gateway đặc biệt |
| `app/retry.py` | Lỗi nào thử lại, chờ bao lâu (backoff, `Retry-After`) | Đổi chính sách retry |
| `app/tools.py` | Tool file/shell và sandbox | Thêm MCP/tool mới, diff/patch |
| `app/sandbox.py` | Danh sách lệnh cho `run_command` và Docker sandbox | Đổi danh sách mặc định, thêm kiểu sandbox |
| `app/store.py` | SQLite (WAL) runs/events/approvals/checkpoints, nhật ký bước, snapshot | Thêm memory, cost, session, profile |
| `app/workflow.py` | Điều phối team, approval, cancel, retry, checkpoint, nhật ký bước và Resume giữa bước, heartbeat | Song song hóa, vòng lặp sửa lỗi |
| `app/snapshots.py` | Snapshot và khôi phục workspace bằng git, không đụng branch/index | Diff giữa các bước trên dashboard |
| `app/server.py` | HTTP routes, SSE, docs | Thêm endpoint/auth |
| `app/dashboard.py`, `app/static/` | Dashboard: HTML, CSS và JavaScript thuần (không build, không thư viện, chạy offline); `server.py` phục vụ trang ở `/` và đúng các file trong `STATIC_FILES` ở `/static/<tên>` | Thêm biểu đồ, thông báo trình duyệt, adapter AG-UI |
| `app/openapi.py` | Mô tả API | Cập nhật khi thêm endpoint |

## 3. Luồng code khi tạo run

1. `server.py` nhận `POST /api/runs`.
2. `WorkflowManager.create_run()` kiểm tra `workflow`/`target`, tạo record trong SQLite và đánh dấu agent không thuộc workflow là `skipped`.
3. Một background thread chạy `_run_workflow()`.
4. `_run_workflow()` duyệt `steps` của workflow đã chọn trong `app/workflows.py`.
5. `_run_agent()` tạo prompt từ system prompt của agent, task, workflow, target, hướng dẫn của bước và output trước đó. Tool của bước lấy từ `effective_tools()`.
6. Provider trả text hoặc `tool_calls`.
7. Nếu có tool call, `ToolExecutor` kiểm tra quyền/sandbox/approval rồi chạy tool.
8. Tool result được gửi lại cho model.
9. Output cuối của agent được lưu thành event `AGENT_FINISHED` và checkpoint của bước.
10. Output của `result_agent` của workflow (hiện đều là QA) thành `result` của run.

## 4. Thêm hoặc sửa agent

Sửa `app/agents.py`.

Ví dụ thêm subagent cho QA:

```python
AgentDefinition(
    id="security-qa",
    name="Security QA",
    parent_id="qa",
    kind="subagent",
    mission="Review security risks before release.",
    responsibilities=("Threat review", "Secret handling", "Permission checks"),
    system_prompt=_prompt(
        "security-qa",
        "Security QA",
        "Review security risks and report findings by severity.",
    ),
    tools=("list_files", "read_file", "search_text"),
)
```

Sau đó thêm một bước vào workflow nào cần agent này trong `app/workflows.py`:

```python
WorkflowStep("security-qa", "Review security risks", "Focus on ...", REVIEW_TOOLS),
```

Đặt trước `qa` nếu QA cần tổng hợp kết quả của Security QA.

## 4b. Thêm workflow mới

Thêm một `WorkflowDefinition` trong `app/workflows.py` và đưa vào `WORKFLOWS`:

- `steps`: các `WorkflowStep(agent_id, title, instructions, tools)`; `tools=None` dùng tool của agent.
- `result_agent`: agent có output thành `result` của run; phải nằm trong `steps`.
- `read_only=True` nếu workflow không được ghi file/chạy lệnh.
- `requires_target=True` nếu workflow cần một git ref/range.

Dashboard và `GET /api/workflows` tự hiện workflow mới; `test_workflows_are_consistent` kiểm tra agent và tool đều tồn tại.

Không muốn sửa code thì khai báo workflow trong file và đặt `AGENT_WORKFLOWS`: xem [Workflow tự tạo](workflows.md). `app/custom_workflows.py` đọc file, kiểm tra và tạo cùng `WorkflowDefinition` (có `source` là tên file); `WorkflowManager.workflows` gộp workflow có sẵn và workflow tự tạo, `create_run`, `resume_run`, `/api/workflows` và báo cáo đều đọc từ đó.

## 5. Thêm provider mới

Provider cần một method:

```python
def chat(self, messages, tools=None, on_activity=None) -> ChatResult:
    ...
```

`on_activity(chars, streaming)` là tùy chọn: gọi nó mỗi khi nhận được dữ liệu để dashboard biết agent vẫn đang làm việc. Provider không có tham số này vẫn chạy được, chỉ không có heartbeat. Khi lỗi, raise `ProviderError(..., retryable=True)` cho lỗi tạm thời để workflow tự thử lại; lỗi khác để `retryable=False`.

`ChatResult` gồm:

- `content`: text model trả về
- `tool_calls`: danh sách tool call theo dạng OpenAI, hoặc `None`
- `raw`: response gốc nếu cần debug
- `usage`: token endpoint báo, hoặc `None` để workflow ước tính
- `extra`: trường riêng của provider cần giữ trên message assistant và gửi lại ở lần gọi sau trong cùng bước (ví dụ khối thinking của Claude). Workflow ghi nó vào nhật ký bước để Resume gửi lại đúng lịch sử. Provider khác phải bỏ qua các trường lạ trên message, như `OpenAICompatibleProvider` làm bằng `_openai_message`.

Dịch format riêng của API ngay trong provider (xem `app/anthropic_provider.py`) để `workflow.py` không phải đổi. Cho người dùng chọn provider mới trong `AGENT_MODELS` bằng cách thêm một `kind` trong `app/routing.py` (`build`).

## 6. Thêm tool mới

Trong `app/tools.py`:

1. Thêm schema vào `TOOL_SCHEMAS`.
2. Thêm method `_tool_<name>()`.
3. Nếu tool có tác dụng phụ, thêm tên vào `APPROVAL_REQUIRED`.
4. Cấp tool cho agent phù hợp trong `app/agents.py`.
5. Viết test cho sandbox/approval/lỗi.

Ví dụ tool chỉ đọc không cần approval. Tool ghi file, chạy lệnh, gọi mạng, gửi message, tạo ticket hoặc thay đổi hệ thống ngoài đều nên cần approval ở giai đoạn đầu.

## 7. Nối MCP

Thêm MCP server không cần sửa code: xem [mcp.md](mcp.md). Trong code, `app/mcp.py` có `McpManager` (khởi động server khi cần, liệt kê và gọi tool), `StdioClient` và `HttpClient`. `_run_agent` thêm tool MCP của agent vào tool của bước; `ToolExecutor` gọi `_execute_mcp` cho tên bắt đầu bằng `mcp__`, hỏi duyệt nếu tool không nằm trong `read_only`.

Không cấp mọi MCP tool cho mọi agent: dùng `agents` và `tools` trong file cấu hình, vì context sẽ phình và model dễ chọn sai tool.

## 8. Nối skill

Skill nên được nạp theo vai trò/stage:

- PO: product discovery, acceptance criteria.
- Architect: architecture review, threat modeling.
- Developer: coding standards của project.
- Tester/QA: test strategy, bug report.

Không nạp toàn bộ skill vào mọi prompt. Chỉ nạp skill liên quan để tiết kiệm context.

## 9. Song song hóa workflow

Đặt cùng `group` cho các bước liền nhau và độc lập trong `workflows.py` để chúng chạy cùng lúc, ví dụ `WorkflowStep("researcher", "...", group="discovery")`. Chỉ nhóm các bước không cần output của nhau, vì trong nhóm chúng không thấy output của nhau. Xem [Chạy song song](architecture.md#chạy-song-song).

Code: `_run_workflow` đi theo từng "unit" (một bước, hoặc cả nhóm: `WorkflowDefinition.unit_end`); `_run_group` chạy các bước trong thread riêng qua `_run_step`. Store dùng khóa nên an toàn giữa các thread; trạng thái theo bước (`_step_approvals`) có khóa `(run_id, step_index)`.

## 10. Thêm vòng lặp sửa lỗi

Luồng tương lai:

```text
Developer → Tester/QA
   ↑            |
   └── fail ────┘
```

Cần có:

- Điều kiện pass/fail có cấu trúc.
- Giới hạn số vòng, ví dụ tối đa 3.
- Lưu defect và bằng chứng qua từng vòng.
- Dừng khi cùng một lỗi lặp lại không tiến triển.

## 11. Test

Đo chất lượng model và prompt bằng eval: xem [evals.md](evals.md). Thêm một task mẫu là thêm một file vào `evals/cases/`, rồi ghi recording cho nó.

Chạy:

```powershell
python -m unittest discover -s tests -v
```

Khi sửa code, tối thiểu kiểm tra:

- Team registry không mất quan hệ parent/subagent.
- Tool không thoát workspace.
- Tool có tác dụng phụ không chạy khi bị reject.
- Mock workflow hoàn thành sau approval.
