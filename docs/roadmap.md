# Roadmap

## v0.1 — Bộ khung chạy được

Đã có:

- Agile team 5 primary + 8 subagent
- Workflow tuần tự
- Mock provider
- OpenAI-compatible provider
- Tool file/shell có approval
- SQLite run/event/approval
- HTTP API + SSE event stream
- Dashboard tối thiểu
- README, architecture, agent team, API, code guide, configuration, security
- Unit test cơ bản

## v0.2 — Company profile thật

Mục tiêu: dùng hằng ngày ở công ty một cách an toàn.

- Kiểm chứng endpoint DeepSeek: chat, streaming, tool calling, context limit. (Provider đã hỗ trợ streaming và tự quay về không streaming; còn cần thử trên endpoint thật.)
- Retry khi gọi model lỗi tạm thời. (Đã có.)
- Thêm cấu hình profile Company rõ ràng.
- Chặn đọc file secret mặc định. (Đã có cho tool file và git tool.)
- Allowlist lệnh build/test thường dùng. (Đã có, cùng Docker sandbox tùy chọn cho `run_command`.)
- Hiển thị diff trước/sau khi Developer sửa file. (Đã có: thẻ duyệt `write_file` hiện diff so với file hiện tại.)
- Nối MCP công ty từng server một. (Đã có MCP client: khai báo server trong `AGENT_MCP_CONFIG`, xem [mcp.md](mcp.md).)
- Nạp skill công ty theo vai trò.
- Lưu log/session riêng trong môi trường công ty.

Tiêu chí xong: một task nhỏ thật đi hết PO → QA, có diff, test evidence và approval rõ ràng.

## v0.3 — Dashboard và AG-UI

Mục tiêu: thay dashboard tối thiểu bằng Agent Tree Dashboard đã chốt.

- Adapter dịch event nội bộ sang AG-UI.
- Agent tree có đường nối primary/subagent.
- Inspector cho từng agent: output, tool call, shared state.
- Approval card rõ payload và rủi ro.
- Session tabs, pause/stop/new task. (Đã có danh sách run gần đây, Resume, heartbeat và cảnh báo treo.)
- Log/output cuộn trong panel, toàn trang vừa một màn hình desktop.

## v0.4 — Home profile

Mục tiêu: dùng cùng team ở nhà với Claude API key.

- Anthropic/Claude provider. (Đã có: `AI_PROVIDER=anthropic` hoặc từng agent qua `AGENT_MODELS`.)
- Profile Home tách workspace/log/memory/credential khỏi Company.
- Chọn profile khi tạo run.
- Theo dõi chi phí ước tính. (Số token theo agent và theo run đã có trên dashboard.)
- Không fallback tự động từ Company sang Home hoặc ngược lại.

## v0.5 — Workflow thông minh hơn

Đã có (làm sớm):

- Workflow profile do người dùng chọn: `feature`, `bugfix`, `code-review`, `analysis`, `brainstorming`.
- Workflow chỉ báo cáo, không sửa: `analysis` (nguyên nhân gốc, ý tưởng sửa) và `brainstorming` (ý tưởng, công nghệ, kiến trúc, side effect, kế hoạch).
- Code review chỉ đọc, đọc diff git rồi mở rộng ra caller, tính năng liên quan, test và kiến trúc.
- Vòng lặp Developer sửa lỗi khi test/QA báo `VERDICT: FAIL`, tối đa `AGENT_MAX_FIX_ATTEMPTS` lần (workflow `feature` và `bugfix`).

Còn lại:

- Tự chọn workflow từ nội dung yêu cầu.

- Chạy song song Researcher/Analyzer/Investigator. (Đã có.)
- Chạy song song Unit/Integration/System Test khi độc lập. (Đã có, cùng khóa workspace giữa các run.)
- PO hỏi lại khi yêu cầu mơ hồ.
- Handoff có JSON schema.
- Memory theo project.
- Model routing theo vai trò và độ khó. (Theo vai trò đã có: `AGENT_MODELS`. Theo độ khó chưa có.)

## v1.0 — Dùng ổn định

- Authentication nếu mở API ngoài localhost.
- Audit log đầy đủ.
- Khôi phục run sau restart. (Đã có: run dở chuyển sang `interrupted`, Resume chạy tiếp từ giữa bước dở nhờ nhật ký bước, snapshot workspace bằng git, tùy chọn tự Resume.)
- Quản lý session/project/profile.
- Báo cáo token, thời gian, chi phí và chất lượng. (Token, thời gian và tokens/s từng lần gọi model/tool đã có trên dashboard. Eval chất lượng trên câu trả lời đã ghi lại đã có: `python -m app.evals`, xem [evals.md](evals.md).)
- Bộ test tích hợp với provider giả lập tool calling.
- Đóng gói Windows dễ chạy, ví dụ script khởi động hoặc executable.
