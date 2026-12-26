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
| `feature` | 13 agent (mọi agent trừ Requirement Analyst), thứ tự bên dưới | Như v0.1 |
| `bugfix` | Investigator → Analyzer → Developer → Unit Test → QA | Tìm root cause, sửa, thêm regression test |
| `code-review` | Analyzer → Researcher → Architect → Tech Lead → QA | Chỉ đọc, cần `target` git (vd. `main...dev`) |
| `analysis` | Analyzer → Researcher → Investigator → Architect → Tech Lead | Chỉ đọc, báo cáo nguyên nhân gốc và ý tưởng sửa, không sửa |
| `brainstorming` | PO → [Researcher, Analyzer, Investigator] → Architect → Tech Lead | Chỉ đọc, báo cáo ý tưởng, công nghệ, kiến trúc, side effect, kế hoạch |
| `requirement-analysis` | Requirement Analyst → [Analyzer, Investigator] → QA → System Test | Chỉ đọc, câu hỏi làm rõ, use case, test case (CSV/JSON qua `GET /api/runs/{id}/test-cases.csv`) |

### Code review nhìn cả hệ thống, không chỉ diff

Review chỉ đọc diff thì bỏ sót các lỗi nằm ngoài diff: caller bị đổi hành vi, tính năng liên quan dùng chung dữ liệu, test/doc không còn đúng. Vì vậy workflow `code-review` đi từ diff ra hệ thống rồi mới đánh giá:

1. **Analyzer** — đọc diff (`git_diff`), liệt kê file, hàm, API, schema, config bị đổi và hành vi thay đổi.
2. **Researcher** — từ code bị đổi, tìm caller/consumer, tính năng liên quan, test, doc, lịch sử gần đây của file (`git_log`).
3. **Architect** — đánh giá ở mức hệ thống: ranh giới, data flow, hợp đồng với các tính năng liên quan, bảo mật.
4. **Tech Lead** — đánh giá ở mức code: đúng/sai, edge case, xử lý lỗi, test còn thiếu, có file:line.
5. **QA** — gộp, bỏ trùng và bỏ nhận định không có bằng chứng, xếp theo mức độ, kết luận APPROVE / REQUEST CHANGES / COMMENT.

Workflow `read_only` bỏ mọi tool cần approval khỏi tất cả các bước; ngoài ra vòng lặp tool chỉ chạy tool đã cấp cho bước hiện tại, dù model yêu cầu tool khác. Lớp thứ hai: `ToolExecutor(read_only=True)` từ chối mọi tool cần approval (kể cả tool MCP) trước khi hỏi người dùng, nên kể cả khi một bước lỡ được cấp nhầm thì cũng không có gì thay đổi.

### Analysis và brainstorming: chỉ báo cáo

Hai workflow này giúp suy nghĩ chứ không làm: không có Developer và các bước test, `read_only=True`, không có `fix_loop`, không cần `target`. Mỗi bước được nhắc rằng không được sửa gì (`NO_CHANGES` trong `app/workflows.py`), nhưng quyền thật nằm ở tool grant chứ không ở prompt. Bước cuối (Tech Lead) gộp các bước trước thành báo cáo theo một bộ heading cố định; output đó là `result` của run, xem được trên dashboard và tải qua `GET /api/runs/{id}/report` (`app/reports.py` thêm phần đầu: workflow, task, run).

- `analysis`: Analyzer khoanh vùng (triệu chứng, code liên quan) → Researcher gom bằng chứng (lịch sử git, test, doc) → Investigator đưa giả thuyết nguyên nhân gốc kèm độ tin cậy và cách xác nhận → Architect đề xuất 1-3 cách sửa cho mỗi nguyên nhân kèm side effect → Tech Lead viết báo cáo.
Các bước khám phá của hai workflow (mọi bước trừ bước báo cáo) có tool `ask_user`. Nó không có side effect nên vẫn được cấp trong workflow chỉ đọc, nhưng chờ người dùng như một approval: câu hỏi là một dòng `approvals` với `action` `ask_user`, câu trả lời nằm ở cột `answer` (`POST /approve` với `decision` `approved` và `answer`; `rejected` là bỏ qua). Nhờ vậy câu hỏi được ghi vào step journal, hết hạn theo `AGENT_APPROVAL_TIMEOUT`, bị từ chối khi server khởi động lại và được hỏi lại khi Resume, còn câu đã trả lời thì Resume dùng lại. `AGENT_MAX_QUESTIONS` giới hạn số câu mỗi run.

