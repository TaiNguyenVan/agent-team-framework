# Cấu hình

Hệ thống đọc cấu hình từ biến môi trường. Không cần file `.env` thật ở v0.1; `.env.example` chỉ là mẫu tham khảo.

## Bảng biến môi trường

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `AGENT_HOST` | `127.0.0.1` | Địa chỉ server lắng nghe. Chỉ chấp nhận địa chỉ loopback (`127.0.0.1`, `localhost`, `::1`); địa chỉ khác như `0.0.0.0` làm server từ chối khởi động |
| `AGENT_PORT` | `8765` | Cổng dashboard/API |
| `AGENT_MOCK` | Tự suy ra | `1` dùng mock, `0` gọi AI thật |
| `COMPANY_AI_BASE_URL` | Rỗng | Base URL endpoint công ty, ví dụ `http://SERVER:PORT/v1` |
| `COMPANY_AI_API_KEY` | Rỗng | Key công ty, chỉ đặt trong shell/secret store |
| `COMPANY_AI_MODEL` | `deepseek-coder` | Model ID trong config VS Code |
| `AI_BASE_URL` | Rỗng | Tên biến thay thế cho base URL |
| `AI_API_KEY` | Rỗng | Tên biến thay thế cho key |
| `AI_MODEL` | `deepseek-coder` | Tên biến thay thế cho model |
| `AI_PROVIDER` | `openai` | Provider mặc định: `openai` (endpoint tương thích OpenAI), `anthropic`, `mock`, hoặc tên một provider khai báo bằng `AGENT_PROVIDER_<TÊN>_*` |
| `AGENT_MODELS` | Rỗng | Model của từng agent, ví dụ `po=deepseek-chat,developer=anthropic:claude-opus-5-6,*=local:qwen2.5-coder`. Xem [README](../README.vi.md#mỗi-vai-trò-một-model) |
| `ANTHROPIC_API_KEY` | Rỗng | Key Anthropic, cho provider `anthropic` |
| `ANTHROPIC_AUTH_TOKEN` | Rỗng | Token dạng Bearer, dùng khi không có `ANTHROPIC_API_KEY` |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com` | Base URL của Anthropic API |
| `ANTHROPIC_MODEL` | `claude-opus-5-6` | Model khi Claude là provider mặc định |
| `ANTHROPIC_EFFORT` | `medium` | `low`, `medium`, `high`, `xhigh` hoặc `max`; `off` là để model tự chọn |
| `ANTHROPIC_MAX_TOKENS` | `64000` | Số token output tối đa một lần gọi khi stream |
| `ANTHROPIC_MAX_TOKENS_NO_STREAM` | `16000` | Như trên, khi không stream |
| `ANTHROPIC_FALLBACKS` | `1` | Cho API tự chạy lại yêu cầu bị từ chối trên model khác (chỉ các model hỗ trợ). `0` để tắt |
| `AGENT_PROVIDER_<TÊN>_KIND` | `openai` | Loại của provider `<tên>` dùng trong `AGENT_MODELS`: `openai` hoặc `anthropic` |
| `AGENT_PROVIDER_<TÊN>_BASE_URL` | Rỗng | Base URL của provider đó |
| `AGENT_PROVIDER_<TÊN>_API_KEY` | Rỗng | Key của provider đó |
| `AGENT_PROVIDER_<TÊN>_MODEL` | Rỗng | Model mặc định khi provider đó là `AI_PROVIDER` |
| `AGENT_WORKSPACE` | `workspace-demo` | Thư mục agent được phép đọc/ghi |
| `AGENT_DB` | `data/agent-team.db` | File SQLite |
| `AGENT_APPROVAL_TIMEOUT` | `3600` | Số giây chờ approval trước khi tự reject |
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
| `AGENT_PARALLEL` | `1` | Chạy cùng lúc các bước trong một nhóm song song (Researcher, Analyzer, Investigator; ba bước test của `feature`). `0` để chạy lần lượt |
| `AGENT_WORKSPACE_LOCK` | `1` | Run có ghi file chờ khi run khác đang dùng cùng workspace, kể cả run của server khác trên máy này. `0` để tắt |
| `AGENT_MCP_CONFIG` | Rỗng | File JSON khai báo MCP server mà agent được dùng tool. Xem [Nối MCP server](mcp.md) |
| `AGENT_WORKFLOWS` | Rỗng | File `.json`/`.toml`, hoặc thư mục chứa các file đó, khai báo workflow tự tạo. Đọc khi server khởi động; file lỗi thì server không chạy. Xem [Workflow tự tạo](workflows.md) |
| `AGENT_RECORD` | Rỗng | Đường dẫn file `.jsonl`. Mọi câu trả lời của model được ghi thêm vào file này, để phát lại sau. Xem [Eval chất lượng](evals.md) |
| `AGENT_REPLAY` | Rỗng | Đường dẫn một recording. Server trả lời mọi lần gọi model từ file này thay vì gọi model |
| `AGENT_SANDBOX_USER` | Tự chọn | User chạy lệnh trong container. Mặc định là uid:gid của bạn trên Linux/macOS, `1000:1000` trên Windows |

## Giới hạn và sandbox cho `run_command`

Lệnh của agent qua hai lớp, ngoài bước duyệt.

**Danh sách lệnh, luôn bật.** Trước khi hỏi duyệt, server kiểm tra chương trình đầu tiên của lệnh. Lệnh không qua được bị trả lỗi cho agent và không hiện lên để duyệt.

- Được chạy mặc định: công cụ test, build, lint và quản lý package (`python`, `pip`, `pytest`, `ruff`, `node`, `npm`, `npx`, `yarn`, `pnpm`, `git`, `go`, `cargo`, `dotnet`, `mvn`, `gradle`, `make`...) và vài lệnh file (`ls`, `cat`, `grep`, `cp`, `mv`, `rm`, `mkdir`...). Tên được so không phân biệt hoa thường, bỏ thư mục, đuôi `.exe`/`.cmd` và số phiên bản, nên `C:\Python312\python.exe` hay `python3.12` đều là `python`.
- Luôn bị chặn: shell và chương trình chạy lệnh khác (`bash`, `sh`, `cmd`, `powershell`, `env`, `xargs`...), đổi quyền (`sudo`, `su`, `runas`), công cụ mạng (`curl`, `wget`, `ssh`, `scp`...), `docker`, `kubectl`, và các lệnh con đẩy dữ liệu đi hoặc đổi cấu hình như `git push`, `git remote`, `git config`, `npm publish`. `git -c`, `git -C`, `--git-dir`, `--work-tree`, `--exec-path` cũng bị chặn.
- Lệnh luôn chạy trong thư mục workspace. Chương trình ghi kèm thư mục (`./gradlew`) phải nằm trong workspace. Không lệnh nào được nhắc tới đường dẫn trong `.git` (hook và config ở đó có thể làm git trên máy bạn chạy chương trình sau này).
- Khi chạy trên máy này, tham số trỏ ra ngoài workspace bị chặn: đường dẫn tuyệt đối ngoài workspace, `..` đi ra ngoài, `~`. Đây chỉ là kiểm tra trên chữ: `python -c "..."` vẫn làm được mọi thứ user của bạn làm được, nên trên máy này bước duyệt vẫn là lớp bảo vệ chính.

Đổi danh sách bằng `AGENT_COMMAND_ALLOW` và `AGENT_COMMAND_DENY`:

```powershell
# Thêm cargo và rustup vào danh sách được chạy
$env:AGENT_COMMAND_ALLOW = "+cargo,rustup"
# Chặn thêm git commit
$env:AGENT_COMMAND_DENY = "+git commit"
```

**Docker sandbox, tùy chọn.** Với `AGENT_SANDBOX=docker`, mỗi run có một container riêng, tạo ở lệnh đầu tiên của run:

- Chỉ thư mục workspace được gắn vào, ở `/workspace`. Thư mục home, `~/.ssh`, `.env` của server và mọi thứ khác trên máy không tồn tại với lệnh.
- `.git` của workspace chỉ đọc. File secret trong workspace (`.env`, key, `.ssh`...) có lúc container khởi động bị che bằng file hoặc thư mục rỗng.
- Lệnh chạy bằng user thường, không có capability nào, giới hạn RAM, CPU và số tiến trình, không nhận biến môi trường nào của server (kể cả `AI_API_KEY`), mặc định không có mạng.
- Mỗi lệnh đã duyệt chạy bằng `docker exec`. Lệnh quá `AGENT_COMMAND_TIMEOUT` thì container bị xóa, lệnh sau có container mới. Run kết thúc (xong, lỗi, hủy) thì container bị xóa; file trong workspace vẫn giữ. Container mà server chết để lại được xóa khi server khởi động lại.
- Approval của `run_command` có `payload.sandbox` là `docker` hoặc `host`, để bạn biết lệnh sẽ chạy ở đâu.

```powershell
docker pull python:3.12-slim
$env:AGENT_SANDBOX = "docker"; py -3 main.py
```

Cần biết:

- Máy phải cài Docker (Windows là Docker Desktop) và Docker phải đang chạy. Không có Docker thì server in cảnh báo lúc khởi động, run ghi event `SANDBOX_UNAVAILABLE` và lệnh chạy trên máy này với danh sách lệnh như trên. Đặt `AGENT_SANDBOX_REQUIRE=1` nếu muốn khi đó lệnh bị từ chối.
- Image phải có công cụ project cần. `python:3.12-slim` không có git hay Node; dùng image khác (`AGENT_SANDBOX_IMAGE`) hoặc tự build một image. Kéo image trước (`docker pull`) để lệnh đầu tiên không phải chờ tải.
- Không có mạng thì `pip install`, `npm install` lỗi. Bật bằng `AGENT_SANDBOX_NETWORK=on` khi cần.
- Mỗi run chậm thêm khoảng một giây lúc tạo container.
- Trên Linux, nếu chạy server bằng root, container mặc định chạy bằng `1000:1000`, user này có thể không ghi được vào workspace. Đặt `AGENT_SANDBOX_USER` cho phù hợp.
- Container dùng chung nhân hệ điều hành với máy (Docker Desktop thì là máy ảo của nó), nên không kín tuyệt đối như máy ảo riêng, nhưng chặn được các rủi ro thường gặp.

## Chạy tiếp sau khi server chết

Mỗi bước ghi nhật ký vào SQLite ngay khi có: câu trả lời của model, tool call, quyết định approval và kết quả tool. Nhật ký bị xóa cùng lúc checkpoint của bước được lưu. Server chết giữa bước thì khi khởi động lại run chuyển sang `interrupted`, và Resume chạy tiếp từ chỗ dừng thay vì làm lại cả bước. Database chạy ở chế độ WAL với `synchronous=FULL`, nên mỗi lần ghi đã nằm trên đĩa trước khi chạy tiếp. Đặt `AGENT_DB` trên ổ local, không phải ổ mạng: WAL không dùng được trên ổ mạng (SQLite tự quay về chế độ thường, vẫn an toàn khi crash).

Khi workspace là thư mục gốc của một git repo, server snapshot workspace trước run và sau mỗi bước vào `refs/agent-team/runs/<run_id>`. Snapshot dùng index tạm, nên branch, index và file của bạn không bị đổi; ref này không phải branch nên `git push` thường không đẩy nó lên. Snapshot bỏ qua file trong `.gitignore` và file secret (`.env`, key...). Xóa snapshot của mọi run:

```powershell
git for-each-ref refs/agent-team --format="delete %(refname)" | git update-ref --stdin
```

Bật tự Resume khi khởi động:

```powershell
$env:AGENT_AUTO_RESUME = "1"; py -3 main.py
```

## Giới hạn token mỗi run

`AGENT_MAX_RUN_TOKENS` chặn một run dùng quá nhiều token, ví dụ khi agent lặp tool hoặc đọc file lớn:

```powershell
$env:AGENT_MAX_RUN_TOKENS = "500000"
```

Hệ thống kiểm tra sau mỗi lần gọi model, nên run có thể vượt giới hạn tối đa một lần gọi. Khi chạm giới hạn, tool mà lần gọi đó yêu cầu không được chạy, agent đang chạy có trạng thái `stopped`, run chuyển sang `failed` với event `RUN_ERROR` có `data.reason = "token_limit"`. Ở mock mode, số token là số ước tính.

## Retry, timeout và phát hiện treo

Mỗi lần gọi model bị lỗi tạm thời được thử lại tối đa `AGENT_MAX_RETRIES` lần. Lỗi tạm thời là lỗi mạng, timeout, câu trả lời stream bị cắt giữa chừng, và HTTP 408, 429, 5xx (trừ 501, 505). Lỗi khác như 400, 401, 404 không được thử lại vì gọi lại cũng sẽ lỗi.

Thời gian chờ tăng gấp đôi sau mỗi lần (2, 4, 8 giây...), tối đa `AGENT_RETRY_MAX_DELAY`, cộng một phần ngẫu nhiên để nhiều run không cùng gọi lại một lúc. Nếu server trả header `Retry-After`, hệ thống chờ đúng thời gian đó; nếu server đòi chờ hơn 10 phút thì run dừng luôn. Mỗi lần thử lại có event `MODEL_CALL_RETRY`, và bấm Cancel trong lúc chờ sẽ hủy ngay.

Khi `AGENT_STREAM=1` (mặc định), model trả từng phần câu trả lời. `AGENT_REQUEST_TIMEOUT` lúc này tính khoảng lặng giữa hai lần nhận dữ liệu, nên một bước suy nghĩ hay viết lâu không bị coi là timeout miễn là dữ liệu vẫn đến. Text suy nghĩ của model reasoning (`reasoning_content`) và dòng keep-alive cũng được tính là có tín hiệu.

Dashboard hiện cho agent đang chạy: đang làm gì (gọi model, chạy tool, chờ duyệt, chờ thử lại), số ký tự đã nhận và "tín hiệu cuối N giây trước". Quá `AGENT_STUCK_AFTER` giây không có dữ liệu từ model thì có cảnh báo "có thể bị treo". Chờ duyệt hoặc tool đang chạy không bị tính là treo. Khi tắt streaming, dữ liệu chỉ đến lúc câu trả lời xong, nên câu trả lời dài cũng sẽ hiện cảnh báo này.

## Mock mode

Nếu chưa có base URL hoặc key, hệ thống tự vào mock mode. Có thể ép mock:

```powershell
$env:AGENT_MOCK = "1"
python main.py
```

## Company mode

```powershell
$env:AGENT_MOCK = "0"
$env:COMPANY_AI_BASE_URL = "http://SERVER:PORT/v1"
$env:COMPANY_AI_MODEL = "MODEL_ID_TRONG_CONFIG_VSCODE"
$secureKey = Read-Host "Company AI API key" -AsSecureString
$env:COMPANY_AI_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password
$env:AGENT_WORKSPACE = "workspace-demo"
python main.py
```

## Google Gemini

Gemini có endpoint tương thích OpenAI, nên dùng provider `openai`:

```powershell
$env:AI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
$env:AI_MODEL = "ID_MODEL_GEMINI"
$secureKey = Read-Host "Gemini API key" -AsSecureString
$env:AI_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password
python main.py
```

Base URL này không kết thúc bằng `/v1`; provider vẫn thêm `/chat/completions`. Model Gemini có suy nghĩ trả về chữ ký (thought signature) trong `extra_content.google.thought_signature` của tool call, đôi khi cả trên message. Gemini bắt buộc gửi lại chữ ký này nguyên vẹn trong lịch sử, nếu không sẽ trả HTTP 400 "Function call is missing a thought_signature". `OpenAICompatibleProvider` giữ `extra_content` trên tool call và message đúng như khi nhận (stream hoặc không), step journal lưu lại để Resume, và lần gọi sau gửi trả nguyên văn. Endpoint không gửi trường này thì cũng không nhận lại.

## Chọn workspace

Giai đoạn đầu nên dùng `workspace-demo` hoặc một repo test.

Chỉ trỏ `AGENT_WORKSPACE` vào project thật khi đã kiểm chứng:

- Endpoint hỗ trợ tool calling.
- Approval hiện đúng hành động.
- Developer không sửa ngoài phạm vi.
- Có Git để xem diff và rollback.

Ví dụ:

```powershell
$env:AGENT_WORKSPACE = "D:\Projects\my-app"
```

## Đổi cổng

```powershell
$env:AGENT_PORT = "9000"
python main.py
```

Dashboard khi đó ở `http://127.0.0.1:9000/`.

## Xóa dữ liệu run

Dừng server rồi xóa file database nếu muốn bắt đầu lại:

```powershell
Remove-Item data\agent-team.db
```

Không xóa database khi server đang chạy.
