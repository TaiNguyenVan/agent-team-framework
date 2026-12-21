# Kiến trúc hệ thống

## 1. Mục tiêu kiến trúc v0.1

Version đầu ưu tiên bốn điều:

1. **Chạy được ngay** bằng Python chuẩn, không phụ thuộc thư viện ngoài.
2. **Dễ hiểu** để chủ hệ thống tự đọc, sửa và mở rộng.
3. **Tách lớp rõ ràng** giữa dashboard, API, workflow, provider AI, tools và dữ liệu.
4. **An toàn mặc định**: server chỉ nghe ở localhost, tool ghi file/chạy lệnh phải được phê duyệt, workspace bị giới hạn trong một thư mục.

## 2. Sơ đồ thành phần

```mermaid
flowchart TB
    User[Người dùng] --> Dashboard[Dashboard tối thiểu<br/>app/dashboard.py]
    User --> VSCode[VS Code<br/>xem/sửa code]
    Dashboard -->|HTTP JSON| API[HTTP API<br/>app/server.py]
    Dashboard -->|polling / SSE| API

    API --> Workflow[Workflow Manager<br/>app/workflow.py]
    Workflow --> Agents[Agent Registry<br/>app/agents.py]
    Workflow --> Provider{Provider}
    Provider --> Mock[MockProvider]
    Provider --> OpenAI[OpenAI-compatible Provider]
    OpenAI --> CompanyAI[DeepSeek công ty<br/>server nội bộ]

    Workflow --> Tools[Tool Executor<br/>app/tools.py]
    Tools --> Workspace[(Workspace)]
    Tools --> Approval{Approval gate}
    Approval -->|Approve/Reject| API

    Workflow --> Store[(SQLite<br/>runs/events/approvals)]
    API --> Store
    API --> Docs[Docs + OpenAPI]
```

## 3. Sơ đồ team

```mermaid
flowchart TB
    PO[PO] --> SM[Scrum Master]
    ARCH[Architect] --> TL[Tech Lead]
    DEV[Developer] --> RES[Researcher]
    DEV --> ANA[Analyzer]
    DEV --> INV[Investigator]
    TEST[Tester] --> UT[Unit Test]
    TEST --> IT[Integration Test]
    TEST --> ST[System Test]
    QA[QA]

    PO --> ARCH
    ARCH --> DEV
    DEV --> TEST
    TEST --> QA
```

Mũi tên dọc là quan hệ primary/subagent. Mũi tên ngang là dòng handoff chính của workflow v0.1.

## 4. Luồng chạy một yêu cầu

```mermaid
sequenceDiagram
    actor User
    participant UI as Dashboard
    participant API as HTTP API
    participant WF as Workflow Manager
    participant AI as AI Provider
    participant Tool as Tool Executor
    participant DB as SQLite

    User->>UI: Nhập task và bấm Run
    UI->>API: POST /api/runs
    API->>WF: create_run(task)
    WF->>DB: Tạo run + RUN_STARTED
    loop Từng agent trong workflow
        WF->>DB: AGENT_STARTED
        WF->>AI: System prompt + task + prior outputs + tools
        AI-->>WF: Text hoặc tool_calls
        alt Có tool call
            WF->>Tool: execute(tool, arguments)
            alt Tool ghi file/chạy lệnh
                Tool->>WF: Yêu cầu approval
                WF->>DB: APPROVAL_REQUESTED
                UI->>API: GET run detail
                User->>UI: Approve/Reject
                UI->>API: POST approve
                API->>WF: decision
            end
            Tool-->>WF: Tool result
            WF->>AI: Tool result
            AI-->>WF: Final handoff
        end
        WF->>DB: AGENT_FINISHED + output
    end
    WF->>DB: RUN_FINISHED
    UI->>API: Poll/SSE events
    API-->>UI: Trạng thái, output, approval
```

## 5. Workflow

Mỗi run chọn một **workflow** (người dùng chọn trên dashboard hoặc qua trường `workflow` của API, mặc định `feature`). Workflow được định nghĩa trong `app/workflows.py`: danh sách bước (agent + tiêu đề + hướng dẫn riêng cho bước đó + tool được cấp), agent có output thành `result`, cờ `read_only` và `requires_target`. Agent không thuộc workflow hiển thị là `skipped`.

| Workflow | Agent chạy | Đặc điểm |
|---|---|---|
| `feature` | Cả 13 agent, thứ tự bên dưới | Như v0.1 |
| `bugfix` | Investigator → Analyzer → Developer → Unit Test → QA | Tìm root cause, sửa, thêm regression test |
| `code-review` | Analyzer → Researcher → Architect → Tech Lead → QA | Chỉ đọc, cần `target` git (vd. `main...dev`) |

### Code review nhìn cả hệ thống, không chỉ diff