Một run có thể bắt đầu từ việc đã làm: `prior` (văn bản người dùng đưa) hoặc `continue_from` (id một run đã có `result`; kết quả đó được chép vào `prior`, run mới có `parent_run_id`). `_run_agent` đọc `prior` từ bảng `runs` và thêm mục `# Prior analysis or plan` vào prompt của mọi bước, kèm `prior_instructions` của bước đó: Analyzer đánh dấu từng nhận định CONFIRMED / REFUTED / UNVERIFIED với file:line, các bước sau bỏ cái bị bác, đào tiếp cái chưa kiểm được, và báo cáo có mục Prior analysis check (hoặc Changes from the prior plan).

- `brainstorming`: PO đóng khung ý tưởng và đưa các phương án feature → Researcher (công nghệ), Analyzer (ảnh hưởng tới code hiện có), Investigator (rủi ro, side effect) chạy cùng lúc → Architect đưa 2-3 phương án kiến trúc → Tech Lead viết báo cáo và kế hoạch theo giai đoạn.

### Requirement analysis: từ requirement ra câu hỏi và test case

`requirement-analysis` cũng chỉ đọc, nhưng kết quả dành cho hai người đọc: khách hàng (câu hỏi làm rõ) và người làm system test (use case, test case). Requirement Analyst (agent riêng, dưới PO) tách requirement thành R1, R2, ... và câu hỏi Q1, Q2, ... → Analyzer (sản phẩm hiện làm gì, nếu workspace có code) và Investigator (edge case) chạy cùng lúc → QA gộp câu hỏi, viết acceptance criteria và điều kiện cần test → System Test viết tài liệu cuối với bảng test case có cột cố định (`TEST_CASE_COLUMNS`). Bước cuối là System Test chứ không phải QA vì nó viết được bảng đầy đủ từ kế hoạch của QA; mỗi agent chỉ chạy một lần trong một workflow. `app/testcases.py` đọc lại bảng đó từ `result` cho `GET /api/runs/{id}/test-cases.csv` và `.json`. Xem `requirement-analysis.md`.

### Workflow `feature`

Workflow `feature` chạy theo thứ tự sau; các bước trong ngoặc vuông chạy cùng lúc:

```text
PO
→ Scrum Master
→ Architect
→ Tech Lead
→ [Researcher | Analyzer | Investigator]
→ Developer
→ [Unit Test | Integration Test | System Test]
→ Tester
→ QA
```

### Chạy song song

Các bước liền nhau cùng `group` trong `WorkflowStep` là một nhóm song song (`discovery` và `tests` trong `feature`). `_run_group` chạy mỗi bước của nhóm trong một thread riêng và chờ cả nhóm xong:

- Mọi bước trong nhóm nhận cùng output của các bước trước nhóm, không thấy output của nhau. Bước sau nhóm thấy output của cả nhóm, theo thứ tự trong workflow.
- Mỗi bước vẫn có nhật ký bước, checkpoint, thời gian và token riêng. Duyệt được hỏi cùng lúc; run ở trạng thái `waiting_approval` tới khi mọi duyệt đang chờ được trả lời.
- Một bước lỗi thì các bước khác trong nhóm được dừng như khi Cancel, và run kết thúc theo lỗi của bước lỗi đầu tiên theo thứ tự workflow. Bước đang chờ model trả lời có thể vẫn xong và được lưu.
- Vòng sửa lỗi: khi cả nhóm xong, gate đầu tiên (theo thứ tự) báo FAIL sẽ gửi việc về Developer.
- Resume giữa nhóm chỉ chạy lại bước chưa xong; bước đã xong được dùng lại. Resume có khôi phục workspace thì chạy lại cả nhóm, vì workspace quay về trước nhóm. Snapshot workspace được chụp sau cả nhóm.
- Nhiều bước cùng gọi một endpoint: lỗi 429 được thử lại như mọi lỗi tạm thời. `AGENT_PARALLEL=0` chạy mọi bước lần lượt như trước (khi đó bước sau trong nhóm thấy output của bước trước).

