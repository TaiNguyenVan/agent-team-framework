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
| `AGENT_WORKSPACE` | `workspace-demo` | Thư mục agent được phép đọc/ghi |
| `AGENT_DB` | `data/agent-team.db` | File SQLite |
| `AGENT_APPROVAL_TIMEOUT` | `3600` | Số giây chờ approval trước khi tự reject |
| `AGENT_MAX_TOOL_STEPS` | `8` | Số vòng tool tối đa cho một agent |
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