Review chỉ đọc diff thì bỏ sót các lỗi nằm ngoài diff: caller bị đổi hành vi, tính năng liên quan dùng chung dữ liệu, test/doc không còn đúng. Vì vậy workflow `code-review` đi từ diff ra hệ thống rồi mới đánh giá:

1. **Analyzer** — đọc diff (`git_diff`), liệt kê file, hàm, API, schema, config bị đổi và hành vi thay đổi.
2. **Researcher** — từ code bị đổi, tìm caller/consumer, tính năng liên quan, test, doc, lịch sử gần đây của file (`git_log`).
3. **Architect** — đánh giá ở mức hệ thống: ranh giới, data flow, hợp đồng với các tính năng liên quan, bảo mật.
4. **Tech Lead** — đánh giá ở mức code: đúng/sai, edge case, xử lý lỗi, test còn thiếu, có file:line.
5. **QA** — gộp, bỏ trùng và bỏ nhận định không có bằng chứng, xếp theo mức độ, kết luận APPROVE / REQUEST CHANGES / COMMENT.

Workflow `read_only` bỏ mọi tool cần approval khỏi tất cả các bước; ngoài ra vòng lặp tool chỉ chạy tool đã cấp cho bước hiện tại, dù model yêu cầu tool khác.

### Workflow `feature`

Workflow `feature` chạy tuần tự theo thứ tự:

```text
PO
→ Scrum Master
→ Architect
→ Tech Lead
→ Researcher
→ Analyzer
→ Investigator
→ Developer
→ Unit Test
→ Integration Test
→ System Test
→ Tester
→ QA
```

Lý do chạy tuần tự:

- Dễ debug khi endpoint công ty chưa rõ khả năng tool calling/context.
- Tránh nhiều agent cùng gọi một endpoint và gây quá tải.
- Event log rõ ràng, biết chính xác agent nào đang chạy.
- Phù hợp giai đoạn học và kiểm chứng.

Các stage độc lập như Researcher/Analyzer/Investigator hoặc ba nhánh test có thể chạy song song ở version sau.

## 6. Dữ liệu và trạng thái

SQLite lưu ba nhóm dữ liệu:

| Bảng | Nội dung |
|---|---|
| `runs` | Task, trạng thái, kết quả cuối, lỗi, thời gian |
| `events` | Event theo thời gian: run/agent/tool/approval |
| `approvals` | Yêu cầu phê duyệt, payload tool, quyết định |

Trạng thái agent hiện tại được giữ trong bộ nhớ của `WorkflowManager` và suy ra thêm từ event. Khi hệ thống lớn hơn, nên persist agent state riêng để khôi phục sau khi restart.

## 7. Event model và hướng AG-UI

Event nội bộ v0.1 dùng các type dễ hiểu:

- `RUN_STARTED`, `RUN_FINISHED`, `RUN_ERROR`, `RUN_CANCELLED`
- `AGENT_STARTED`, `AGENT_FINISHED`
- `TOOL_CALL_STARTED`, `TOOL_CALL_FINISHED`, `TOOL_CALL_ERROR`
- `APPROVAL_REQUESTED`, `APPROVAL_DECIDED`, `APPROVAL_TIMEOUT`

Thiết kế này gần với AG-UI để sau này thêm một adapter dịch event nội bộ sang AG-UI mà không phải viết lại workflow. Dashboard đầy đủ có thể tiêu thụ AG-UI stream thay cho polling.

## 8. Provider

Provider là lớp duy nhất biết cách gọi model:

- `MockProvider`: chạy demo/test, không gọi mạng.
- `OpenAICompatibleProvider`: gọi `POST {base_url}/chat/completions` với `Authorization: Bearer ...`.

Nhờ tách provider, sau này có thể thêm:

- Claude/Anthropic provider cho profile Home.
- Provider riêng nếu gateway công ty có header/format đặc biệt.
- Model routing theo vai trò: model mạnh cho Architect/QA, model nhanh cho Researcher/Tester.

## 9. Tools và approval

Tool v0.1:

- `list_files`
- `read_file`
- `search_text`
- `write_file` — cần approval
- `run_command` — cần approval

Mọi đường dẫn đều bị giới hạn trong `AGENT_WORKSPACE`. Đây là sandbox ở mức ứng dụng, không thay thế sandbox hệ điều hành/container.

## 10. Hướng mở rộng kiến trúc

```mermaid
flowchart LR
    V01[v0.1<br/>Sequential workflow<br/>Mock + OpenAI-compatible] --> V02[v0.2<br/>Company profile<br/>MCP + skills]
    V02 --> V03[v0.3<br/>AG-UI adapter<br/>Dashboard đầy đủ]
    V03 --> V04[v0.4<br/>Home profile<br/>Claude API]
    V04 --> V05[v0.5<br/>Parallel subagents<br/>Memory/RAG<br/>Cost tracking]
```

Nguyên tắc mở rộng: giữ nguyên agent definitions và event model, thay/thêm adapter ở biên hệ thống trước khi thay lõi workflow.