### Khóa workspace

Run có ghi file giữ một khóa trên workspace (`app/locks.py`): khóa file của hệ điều hành trong thư mục temp, tên theo hash đường dẫn thật của workspace. Run thứ hai trên cùng workspace, kể cả của server khác trên cùng máy, ở trạng thái `queued` với event `WORKSPACE_LOCK_WAIT` tới khi run đầu xong, và Cancel được trong lúc chờ. Khóa tự mất khi tiến trình giữ nó chết, nên không bao giờ kẹt. Run chỉ đọc (`code-review`, `analysis`, `brainstorming`, `requirement-analysis`) không cần khóa. `AGENT_WORKSPACE_LOCK=0` để tắt.

### Vòng sửa lỗi

Workflow có `fix_loop` (`FixLoop` trong `app/workflows.py`): `feature` (gate là Unit Test, Integration Test, System Test, Tester, QA) và `bugfix` (Unit Test, QA). `code-review` không có, vì `REQUEST CHANGES` ở đó là kết luận review chứ không phải lỗi để Developer sửa.

1. Prompt của gate có thêm phần `# Verdict`: kết thúc bằng `VERDICT: PASS` hoặc `VERDICT: FAIL`. `app/verdicts.py` đọc dòng `VERDICT` cuối; không có thì xem `NO-GO` / `GO` / `GO WITH RISKS` ở 5 dòng cuối; không có gì thì không có verdict, tính như PASS.
2. Gate báo FAIL và còn lượt (`AGENT_MAX_FIX_ATTEMPTS`): `Store.rewind_for_fix` xóa checkpoint, nhật ký bước và bản ghi snapshot từ bước Developer trở đi, và ghi event `FIX_ATTEMPT_STARTED` (lần thứ mấy, gate nào, báo cáo lỗi, handoff cũ của Developer) trong cùng một transaction. Snapshot của bước ngay trước Developer được thay bằng trạng thái workspace lúc gate báo FAIL, để "khôi phục workspace" khi Resume không xóa mất lần sửa trước.
3. Developer chạy lại, prompt có `# Fix attempt N of M` với báo cáo lỗi và handoff cũ. Các bước sau Developer chạy lại với ghi chú đây là lần kiểm tra sau lần sửa N. Output cũ của các bước này không được gửi tiếp.
4. Hết lượt mà vẫn FAIL: run `failed`, `RUN_ERROR` với `data.reason` `verification_failed`, `result` là báo cáo của gate. Run này không Resume được.

Prompt của lần sửa chỉ dựng từ dữ liệu trong event, nên khi server chết giữa một lần sửa, Resume dựng lại đúng prompt đó, nhật ký bước vẫn khớp và lần sửa chạy tiếp chứ không tính thêm lần mới.

### Vòng tool của một bước

Một bước được tối đa `AGENT_MAX_TOOL_STEPS` vòng tool. Lần gọi model sau vòng cuối có thêm một tin nhắn nói rằng không còn vòng tool nào, hãy viết handoff từ những gì đã có; tool vẫn được gửi kèm (một số endpoint từ chối lịch sử có tool call mà không có định nghĩa tool). Nếu model vẫn gọi tool, các tool đó không chạy (`TOOL_CALLS_SKIPPED`) và handoff được thêm ghi chú là có thể chưa xong. Trước đây tool ở vòng cuối vẫn chạy nhưng model không bao giờ thấy kết quả, nên câu trả lời dở dang ("để tôi xem file X") bị chuyển cho agent sau như một handoff.

## 6. Dữ liệu và trạng thái

SQLite lưu ba nhóm dữ liệu:

