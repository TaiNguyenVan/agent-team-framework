# Agile Agent Team Framework

[English](README.md) · **Tiếng Việt**

[![Tests](https://github.com/TaiNguyenVan/agent-team-framework/actions/workflows/tests.yml/badge.svg)](https://github.com/TaiNguyenVan/agent-team-framework/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Version **0.2.0**: bộ khung chạy một nhóm AI agent theo mô hình agile team nhỏ trên máy local, có dashboard và bước phê duyệt của con người cho mọi hành động có tác dụng phụ.

Mục tiêu của version này là một hệ **chạy được ngay**, dễ đọc code và dễ mở rộng dần. Toàn bộ viết bằng Python thuần, không cần thư viện ngoài.

## Tính năng

- Team 14 agent theo vai trò:
  - Product Owner + Scrum Master / Requirement Analyst
  - Architect + Tech Lead
  - Developer + Researcher / Analyzer / Investigator
  - Tester + Unit Test / Integration Test / System Test
  - QA
- Sáu workflow có sẵn: `feature`, `bugfix`, `code-review` (chỉ đọc, review một thay đổi git như `main...dev`), `analysis` (chỉ đọc, phân tích nguyên nhân gốc và đề xuất cách sửa), `brainstorming` (chỉ đọc, lên kế hoạch: ý tưởng feature, công nghệ, kiến trúc, side effect) và `requirement-analysis` (chỉ đọc, phân tích requirement của khách hàng thành câu hỏi làm rõ, use case và test case, có CSV)
- Dashboard tối thiểu để giao việc, xem trạng thái agent, xem event/output và phê duyệt tool
- HTTP API local, có SSE cho event và tài liệu OpenAPI
- Mock mode để chạy thử toàn bộ workflow mà không gọi AI thật
- Provider tương thích OpenAI (`/v1/chat/completions`) để nối với bất kỳ endpoint nào hỗ trợ chuẩn này, và provider Anthropic (Claude)
- Mỗi vai trò một model và provider (`AGENT_MODELS`), ví dụ model rẻ cho PO, model mạnh cho Developer
- Tool từ MCP server, khai báo trong một file JSON, không cần sửa code
- Researcher, Analyzer, Investigator chạy cùng lúc, ba bước test cũng vậy; khóa workspace để hai run không ghi đè file nhau
- Vòng sửa lỗi: test hoặc QA báo `VERDICT: FAIL` thì việc quay lại Developer
- Eval chất lượng trên câu trả lời model đã ghi lại, chạy được trong CI
- Tool đọc, tìm, ghi file và chạy lệnh trong một workspace giới hạn; ghi file và chạy lệnh phải được phê duyệt
- Tool git chỉ đọc (`git_diff`, `git_log`, `git_show`) cho workflow review
- SQLite (WAL, ghi bền) lưu run, event, approval, checkpoint sau mỗi agent và nhật ký của bước đang chạy
- Retry có giãn cách khi gọi model lỗi tạm thời; run lỗi, bị hủy hoặc bị ngắt do server chết có thể Resume, chạy tiếp từ giữa bước dở mà không gọi lại model, không chạy lại tool và không hỏi lại approval đã có
- Snapshot workspace bằng git sau mỗi bước (khi workspace là git repo), Resume có thể khôi phục về snapshot sạch gần nhất; tùy chọn tự Resume khi khởi động
- Streaming từ model và heartbeat: dashboard hiện "tín hiệu cuối N giây trước" và cảnh báo khi agent có thể bị treo

> Đây là **bản 0.2**, chưa phải sản phẩm hoàn thiện. Xem phần [Giới hạn](#giới-hạn).

## Yêu cầu

- Python 3.11 trở lên
- Không cần cài thư viện ngoài
- Windows, macOS hoặc Linux

Kiểm tra Python:

```bash
python --version
```

Trên Windows, nếu `python` không chạy hoặc trỏ tới Python 2, dùng `py -3` thay cho `python` trong các lệnh bên dưới.

## Cài đặt

Cài bằng pip (không kéo theo thư viện nào khác):

```bash
pip install git+https://github.com/TaiNguyenVan/agent-team-framework.git@v0.2.0
agent-team --version
agent-team serve --mock --workspace ./my-project
```

Lệnh `agent-team` chạy dashboard (`agent-team serve`) hoặc eval (`agent-team eval`). `python -m agent_team` làm cùng việc. Khi cài bằng pip, package có tên `agent_team`.

Hoặc chạy thẳng từ mã nguồn, không cần cài gì:

```bash
git clone https://github.com/TaiNguyenVan/agent-team-framework.git
cd agent-team-framework
python main.py
```

## Chạy nhanh bằng mock mode

Mock mode không gọi AI thật. Nó dùng để kiểm tra workflow, dashboard và approval.

### Windows PowerShell

```powershell
$env:AGENT_MOCK = "1"
python main.py
```

### macOS/Linux

```bash
AGENT_MOCK=1 python3 main.py
```

Mở trình duyệt tại `http://127.0.0.1:8765/`, nhập một yêu cầu, chọn workflow rồi bấm **Run agent team**. Khi Developer muốn ghi file demo, dashboard sẽ hiện thẻ approval với diff so với file hiện tại (toàn bộ nội dung mới mở được ngay bên dưới). Bấm **Approve** để workflow chạy tiếp. Mỗi agent và cả run hiện thời gian gọi model và tool, cùng các lần gọi chậm nhất, và tốc độ sinh token (tokens/s; khi streaming có thêm thời gian tới token đầu và tốc độ viết câu trả lời).

Chạy lệnh từ thư mục gốc của repo, vì workspace mặc định (`workspace-demo`) và database (`data/agent-team.db`) là đường dẫn tương đối.

## Chạy với một endpoint AI tương thích OpenAI

Đặt base URL, model và API key qua biến môi trường. Không ghi key vào code, README, Git hoặc dashboard.

### Windows PowerShell

```powershell
$env:AGENT_MOCK = "0"
$env:AI_BASE_URL = "https://your-endpoint.example.com/v1"
$env:AI_MODEL = "your-model-id"

$secureKey = Read-Host "AI API key" -AsSecureString
$env:AI_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password

$env:AGENT_WORKSPACE = "workspace-demo"
python main.py
```

Xóa key khỏi phiên làm việc sau khi dùng xong:

```powershell
Remove-Item Env:AI_API_KEY
```

### macOS/Linux

```bash
export AGENT_MOCK=0
export AI_BASE_URL="https://your-endpoint.example.com/v1"
export AI_MODEL="your-model-id"
read -rs AI_API_KEY && export AI_API_KEY

python3 main.py
```

Lưu ý về `AI_BASE_URL`:

- Base URL thường kết thúc bằng `/v1`; provider tự thêm `/chat/completions`.
- Nếu bạn dán cả `.../v1/chat/completions`, phần `/chat/completions` sẽ được bỏ tự động.
- Nếu gặp lỗi 404 với `https://HOST:PORT`, thử thêm `/v1`.
- Dùng `https://` khi endpoint hỗ trợ, vì key và prompt (gồm code trong workspace) đi qua mạng.

Dùng **Google Gemini** qua endpoint tương thích OpenAI của Google: đặt `AI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai` (không thêm `/v1`), `AI_API_KEY` là API key Gemini, `AI_MODEL` là id model Gemini. Gemini trả về chữ ký suy nghĩ (thought signature) trong mỗi tool call (`extra_content.google.thought_signature`) và từ chối lần gọi sau bằng HTTP 400 ("missing a thought_signature") nếu chữ ký không được gửi lại. Provider giữ nguyên các trường này như khi nhận (có stream hay không, kể cả khi Resume) và gửi lại cho Gemini.

## Mỗi vai trò một model

Mặc định mọi agent dùng cùng một model. `AGENT_MODELS` cho từng agent một model và provider riêng, ví dụ model rẻ cho PO và Scrum Master, model mạnh cho Developer:

```powershell
$env:AI_BASE_URL = "https://your-endpoint.example.com/v1"
$env:AI_API_KEY = "..."
$env:AI_MODEL = "deepseek-coder"            # model mặc định
$env:ANTHROPIC_API_KEY = "..."              # chỉ cần khi có agent dùng Claude
$env:AGENT_MODELS = "po=deepseek-chat,scrum-master=deepseek-chat,developer=anthropic:claude-opus-5-6"
py -3 main.py
```

Mỗi mục là `agent=model` (provider mặc định) hoặc `agent=provider:model`; `*=...` đặt model cho mọi agent không được liệt kê. Provider:

- `openai`: endpoint tương thích OpenAI (`AI_BASE_URL`, `AI_API_KEY`).
- `anthropic`: Claude qua Anthropic Messages API (`ANTHROPIC_API_KEY`, hoặc `ANTHROPIC_AUTH_TOKEN` cho token dạng Bearer). Lấy API key trong Claude Console.
- `mock`: mock provider.
- Tên khác, ví dụ `local`: một endpoint nữa, cấu hình bằng `AGENT_PROVIDER_LOCAL_KIND` (`openai` hoặc `anthropic`), `AGENT_PROVIDER_LOCAL_BASE_URL`, `AGENT_PROVIDER_LOCAL_API_KEY`. Hữu ích khi model rẻ chạy ở một server khác, ví dụ Ollama.

`AI_PROVIDER=anthropic` thì Claude là provider mặc định: chỉ cần `ANTHROPIC_API_KEY`, không cần `AI_BASE_URL`. Server không khởi động nếu một provider được dùng mà chưa có key, và `AGENT_MODELS` có tên agent không tồn tại.

Dashboard hiện model trên thẻ từng agent và số token theo từng model trong panel Run. `GET /api/runs/{id}` trả `models` (model của từng agent) và `token_usage.by_model`.

### Provider Anthropic

- Gọi `POST {ANTHROPIC_BASE_URL}/v1/messages` với `anthropic-version: 2026-10-21`, stream mặc định (`AGENT_STREAM`).
- Model mặc định `claude-opus-5-6` (`ANTHROPIC_MODEL`). `ANTHROPIC_EFFORT` (`low`, `medium`, `high`, `xhigh`, `max`; mặc định `medium`) chỉnh mức suy nghĩ; `off` để không gửi.
- `max_tokens` là `ANTHROPIC_MAX_TOKENS` (64000) khi stream, `ANTHROPIC_MAX_TOKENS_NO_STREAM` (16000) khi không.
- Với các model hỗ trợ, yêu cầu bị từ chối vì phân loại an toàn được API tự chạy lại trên model khác (`fallbacks: "default"`); `ANTHROPIC_FALLBACKS=0` để tắt. Yêu cầu vẫn bị từ chối thì bước đó lỗi, không thử lại.
- Không gửi `temperature`: API version này không nhận.
- Khối suy nghĩ (thinking) của Claude được gửi lại nguyên vẹn cùng kết quả tool trong cùng bước, và lưu vào nhật ký bước để Resume gửi lại đúng lịch sử.
- HTTP 429, 5xx và 529 (quá tải) được thử lại như mọi provider.

## Tool từ MCP server

Đặt `AGENT_MCP_CONFIG` trỏ tới một file JSON `mcpServers` (cùng dạng nhiều MCP client dùng) để agent dùng tool của MCP server, qua stdio hoặc Streamable HTTP. Mọi tool MCP phải duyệt trừ tool bạn liệt kê trong `read_only`, và trường `agents` chọn agent nào được dùng server nào. Xem [docs/mcp.md](docs/mcp.md).

## Cấu hình

Mọi cấu hình đến từ biến môi trường; file `.env` không được tự đọc.

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `AGENT_MOCK` | Tự suy ra | `1` dùng mock, `0` gọi AI thật. Mặc định là mock, trừ khi đã đặt cả base URL và API key |
| `AI_BASE_URL` | Rỗng | Base URL của endpoint tương thích OpenAI |
| `AI_API_KEY` | Rỗng | API key, chỉ đặt trong shell hoặc secret store |
| `AI_MODEL` | `deepseek-coder` | Model ID gửi tới endpoint |
| `AGENT_HOST` | `127.0.0.1` | Địa chỉ server. Chỉ chấp nhận loopback (`127.0.0.1`, `localhost`, `::1`) |
| `AGENT_PORT` | `8765` | Cổng dashboard/API |
| `AGENT_WORKSPACE` | `workspace-demo` | Thư mục agent được phép đọc/ghi |
| `AGENT_DB` | `data/agent-team.db` | File SQLite |
| `AGENT_APPROVAL_TIMEOUT` | `3600` | Số giây chờ approval trước khi tự từ chối |
| `AGENT_MAX_TOOL_STEPS` | `8` | Số vòng gọi tool tối đa cho một agent. Sau vòng cuối, model được gọi thêm một lần để viết handoff từ mọi kết quả tool; tool nó còn gọi trong lần này không được chạy (`TOOL_CALLS_SKIPPED`) và handoff có ghi chú là có thể chưa xong |
| `AGENT_MAX_QUESTIONS` | `3` | Số câu agent được hỏi bạn bằng `ask_user` trong một run (`analysis`, `brainstorming`, `requirement-analysis`). `0` là không hỏi: agent tự ghi giả định |
| `AGENT_MAX_FIX_ATTEMPTS` | `3` | Số lần một run được quay lại Developer để sửa khi bước test hoặc QA báo `VERDICT: FAIL` (QA báo `NO-GO` cũng tính). Hết số lần mà vẫn FAIL thì run dừng với trạng thái `failed`. `0` là không sửa: FAIL đầu tiên làm run dừng luôn |
| `AGENT_REQUEST_TIMEOUT` | `180` | Số giây tối đa không nhận được dữ liệu nào từ AI. Khi streaming, tính từ lần cuối nhận dữ liệu chứ không phải tổng thời gian; khi không streaming, cả câu trả lời phải về trong thời gian này |
| `AGENT_STREAM` | `1` | Yêu cầu endpoint stream câu trả lời. Endpoint không hỗ trợ thì tự gọi lại không streaming. `0` để tắt |
| `AGENT_MAX_RETRIES` | `3` | Số lần thử lại khi gọi model lỗi tạm thời (lỗi mạng, timeout, HTTP 408, 429, 5xx). `0` là không thử lại |
| `AGENT_RETRY_BASE_DELAY` | `2` | Số giây chờ trước lần thử lại đầu, tăng gấp đôi mỗi lần, có jitter |
| `AGENT_RETRY_MAX_DELAY` | `60` | Số giây chờ tối đa giữa hai lần thử lại |
| `AGENT_STUCK_AFTER` | `90` | Dashboard cảnh báo agent có thể bị treo khi không nhận được dữ liệu từ model quá số giây này |
| `AGENT_MAX_RUN_TOKENS` | `0` | Số token tối đa một run được dùng, cộng mọi agent. Chạm mức này thì run dừng với trạng thái `failed`. `0` là không giới hạn |
| `AGENT_SNAPSHOTS` | `1` | Snapshot workspace bằng git trước run và sau mỗi bước, khi workspace là thư mục gốc của một git repo. Không đụng tới branch, index hay file của bạn. `0` để tắt |
| `AGENT_AUTO_RESUME` | `0` | `1` để server tự Resume các run bị ngắt (`interrupted`) khi khởi động lại, khỏi phải bấm. Không tự khôi phục workspace |
| `AGENT_AUTO_RESUME_MAX` | `3` | Một run được tự Resume tối đa bấy nhiêu lần, để bước làm sập server không lặp mãi |
| `AGENT_COMMAND_ALLOW` | Danh sách mặc định | Chương trình `run_command` được chạy, cách nhau bằng dấu phẩy. `+cargo,rustup` thêm vào danh sách mặc định, `pytest,npm` thay hẳn, `*` cho mọi chương trình không bị chặn |
| `AGENT_COMMAND_DENY` | Danh sách mặc định | Lệnh luôn bị chặn, kể cả khi allow là `*`. Một mục có thể là chương trình (`curl`) hoặc chương trình và lệnh con (`git push`). `+make` thêm vào danh sách mặc định |
| `AGENT_COMMAND_TIMEOUT` | `120` | Số giây tối đa cho một lệnh |
| `AGENT_SANDBOX` | Rỗng | `docker` để chạy mỗi lệnh trong container Docker riêng của run. Rỗng hoặc `host` là chạy trên máy này |
| `AGENT_SANDBOX_REQUIRE` | `0` | `1` để từ chối chạy lệnh khi đã chọn Docker mà Docker không dùng được, thay vì chạy trên máy này |
| `AGENT_SANDBOX_IMAGE` | `python:3.12-slim` | Image của container. Image phải có sẵn công cụ project cần (Node, git...) |
| `AGENT_SANDBOX_NETWORK` | `off` | `on` cho container ra mạng (Docker network `bridge`), hoặc tên một Docker network. Mặc định không có mạng |
| `AGENT_SANDBOX_MEMORY` | `1g` | Giới hạn RAM của container |
| `AGENT_SANDBOX_CPUS` | `1` | Số CPU container được dùng |
| `AGENT_SANDBOX_PIDS` | `256` | Số tiến trình tối đa trong container |
| `AGENT_SANDBOX_USER` | Tự chọn | User chạy lệnh trong container. Mặc định là uid:gid của bạn trên Linux/macOS, `1000:1000` trên Windows |

Chi tiết: [`docs/configuration.md`](docs/configuration.md)

## Workflow

| Workflow | Agent tham gia | Kết quả |
|---|---|---|
| `feature` (mặc định) | Toàn bộ team, từ PO tới QA; Researcher, Analyzer, Investigator chạy cùng lúc, ba bước test cũng vậy | Đánh giá go/no-go của QA |
| `bugfix` | Investigator → Analyzer → Developer → Unit Test → QA | Nguyên nhân gốc, bản sửa, test hồi quy |
| `code-review` | Analyzer → Researcher → Architect → Tech Lead → QA | Danh sách vấn đề theo mức độ và kết luận review |
| `analysis` | Analyzer → Researcher → Investigator → Architect → Tech Lead | Báo cáo phân tích: bằng chứng, các giả thuyết nguyên nhân gốc xếp theo khả năng, ý tưởng sửa; không sửa gì |
| `brainstorming` | PO → (Researcher, Analyzer, Investigator cùng lúc) → Architect → Tech Lead | Báo cáo lên kế hoạch: ý tưởng feature, lựa chọn công nghệ và kiến trúc, side effect và rủi ro, kế hoạch theo giai đoạn |
| `requirement-analysis` | Requirement Analyst → (Analyzer, Investigator cùng lúc) → QA → System Test | Với requirement khách hàng viết bằng chữ: các câu requirement kiểm chứng được, câu hỏi làm rõ kèm phương án và phương án đề xuất, use case, test case có input và kết quả mong đợi cụ thể (`GET /api/runs/{id}/test-cases.csv` hoặc `.json`). Xem [docs/requirement-analysis.md](docs/requirement-analysis.md) |

Hai run có ghi file không chạy cùng lúc trên một workspace: run sau chờ (`queued`) tới khi run trước xong. `AGENT_PARALLEL=0` tắt chạy song song.

Workflow `code-review`, `analysis`, `brainstorming` và `requirement-analysis` chỉ đọc: các bước không được cấp tool ghi file hay chạy lệnh, và nếu model vẫn gọi thì lời gọi bị từ chối mà không hỏi bạn. Kết quả là một báo cáo Markdown, hiện trên dashboard và tải được qua `GET /api/runs/{id}/report`.

Trong `analysis` và `brainstorming`, agent có thể hỏi lại bạn khi một điểm chưa rõ làm đổi kết quả: run dừng, câu hỏi hiện trên dashboard, bạn trả lời hoặc bỏ qua (agent tự ghi giả định). Nếu bạn đã có phân tích hay kế hoạch, dán vào ô "Phân tích hoặc kế hoạch có sẵn", hoặc bấm "Chạy tiếp từ kết quả này" ở một run cũ: các bước kiểm chứng từng nhận định (CONFIRMED, REFUTED, UNVERIFIED kèm file:line) rồi phân tích tiếp.

Workflow `code-review` cần một `target` git (ví dụ `main...dev`); workspace phải là thư mục gốc của một repository git.

### Workflow tự tạo

Khai báo workflow trong file `.json` hoặc `.toml` (hoặc một thư mục chứa các file đó) rồi đặt `AGENT_WORKFLOWS` trỏ tới, hoặc chạy `agent-team serve --workflows PATH`. Mỗi bước chọn một trong 14 agent, tên bước, hướng dẫn riêng và tool được dùng; các bước liền nhau cùng `group` chạy cùng lúc; `fix_loop`, `ask_user`, `read_only`, `requires_target` dùng như workflow có sẵn. Workflow tự tạo hiện trên dashboard và chạy trên cùng engine, nên việc duyệt tool, command policy và chế độ chỉ đọc vẫn giữ nguyên: file chỉ chọn trong agent và tool đã có. `agent-team workflows PATH` kiểm tra file và liệt kê mọi workflow; file có lỗi thì server không khởi động và in từng lỗi. Xem [examples/workflows](examples/workflows) và [docs/workflows.md](docs/workflows.md).

## Chạy test

```bash
python -m unittest discover -s tests -v
```

Chạy một test:

```bash
python -m unittest tests.test_framework.ToolTests.test_path_traversal_is_blocked
```

Test kiểm tra cấu trúc team và workflow, giới hạn workspace (path traversal, symlink, thư mục `.git`), approval, bảo vệ API local (host, origin, content type), tool git, và chạy hết các workflow ở mock mode.

### CI

Eval chất lượng chạy vài task mẫu có tiêu chí trên câu trả lời model đã ghi lại, để so model và prompt mà không tốn token: `python -m app.evals`. Xem [docs/evals.md](docs/evals.md).

GitHub Actions chạy toàn bộ test trên Ubuntu và Windows với Python 3.11 và 3.12 cho mỗi push và pull request vào `main`, chạy eval trên recording đã commit, và kiểm tra `pip install .` cùng lệnh `agent-team`. CI luôn dùng mock mode và không cần secret nào. Xem [`.github/workflows/tests.yml`](.github/workflows/tests.yml).

## API nhanh

Health check:

```bash
curl http://127.0.0.1:8765/health
```

Danh sách agent và workflow:

```bash
curl http://127.0.0.1:8765/api/agents
curl http://127.0.0.1:8765/api/workflows
```

Tạo run (mọi POST phải gửi `Content-Type: application/json`):

```bash
curl -X POST http://127.0.0.1:8765/api/runs \
  -H "Content-Type: application/json" \
  -d '{"task": "Thêm tính năng health check và viết test", "workflow": "feature"}'
```

PowerShell:

```powershell
$body = @{ task = "Thêm tính năng health check và viết test"; workflow = "feature" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/api/runs -ContentType "application/json" -Body $body
```

Các endpoint khác: `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/runs/{id}/events`, `GET /api/runs/{id}/stream` (SSE), `POST /api/runs/{id}/approve`, `POST /api/runs/{id}/cancel`.

- Tài liệu API đầy đủ: [`docs/api.md`](docs/api.md)
- OpenAPI JSON khi server đang chạy: `http://127.0.0.1:8765/openapi.json`
- Trang tài liệu local: `http://127.0.0.1:8765/docs`

## Cấu trúc thư mục

```text
agent-team-framework/
├── main.py                 # Điểm khởi động server
├── pyproject.toml          # Đóng gói: pip install, lệnh agent-team
├── app/                    # Code; cài bằng pip thành package agent_team
│   ├── cli.py              # Lệnh agent-team (serve, eval)
│   ├── agents.py           # Định nghĩa team và quan hệ primary/subagent
│   ├── workflows.py        # Workflow: feature, bugfix, code-review, analysis, brainstorming, requirement-analysis
│   ├── testcases.py        # Bảng test case của kết quả ra CSV/JSON
│   ├── custom_workflows.py # Workflow tự tạo từ file (AGENT_WORKFLOWS)
│   ├── workflow.py         # Điều phối agent, vòng gọi tool, approval
│   ├── config.py           # Đọc cấu hình từ biến môi trường
│   ├── provider.py         # Mock provider + provider tương thích OpenAI
│   ├── anthropic_provider.py # Provider Anthropic (Claude)
│   ├── routing.py          # Model và provider của từng agent (AGENT_MODELS)
│   ├── mcp.py              # MCP client: tool từ MCP server (AGENT_MCP_CONFIG)
│   ├── locks.py            # Khóa workspace giữa các run
│   ├── tools.py            # Tool file/shell/git có giới hạn workspace và approval
│   ├── store.py            # SQLite: runs/events/approvals
│   ├── server.py           # HTTP API + SSE + phục vụ dashboard/docs
│   ├── dashboard.py        # Dashboard HTML/CSS/JS tối thiểu
│   ├── evals.py            # Eval chất lượng: python -m app.evals
│   ├── replay.py           # Ghi lại và phát lại câu trả lời model
│   └── openapi.py          # Mô tả OpenAPI
├── docs/                   # Kiến trúc, team, API, code, cấu hình, bảo mật, roadmap
├── evals/                  # Task mẫu (cases/) và câu trả lời đã ghi (recordings/)
├── tests/
│   └── test_framework.py
├── workspace-demo/         # Workspace mặc định cho agent
├── .github/workflows/
│   └── tests.yml           # CI
├── CHANGELOG.md
├── LICENSE
├── README.md               # Tiếng Anh
└── README.vi.md            # Tiếng Việt
```

## Bảo mật

- API không có xác thực, nên server chỉ chạy trên địa chỉ loopback và từ chối request có `Host` hoặc `Origin` không phải local, cũng như POST không phải JSON. Không mở server ra mạng khi chưa thêm xác thực.
- Agent chỉ đọc/ghi trong `AGENT_WORKSPACE`; symlink trỏ ra ngoài và đường dẫn trong `.git/` bị chặn.
- `write_file` và `run_command` luôn chờ người dùng phê duyệt. `run_command` chỉ chạy các chương trình trong danh sách cho phép (công cụ test, build, package; không shell, không `curl`, không `git push`...), luôn trong workspace. Bật `AGENT_SANDBOX=docker` để mỗi run chạy lệnh trong một container chỉ thấy workspace, không có mạng và không có secret; không có Docker thì lệnh chạy trên máy với danh sách lệnh. Xem [Giới hạn và sandbox cho `run_command`](docs/configuration.md#giới-hạn-và-sandbox-cho-run_command). Lệnh chạy không nhận các biến môi trường trông như secret (`AI_*`, `COMPANY_AI_*`, tên có `TOKEN`, `SECRET`, `PASSWORD`, `API_KEY`...).
- Agent không đọc được file secret như `.env`, `.env.*` (trừ `.env.example`), `*.pem`, `*.key`, `id_rsa` hay thư mục `.ssh`, `.aws`. Các file này cũng bị bỏ khỏi kết quả liệt kê, tìm kiếm và git diff.
- API key chỉ đọc từ biến môi trường, không ghi vào database, event log hay dashboard.

Chi tiết: [`docs/security.md`](docs/security.md)

## Tài liệu

- [Kiến trúc và sơ đồ](docs/architecture.md)
- [Mô hình agile agent team](docs/agent-team.md)
- [API](docs/api.md)
- [Giải thích code và cách mở rộng](docs/code-guide.md)
- [Cấu hình](docs/configuration.md)
- [Eval chất lượng](docs/evals.md)
- [Nối MCP server](docs/mcp.md)
- [Workflow tự tạo](docs/workflows.md)
- [Phân tích requirement](docs/requirement-analysis.md)
- [Bảo mật](docs/security.md)
- [Roadmap](docs/roadmap.md)

## Giới hạn

- Chỉ các nhóm song song khai báo sẵn chạy cùng lúc. Người dùng tự chọn workflow; hệ thống chưa tự chọn theo yêu cầu.
- MCP chỉ dùng tool (chưa có resource, prompt), chưa có OAuth; chưa nối skill.
- Provider Anthropic và việc chọn model theo vai trò chưa được thử với endpoint thật trong CI; eval đi kèm chỉ có recording của mock provider.
- Chưa có profile cấu hình riêng (Company/Home).
- Dashboard nhận event bằng polling, API có SSE cho event. Text model đang stream chưa hiện trên dashboard, chỉ hiện số ký tự đã nhận.
- Developer/Tester dùng tool cơ bản; chưa có công cụ sửa patch/diff chuyên dụng.
- Resume chạy tiếp từ lần gọi model hoặc tool cuối đã ghi. Một `run_command` đã duyệt nhưng chưa ghi được kết quả lúc server chết sẽ được hỏi duyệt lại, vì có thể nó đã chạy rồi.
- Mặc định run bị ngắt chờ người dùng bấm Resume; bật `AGENT_AUTO_RESUME=1` để tự chạy tiếp khi khởi động.
- Context chuyển giữa các agent còn đơn giản, chưa có memory dài hạn hay RAG.

## License

Phát hành theo giấy phép [MIT](LICENSE).
