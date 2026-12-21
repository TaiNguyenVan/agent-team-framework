# Agile Agent Team Framework

Version **0.1.0** — bộ khung đầu tiên cho hệ agent theo mô hình agile team nhỏ.

Mục tiêu của version này là có một hệ **chạy được ngay**, dễ đọc code, dễ mở rộng dần:

- PO + Scrum Master
- Architect + Tech Lead
- Developer + Researcher / Analyzer / Investigator
- Tester + Unit Test / Integration Test / System Test
- QA
- Backend API local
- Dashboard tối thiểu để giao việc, xem trạng thái, xem event/output và phê duyệt tool
- Mock mode để chạy thử không cần AI thật
- OpenAI-compatible provider để nối endpoint DeepSeek công ty
- Tool đọc/tìm/sửa file và chạy lệnh trong workspace, có phê duyệt cho hành động có tác dụng phụ
- SQLite lưu run/event/approval
- Tài liệu kiến trúc, code, API, bảo mật và roadmap

> Đây là **khung v0.1**, chưa phải sản phẩm hoàn thiện. Workflow đang chạy tuần tự, chưa có MCP/skill thật, chưa có profile Home/Company hoàn chỉnh, chưa stream token từ model và dashboard chưa phải bản Agent Tree đầy đủ đã chốt trước đó.

## Yêu cầu

- Python 3.11 trở lên
- Không cần cài thư viện ngoài cho v0.1
- Windows, macOS hoặc Linux

Kiểm tra Python trên Windows:

```powershell
python --version
```

Nếu lệnh `python` không chạy, thử:

```powershell
py --version
```

## Chạy nhanh bằng mock mode

Mock mode không gọi AI thật. Nó dùng để kiểm tra workflow, dashboard và approval.

### Windows PowerShell

```powershell
cd agent-team-framework
$env:AGENT_MOCK = "1"
python main.py
```

Mở trình duyệt:

```text
http://127.0.0.1:8765/
```

Nhập một yêu cầu rồi bấm **Run agent team**. Khi Developer muốn ghi file demo, dashboard sẽ hiện thẻ approval. Bấm **Approve** để workflow chạy tiếp.

### macOS/Linux

```bash
cd agent-team-framework
AGENT_MOCK=1 python3 main.py
```

## Chạy với endpoint công ty kiểu OpenAI

Chỉ làm bước này trên máy/mạng công ty và khi chính sách công ty cho phép.

### Windows PowerShell

```powershell
cd agent-team-framework

$env:AGENT_MOCK = "0"
$env:COMPANY_AI_BASE_URL = "http://SERVER:PORT/v1"
$env:COMPANY_AI_MODEL = "MODEL_ID_TRONG_CONFIG_VSCODE"

$secureKey = Read-Host "Company AI API key" -AsSecureString
$env:COMPANY_AI_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password

$env:AGENT_WORKSPACE = "workspace-demo"
python main.py
```

Lưu ý về `COMPANY_AI_BASE_URL`:

- Nếu config VS Code đang dùng `http://SERVER:PORT/v1`, giữ nguyên.
- Nếu config đang dùng `http://SERVER:PORT/v1/chat/completions`, bỏ phần `/chat/completions`.
- Nếu config đang dùng `http://SERVER:PORT` và lỗi 404, thử thêm `/v1`.
- Không ghi key vào code, README, Git hoặc dashboard.

Sau khi dùng xong:

```powershell
Remove-Item Env:COMPANY_AI_API_KEY
```

## Chạy test

```powershell
python -m unittest discover -s tests -v
```

Test hiện tại kiểm tra:

- Cấu trúc team và quan hệ primary/subagent
- Chặn path traversal ra ngoài workspace
- Ghi file phải qua approval
- Mock workflow chạy hết pipeline sau khi được phê duyệt

## API nhanh

Health check:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/health
```

Danh sách agent:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/agents
```

Tạo run:

```powershell
$body = @{ task = "Thêm tính năng health check và viết test" } | ConvertTo-Json
Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8765/api/runs `
  -ContentType "application/json" `
  -Body $body
```

Tài liệu API đầy đủ: [`docs/api.md`](docs/api.md)  
OpenAPI JSON khi server đang chạy: `http://127.0.0.1:8765/openapi.json`  
Trang tài liệu local: `http://127.0.0.1:8765/docs`

## Cấu trúc thư mục

```text
agent-team-framework/
├── main.py
├── README.md
├── .env.example
├── app/
│   ├── agents.py       # Định nghĩa team
│   ├── workflows.py    # Workflow: feature, bugfix, code-review
│   ├── config.py       # Đọc cấu hình từ biến môi trường
│   ├── provider.py     # Mock provider + OpenAI-compatible provider
│   ├── tools.py        # Tool file/shell có sandbox và approval
│   ├── store.py        # SQLite: runs/events/approvals
│   ├── workflow.py     # Điều phối agent team
│   ├── server.py       # HTTP API + SSE + phục vụ dashboard/docs
│   ├── dashboard.py    # Dashboard HTML/CSS/JS tối thiểu
│   └── openapi.py      # OpenAPI description
├── docs/
│   ├── architecture.md
│   ├── agent-team.md
│   ├── api.md
│   ├── code-guide.md
│   ├── configuration.md
│   ├── security.md
│   └── roadmap.md
├── tests/
│   └── test_framework.py
└── workspace-demo/
    └── README.md
```

## Tài liệu

- [Kiến trúc và sơ đồ](docs/architecture.md)
- [Mô hình agile agent team](docs/agent-team.md)
- [API](docs/api.md)
- [Giải thích code và cách mở rộng](docs/code-guide.md)
- [Cấu hình](docs/configuration.md)
- [Bảo mật](docs/security.md)
- [Roadmap](docs/roadmap.md)

## Giới hạn v0.1

- Workflow tuần tự, chưa chạy song song. Người dùng chọn workflow (`feature`, `bugfix`, `code-review`); chưa tự chọn theo yêu cầu.
- Chưa nối MCP và skill thật.
- Chưa có profile Company/Home hoàn chỉnh; v0.1 ưu tiên endpoint công ty kiểu OpenAI và mock mode.
- Chưa stream token từ model; dashboard nhận event theo polling, API có SSE cho event.
- Developer/tester dùng tool cơ bản; chưa có patch/diff editor chuyên nghiệp.
- Chưa có authentication cho API vì server mặc định chỉ bind `127.0.0.1`. Không mở server ra mạng khi chưa thêm auth và chính sách truy cập.
- Context handoff giữa agent còn đơn giản, chưa có memory dài hạn/RAG.
