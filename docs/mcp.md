# Nối MCP server

Agent có thể dùng tool của MCP server mà không cần sửa code: khai báo server trong một file JSON và đặt `AGENT_MCP_CONFIG` trỏ tới file đó.

```powershell
$env:AGENT_MCP_CONFIG = "C:\work\mcp.json"
$env:GITHUB_TOKEN = "..."   # secret để trong biến môi trường, không ghi vào file
py -3 main.py
```

## File cấu hình

Cùng dạng `mcpServers` mà nhiều MCP client dùng, thêm vài trường của framework:

```json
{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"},
      "agents": ["researcher", "analyzer", "tech-lead"],
      "read_only": ["search_code", "get_file_contents", "list_commits"]
    },
    "docs": {
      "url": "https://mcp.example.com/mcp",
      "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"},
      "read_only": ["search"]
    }
  }
}
```

| Trường | Mặc định | Ý nghĩa |
|---|---|---|
| `command`, `args` | | Chạy server như một tiến trình và nói chuyện qua stdin/stdout (stdio) |
| `url` | | Hoặc gọi server qua Streamable HTTP. Một server có `command` hoặc `url`, không có cả hai |
| `env` | `{}` | Biến môi trường thêm cho tiến trình server |
| `headers` | `{}` | Header HTTP, ví dụ `Authorization` |
| `agents` | `["*"]` | Agent nào được dùng tool của server này. `*` là mọi agent |
| `read_only` | `[]` | Tool chỉ đọc: không cần duyệt và được dùng trong workflow chỉ đọc như `code-review` |
| `tools` | Tất cả | Chỉ đưa các tool này cho agent |
| `cwd` | Workspace | Thư mục chạy của server stdio |
| `timeout_seconds` | `60` | Thời gian tối đa của một lần gọi |
| `enabled` | `true` | `false` để tạm tắt server |
| `allow_unsandboxed` | `false` | Xem phần Docker sandbox bên dưới |

File phải là UTF-8; có BOM cũng được (Windows PowerShell 5.1 hay ghi kiểu này). File UTF-16, như `Out-File` ghi mặc định, bị từ chối kèm lời nhắn lưu lại bằng UTF-8.

`${TÊN}` trong `env` và `headers` được thay bằng biến môi trường của server, nên token không phải nằm trong file.

## Agent thấy gì

Tool của server `github` tên `search_code` hiện với model là `mcp__github__search_code`, mô tả bắt đầu bằng `[MCP server github]`. Server được khởi động lần đầu một agent cần tool của nó (event `MCP_SERVER_STARTED`) và chạy tiếp cho tới khi tắt dashboard. Server không khởi động được thì bước đó chạy không có tool của nó (event `MCP_SERVER_FAILED`), và được thử lại sau 60 giây. Server stdio bị chết được khởi động lại ở lần gọi sau.

`GET /api/mcp` cho biết từng server đang chạy, chưa chạy hay lỗi, và có những tool nào.

## Duyệt và bảo vệ

- **Mọi tool MCP đều phải duyệt**, trừ tool liệt kê trong `read_only`. Server tự mô tả tool của nó, kể cả gợi ý "chỉ đọc", nên chỉ file cấu hình của bạn mới đánh dấu được tool nào an toàn. Thẻ duyệt hiện server, tên tool và tham số.
- Workflow chỉ đọc (`code-review`, `analysis`, `brainstorming`, `requirement-analysis`) chỉ nhận tool `read_only`.
- Sau khi server dashboard chết, Resume không tự chạy lại một tool MCP cần duyệt đã được duyệt mà chưa ghi được kết quả: nó hỏi lại như `run_command`, vì tool có thể đã chạy.
- **Docker sandbox:** MCP server chạy trên máy này, không trong container của run. Với `AGENT_SANDBOX=docker` và `AGENT_SANDBOX_REQUIRE=1`, tool MCP cần duyệt bị từ chối trước khi hỏi duyệt, trừ khi server có `"allow_unsandboxed": true`.
- Server stdio nhận cùng môi trường như `run_command`: biến trông như secret (`AI_*`, `ANTHROPIC_API_KEY`, tên có `TOKEN`, `SECRET`...) bị bỏ. Server cần secret nào thì đưa qua `env`.
- Kết quả tool bị cắt ở 20.000 ký tự. Ảnh và dữ liệu nhị phân không được gửi cho model.

MCP server chạy với quyền của bạn và có thể đọc, ghi ngoài workspace hoặc gọi mạng. Kiểm tra server trước khi thêm, cho mỗi agent chỉ server nó cần, và giữ `read_only` cho tool thật sự chỉ đọc.

## Chưa hỗ trợ

- Resource, prompt và sampling của MCP: chỉ dùng tool.
- Transport SSE cũ (trước Streamable HTTP) và OAuth: dùng `headers` với token có sẵn.
