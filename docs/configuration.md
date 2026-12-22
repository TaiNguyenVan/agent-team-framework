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
| `AGENT_REQUEST_TIMEOUT` | `180` | Timeout một request tới AI, tính bằng giây |
| `AGENT_MAX_RUN_TOKENS` | `0` | Số token tối đa một run được dùng, cộng mọi agent. Chạm mức này thì run dừng với trạng thái `failed`. `0` là không giới hạn |

## Giới hạn token mỗi run

`AGENT_MAX_RUN_TOKENS` chặn một run dùng quá nhiều token, ví dụ khi agent lặp tool hoặc đọc file lớn:

```powershell
$env:AGENT_MAX_RUN_TOKENS = "500000"
```

Hệ thống kiểm tra sau mỗi lần gọi model, nên run có thể vượt giới hạn tối đa một lần gọi. Khi chạm giới hạn, tool mà lần gọi đó yêu cầu không được chạy, agent đang chạy có trạng thái `stopped`, run chuyển sang `failed` với event `RUN_ERROR` có `data.reason = "token_limit"`. Ở mock mode, số token là số ước tính.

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