| Bảng | Nội dung |
|---|---|
| `runs` | Task, trạng thái, kết quả cuối, lỗi, thời gian |
| `events` | Event theo thời gian: run/agent/tool/approval |
| `approvals` | Yêu cầu phê duyệt, payload tool, quyết định |
| `checkpoints` | Mỗi bước đã xong: agent, output, token, approval của bước |
| `step_journal` | Nhật ký của bước đang chạy: câu trả lời model, tool call, approval, kết quả tool. Xóa cùng transaction với checkpoint của bước |
| `snapshots` | Commit git của workspace trước run (`step_index` -1) và sau mỗi bước |

Database chạy ở WAL với `synchronous=FULL`: mỗi lần ghi đã trên đĩa khi lệnh trả về, kể cả khi mất điện ngay sau đó.

Trạng thái agent đang chạy, cờ hủy, approval đang chờ và heartbeat được giữ trong bộ nhớ của `WorkflowManager`. Run không chạy trong process hiện tại thì trạng thái agent được suy ra từ checkpoint.

### Retry, checkpoint và Resume

- **Retry:** `WorkflowManager._chat()` bọc mỗi lần gọi model. `ProviderError.retryable` cho biết lỗi có đáng thử lại không (lỗi mạng, timeout, stream bị cắt, HTTP 408/429/5xx). Thời gian chờ tính trong `app/retry.py`: exponential backoff có jitter, hoặc đúng `Retry-After` của server. Vì retry nằm ở workflow nên provider tự viết chỉ cần raise `ProviderError(retryable=True)` là được thử lại.
- **Checkpoint:** sau mỗi bước xong, `_run_workflow()` lưu output, token và id các approval của bước vào bảng `checkpoints`.
- **Resume:** `resume_run()` lấy đoạn checkpoint liên tục từ bước 0 khớp với các bước của workflow, dựng lại context từ output đã lưu và chạy tiếp từ bước đầu chưa có checkpoint. Bước đó chạy tiếp từ nhật ký của nó (bên dưới).
- **Tự Resume:** `AGENT_AUTO_RESUME=1` làm `serve()` gọi `resume_interrupted_runs()` sau khi khởi tạo, cho các run vừa bị chuyển sang `interrupted`. Một run đã tự Resume `AGENT_AUTO_RESUME_MAX` lần thì không tự Resume nữa (`AUTO_RESUME_SKIPPED`).
- **Restart:** khi `WorkflowManager` khởi tạo, run còn `queued`, `running` hoặc `waiting_approval` được chuyển sang `interrupted` (thread của nó đã mất cùng process cũ) và approval đang chờ bị chuyển sang `rejected`. Vì vậy chỉ chạy một server cho mỗi file SQLite.

### Nhật ký bước và chạy tiếp từ giữa bước

`_run_agent()` ghi vào `step_journal` ngay khi mỗi việc xảy ra (write-ahead):

| `kind` | Khi nào | Dữ liệu |
|---|---|---|
| `step_started` | Bắt đầu bước | `fingerprint`: hash của prompt đầu và tool được cấp |
| `model_result` | Sau mỗi lần gọi model | `turn`, `content`, `tool_calls`, `usage` |
| `tool_started` | Trước khi chạy tool (và trước approval) | `turn`, `index`, `tool`, `arguments` |
| `approval_requested` | Khi tạo approval | `approval_id` |
| `approval_decided` | Khi người dùng quyết định | `approval_id`, `approved` |
| `tool_result` | Sau khi tool xong hoặc lỗi | `output`, `event_type` |

Khi bước bắt đầu mà nhật ký của nó đã có (run được Resume), `StepReplay` đọc lại nhật ký và vòng lặp đi qua các `turn` đã ghi mà không gọi model: dùng lại `content` và `tool_calls`, cộng lại `usage` của các lần gọi đó (token của agent đang dở không bị tính hai lần). Với từng tool call:

