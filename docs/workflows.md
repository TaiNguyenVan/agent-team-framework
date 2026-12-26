# Workflow tự tạo

Ngoài 6 workflow có sẵn (`feature`, `bugfix`, `code-review`, `analysis`, `brainstorming`, `requirement-analysis`), bạn có thể tự khai báo workflow trong file, không cần sửa code. Workflow tự tạo chạy trên cùng engine với workflow có sẵn: cùng duyệt tool, cùng resume, chạy song song, vòng sửa lỗi, `ask_user`, token, timing và báo cáo.

## Bật

Đặt `AGENT_WORKFLOWS` trỏ tới một file `.json` hoặc `.toml`, hoặc một thư mục chứa nhiều file như vậy (đọc theo thứ tự tên file, file đuôi khác bị bỏ qua):

```powershell
# Windows PowerShell
$env:AGENT_WORKFLOWS = "examples\workflows"
py -3 main.py
```

```bash
# macOS / Linux
AGENT_WORKFLOWS=examples/workflows python main.py
# hoặc khi đã cài bằng pip
agent-team serve --workflows examples/workflows
```

Workflow tự tạo hiện trong ô chọn workflow của dashboard (có chữ "tự tạo") và trong `GET /api/workflows` (`"custom": true`, `"source"` là tên file). Tạo run như workflow khác: `{"task": "...", "workflow": "security-review"}`.

File được đọc một lần khi server khởi động. Sửa file thì khởi động lại server. File có lỗi thì server không khởi động và in ra mọi lỗi của file đó, kèm số bước và agent.

Kiểm tra file mà không chạy server:

```bash
agent-team workflows examples/workflows     # hoặc: python -m app.cli workflows examples/workflows
```

Lệnh này in mọi workflow (có sẵn và tự tạo) với thứ tự bước, nhóm song song (`a + b`), vòng sửa lỗi và agent cho kết quả; file lỗi thì in lỗi và trả mã 2. Không có đối số thì dùng `AGENT_WORKFLOWS`.

Ví dụ có sẵn trong repository: [examples/workflows/security-review.json](../examples/workflows/security-review.json) (chỉ đọc, có nhóm song song) và [examples/workflows/quick-fix.toml](../examples/workflows/quick-fix.toml) (có ghi file, có vòng sửa lỗi).

## Định dạng

Chỉ JSON và TOML, vì framework không dùng thư viện ngoài (Python có sẵn `json` và `tomllib`, không có YAML). File được đọc là UTF-8; có BOM (Windows PowerShell 5.1 hay ghi) vẫn được, UTF-16 (`Out-File` mặc định) bị từ chối kèm lời nhắc lưu lại thành UTF-8.

Một file chứa một workflow, hoặc nhiều workflow trong `workflows`:

```json
{
  "id": "security-review",
  "name": "Security review",
  "description": "Read-only security review of the workspace.",
  "read_only": true,
  "result_agent": "qa",
  "steps": [
    {"agent": "analyzer", "title": "Map entry points", "instructions": "...", "tools": ["list_files", "read_file", "search_text", "ask_user"]},
    {"agent": "investigator", "title": "Find weaknesses", "group": "look"},
    {"agent": "researcher", "title": "Check dependencies", "group": "look"},
    {"agent": "qa", "title": "Findings and verdict"}
  ]
}
```

```toml
id = "quick-fix"
name = "Quick fix"

[fix_loop]
fixer = "developer"
gates = ["unit-test", "qa"]

[[steps]]
agent = "developer"
title = "Fix the cause"

[[steps]]
agent = "unit-test"
title = "Regression test"

[[steps]]
agent = "qa"
title = "Check and go/no-go"
```

Nhiều workflow trong một file: `{"workflows": [{...}, {...}]}` với JSON, hoặc `[[workflows]]` và `[[workflows.steps]]` với TOML.

### Trường của workflow

| Trường | Bắt buộc | Ý nghĩa |
|---|---|---|
| `id` | Có | Chữ thường, số, `-`, `_`, tối đa 48 ký tự. Không trùng workflow có sẵn hay workflow tự tạo khác |
| `name` | Không | Tên hiện trên dashboard (mặc định là `id`) |
| `description` | Không | Mô tả, cũng được đưa vào prompt của mọi bước (`# Workflow`) |
| `steps` | Có | Danh sách bước, chạy theo thứ tự |
| `result_agent` | Không | Agent có output thành `result` và báo cáo của run. Mặc định là agent của bước cuối; bắt buộc nếu các bước cuối là một nhóm song song |
| `read_only` | Không | `true`: không bước nào được ghi file hay chạy lệnh (xem bên dưới). Mặc định `false` |
| `requires_target` | Không | `true`: run cần một git `target` như `main...dev`, và workspace phải là gốc của git repository |
| `fix_loop` | Không | `{"fixer": "developer", "gates": ["unit-test", "qa"]}`: gate báo `VERDICT: FAIL` thì quay lại fixer, tối đa `AGENT_MAX_FIX_ATTEMPTS` lần |