- Đã có `tool_result`: dùng lại kết quả, không chạy lại, không hỏi lại approval (`TOOL_CALL_REPLAYED`). Model đã dựa vào kết quả này ở các turn sau, nên phải dùng đúng nó.
- Có approval đã quyết định nhưng chưa có kết quả (server chết lúc tool đang chạy): tool chỉ đọc và `write_file` chạy lại với quyết định cũ (`APPROVAL_REUSED`), vì chạy lại cho cùng kết quả. `run_command` (`REPLAY_UNSAFE_TOOLS`) thì hỏi duyệt lại với `payload.resume_note`, vì lệnh có thể đã chạy và chạy lại chưa chắc an toàn. Nếu nhật ký thiếu `approval_decided` nhưng bảng `approvals` ghi `approved` (server chết giữa hai lần ghi), quyết định đó vẫn được dùng; `rejected` thì không, vì approval treo bị chuyển sang `rejected` khi khởi động lại.
- Approval chưa quyết định, hoặc tool chưa bắt đầu: chạy như bình thường.

Sau turn cuối đã ghi, model được gọi tiếp như thường. Hủy run lúc đang chờ approval không ghi kết quả tool, nên Resume sẽ hỏi lại approval đó. Nếu `fingerprint` không khớp (workflow, prompt hay output bước trước đã đổi), nhật ký bị bỏ (`STEP_JOURNAL_DISCARDED`) và bước chạy lại từ đầu.

### Snapshot workspace

`app/snapshots.py` dùng `GIT_INDEX_FILE` tạm: `read-tree HEAD`, bỏ file secret, `add -A` (theo `.gitignore`, trừ secret), `write-tree`, `commit-tree` lên chuỗi commit của run, rồi `update-ref refs/agent-team/runs/<run_id>`. Branch, `HEAD`, index và file trong workspace không bị đổi. Snapshot chụp trước bước đầu (`step_index` -1) và sau mỗi bước; workspace không phải git repo gốc hoặc thiếu git thì bỏ qua với `WORKSPACE_SNAPSHOT_SKIPPED`, lỗi snapshot chỉ ghi `WORKSPACE_SNAPSHOT_FAILED` chứ không làm run lỗi.

`resume_run(restore_workspace=True)` lấy snapshot ngay trước bước dở (sau bước trước nó), snapshot trạng thái hiện tại vào chuỗi trước (`before_restore`), rồi khôi phục: file sửa hoặc xóa từ lúc đó được ghi lại, file mới thêm bị xóa; file bị ignore và file secret giữ nguyên. Nhật ký bị bỏ và bước dở chạy lại từ đầu, vì nhật ký mô tả các file vừa bị khôi phục.

### Streaming và heartbeat

`OpenAICompatibleProvider` gửi `stream: true` (kèm `stream_options.include_usage`) và ghép các chunk SSE thành một `ChatResult`, gồm cả `tool_calls` đến từng mảnh. Timeout của socket áp dụng cho từng lần đọc, nên `AGENT_REQUEST_TIMEOUT` thành thời gian im lặng tối đa chứ không phải tổng thời gian. Nếu endpoint từ chối streaming (HTTP 400, 404, 405, 415, 422, 501), provider gọi lại không streaming và tắt streaming cho các lần sau; nếu endpoint lờ `stream` và trả JSON thường thì vẫn đọc được.

Mỗi chunk, dòng keep-alive hay text suy nghĩ gọi callback `on_activity`, cập nhật "lần cuối có tín hiệu" của agent trong bộ nhớ. `get_run_detail()["activity"]` tính số giây từ lần đó và đánh dấu `stuck` khi agent đang chờ model quá `AGENT_STUCK_AFTER` giây. Provider tự viết không nhận `on_activity` vẫn chạy được, chỉ không có heartbeat trong lúc gọi.

## 7. Event model và hướng AG-UI

Event nội bộ v0.1 dùng các type dễ hiểu:

- `RUN_STARTED`, `RUN_FINISHED`, `RUN_ERROR`, `RUN_CANCELLED`, `RUN_INTERRUPTED`, `RUN_RESUMED`, `AUTO_RESUME_SKIPPED`
- `MODEL_CALL_RETRY`, `STEP_REPLAY`, `STEP_JOURNAL_DISCARDED`, `TOOL_CALL_REPLAYED`, `APPROVAL_REUSED`
- `FIX_ATTEMPT_STARTED`, `TOOL_CALLS_SKIPPED`
- `WORKSPACE_SNAPSHOT_SKIPPED`, `WORKSPACE_SNAPSHOT_FAILED`, `WORKSPACE_RESTORED`
- `AGENT_STARTED`, `AGENT_FINISHED`, `MODEL_CALL_FINISHED`
- `TOOL_CALL_STARTED`, `TOOL_CALL_FINISHED`, `TOOL_CALL_ERROR`
- `APPROVAL_REQUESTED`, `APPROVAL_DECIDED`, `APPROVAL_TIMEOUT`

Thiết kế này gần với AG-UI để sau này thêm một adapter dịch event nội bộ sang AG-UI mà không phải viết lại workflow. Dashboard đầy đủ có thể tiêu thụ AG-UI stream thay cho polling.

## 8. Provider

Provider là lớp duy nhất biết cách gọi model:

- `MockProvider`: chạy demo/test, không gọi mạng.
- `OpenAICompatibleProvider`: gọi `POST {base_url}/chat/completions` với `Authorization: Bearer ...`.
- `AnthropicProvider` (`app/anthropic_provider.py`): gọi Anthropic Messages API, dịch message và tool call dạng OpenAI sang dạng Anthropic và ngược lại. Khối thinking của Claude đi theo message assistant trong `anthropic_content` (từ `ChatResult.extra`), được ghi vào nhật ký bước và gửi lại nguyên vẹn; provider OpenAI không bao giờ gửi trường này.
- `ReplayProvider`/`RecordingProvider` (`app/replay.py`): phát lại hoặc ghi lại câu trả lời, cho eval.

Mỗi agent có thể dùng model và provider riêng (`AGENT_MODELS`, `app/routing.py`). `WorkflowManager.provider` là provider mặc định; `role_providers` giữ provider của các agent được đặt model khác, và các agent cùng một lựa chọn dùng chung một provider. Event `AGENT_STARTED` và `MODEL_CALL_FINISHED` ghi `data.model` (`provider:model`), nên run cũ vẫn biết agent nào dùng model nào.

Hướng tiếp: provider riêng nếu gateway công ty có header/format đặc biệt; chọn model theo độ khó của task.

## 9. Tools và approval

Tool v0.1:

- `list_files`
- `read_file`
- `search_text`
- `write_file` — cần approval
- `run_command` — cần approval

Mọi đường dẫn của tool file đều bị giới hạn trong `AGENT_WORKSPACE`.

`run_command` đi qua `CommandPolicy` (`app/sandbox.py`) trước khi hỏi duyệt: danh sách chương trình được phép/bị chặn, chương trình ghi kèm thư mục phải nằm trong workspace, không tham số nào trỏ vào `.git`, và khi chạy trên máy thì không tham số nào trỏ ra ngoài workspace. Với `AGENT_SANDBOX=docker`, `WorkflowManager` tạo cho mỗi run một `RunSandbox`; lệnh đầu tiên kiểm tra Docker và tạo container (`docker run` chỉ gắn workspace, `.git` chỉ đọc, file secret bị che), các lệnh sau chạy bằng `docker exec`, và `_run_workflow` xóa container trong `finally`. Docker không dùng được thì `SANDBOX_UNAVAILABLE` và lệnh chạy trên máy, trừ khi `AGENT_SANDBOX_REQUIRE=1`. Container có label `agent-team.db` theo file database, nên server khởi động lại xóa container mà nó để lại mà không đụng container của server khác.

## 10. Hướng mở rộng kiến trúc

```mermaid
flowchart LR
    V01[v0.1<br/>Sequential workflow<br/>Mock + OpenAI-compatible] --> V02[v0.2<br/>Company profile<br/>MCP + skills]
    V02 --> V03[v0.3<br/>AG-UI adapter<br/>Dashboard đầy đủ]
    V03 --> V04[v0.4<br/>Home profile<br/>Claude API]
    V04 --> V05[v0.5<br/>Parallel subagents<br/>Memory/RAG<br/>Cost tracking]
```

Nguyên tắc mở rộng: giữ nguyên agent definitions và event model, thay/thêm adapter ở biên hệ thống trước khi thay lõi workflow.