### Trường của một bước

| Trường | Bắt buộc | Ý nghĩa |
|---|---|---|
| `agent` | Có | Một trong 14 agent có sẵn: `po`, `scrum-master`, `requirement-analyst`, `architect`, `tech-lead`, `developer`, `researcher`, `analyzer`, `investigator`, `unit-test`, `integration-test`, `system-test`, `tester`, `qa`. Mỗi agent chỉ chạy một bước trong một workflow |
| `title` | Có | Tên bước, cũng là dòng đầu của `# Your stage` trong prompt |
| `instructions` | Không | Hướng dẫn riêng cho bước, thêm vào prompt sau tên bước. Vai trò (system prompt) của agent không đổi |
| `tools` | Không | Tool của bước, chọn trong: `list_files`, `read_file`, `search_text`, `git_diff`, `git_log`, `git_show`, `ask_user`, `write_file`, `run_command`. Không ghi thì dùng tool có sẵn của agent. `[]` là không có tool nào (ngoài tool MCP của agent, nếu có) |
| `group` | Không | Các bước **liền nhau** có cùng `group` chạy cùng lúc (`AGENT_PARALLEL`); mỗi bước trong nhóm chỉ thấy output từ trước nhóm, không thấy output của nhau. Một nhóm cần ít nhất 2 bước |
| `prior_instructions` | Không | Thêm vào hướng dẫn khi run bắt đầu từ phân tích hay kế hoạch có sẵn (`prior` hoặc `continue_from`) |

Tool từ MCP server không ghi trong `tools`: chúng đến từ `AGENT_MCP_CONFIG` (trường `agents` chọn agent nào được dùng), như với workflow có sẵn. Xem [mcp.md](mcp.md).

`ask_user` cho agent hỏi lại bạn một câu khi điểm chưa rõ làm đổi kết quả; run dừng chờ bạn trả lời hoặc bỏ qua trên dashboard, tối đa `AGENT_MAX_QUESTIONS` câu mỗi run. Nên thêm vào `instructions` khi nào được hỏi, như các bước của `analysis` làm.

## An toàn

File workflow chỉ chọn trong những agent và tool đã có; nó không thêm được tool, không đổi được vai trò của agent và không tắt được việc duyệt:

- `write_file`, `run_command` và mọi tool MCP không nằm trong `read_only` của server vẫn chờ bạn duyệt trên dashboard. `run_command` vẫn qua command policy (`AGENT_COMMAND_ALLOW`/`AGENT_COMMAND_DENY`) và Docker sandbox nếu bật.
- Model gọi một tool mà bước không được cấp thì bị từ chối (`Tool not available in this stage`), không hỏi bạn.
- `read_only: true`: liệt kê `write_file` hay `run_command` trong một bước là lỗi file; tool ghi có sẵn của agent (ví dụ của Developer) bị bỏ; chỉ tool MCP trong `read_only` của server được dùng; và `ToolExecutor` từ chối mọi tool cần duyệt trước khi hỏi, kể cả khi bị cấp nhầm. Run chỉ đọc không chờ khoá workspace.
- Workflow chỉ đọc không có `fix_loop` (không có gì để sửa).

## Lỗi thường gặp

Server (hoặc `agent-team workflows`) in mọi lỗi của file một lần, ví dụ:

```
my-flows/review.json: 3 problem(s) in the workflow file:
  - workflow 'review', step 2 (developer): 'write_file' changes the workspace, so a read_only workflow cannot grant it
  - workflow 'review', step 3 (qa): 'title' is required
  - workflow 'review': unknown key(s) 'steps_parallel'; allowed: description, fix_loop, id, name, read_only, requires_target, result_agent, steps
```

Các lỗi được kiểm tra: khoá lạ (gõ nhầm tên trường), agent hay tool không tồn tại, một agent dùng hai lần, `id` trùng hoặc trùng workflow có sẵn, nhóm song song không liền nhau hoặc chỉ một bước, `result_agent` không nằm trong các bước, `fixer` không nằm trong các bước hoặc nằm trong nhóm song song, gate đứng trước fixer, chữ quá dài, JSON/TOML sai cú pháp (kèm dòng và cột), file không phải UTF-8.

## Resume

Run của workflow tự tạo resume được như run khác. Nếu bạn đã sửa file trước khi resume, chỉ phần đầu các bước đã xong mà vẫn khớp agent được dùng lại; bước dở dang có prompt hay tool khác thì journal của nó bị bỏ và bước chạy lại từ đầu. Nếu workflow không còn trong file, run không resume được (`workflow ... no longer exists`).
