# Bảo mật

## Nguyên tắc mặc định

- Server chỉ bind địa chỉ loopback; `AGENT_HOST=0.0.0.0` hoặc IP mạng làm server từ chối khởi động.
- Server chỉ trả lời request có `Host` local và (nếu có) `Origin` local; `POST` phải là JSON. Nhờ vậy trang web khác đang mở trong trình duyệt không gọi được API, kể cả qua DNS rebinding.
- API key chỉ lấy từ biến môi trường.
- API `/health` chỉ báo key đã cấu hình hay chưa, không trả giá trị key.
- Agent chỉ truy cập file trong `AGENT_WORKSPACE`. Symlink trỏ ra ngoài workspace bị bỏ qua khi liệt kê/tìm kiếm và bị chặn khi đọc.
- `write_file` không được ghi vào `.git/` (hook hoặc config có thể làm git chạy chương trình sau này, ngoài approval).
- Approval chỉ được quyết định một lần, và chỉ qua đúng run sở hữu nó.
- Workflow `code-review` chỉ đọc: không có tool ghi file/chạy lệnh, và agent không chạy được tool không được cấp.
- Ghi file và chạy lệnh cần approval.
- Agent lập kế hoạch không có tool sửa code.
- Researcher/Analyzer/Investigator/QA chỉ đọc.
- Mock mode là mặc định khi chưa cấu hình endpoint/key.

## Điều hệ thống chưa bảo vệ được

### Chạy lệnh

`run_command` chạy lệnh thật trong workspace sau approval. Approval là lớp bảo vệ chính. Hãy đọc kỹ command trước khi duyệt, đặc biệt lệnh xóa file, cài package, gọi mạng, sửa Git hoặc truy cập đường dẫn tuyệt đối.

Sandbox đường dẫn chỉ áp dụng cho tool file. Một shell command đã được duyệt vẫn có thể truy cập ngoài workspace theo quyền của user Windows. Version sau nên thêm allowlist lệnh test/build và container/VM sandbox.

### Prompt injection

Code, tài liệu, issue, web page hoặc MCP output có thể chứa chỉ dẫn độc hại nhằm dụ agent chạy tool. Approval gate giảm rủi ro nhưng không loại bỏ hoàn toàn. Không duyệt hành động chỉ vì agent nói nó cần thiết; hãy kiểm tra payload.

### API chưa có authentication

Server từ chối bind địa chỉ không phải loopback. Đừng đưa cổng ra mạng LAN/internet bằng cách khác (port forwarding, reverse proxy, tunnel): mọi tiến trình hoặc người có thể gửi request với `Host` local đều điều khiển được agent, kể cả duyệt `run_command`. Nếu cần truy cập từ máy khác, phải thêm authentication, authorization, HTTPS và audit log trước.

Mọi chương trình đang chạy trên cùng máy vẫn gọi được API. Kiểm tra Host/Origin chỉ chặn trang web trong trình duyệt, không chặn tiến trình local.

### Endpoint AI dùng HTTP

Nếu `COMPANY_AI_BASE_URL` là `http://`, API key và toàn bộ prompt (gồm cả code trong workspace) đi qua mạng không mã hóa. Dùng `https://` nếu endpoint hỗ trợ.

### Review code không tin cậy

Khi chạy `code-review` trên repo của người khác, nội dung diff và code có thể chứa prompt injection. Workflow này chỉ đọc nên không thể sửa file hay chạy lệnh, nhưng output review vẫn có thể bị dẫn dắt; đối chiếu với diff thật trước khi tin kết luận.

### Dữ liệu công ty

- Không gửi config, key, domain/IP nội bộ hoặc log công ty ra ngoài.
- Không đồng bộ database/log/workspace công ty sang máy nhà.
- Chỉ dùng endpoint/key/công cụ theo chính sách công ty.
- Kiểm tra MCP/skill có gửi dữ liệu ra dịch vụ ngoài hay không.

### Secret trong workspace

Agent có thể đọc file trong workspace nếu vai trò được cấp tool đọc. Không đặt `.env`, key hoặc credential trong workspace demo/project mà agent truy cập, trừ khi đã có cơ chế chặn file nhạy cảm. Version sau nên chặn mặc định `.env`, `*.pem`, `*.key`, credential files và thư mục secret.

## Checklist trước khi dùng project thật

- [ ] Chính sách công ty cho phép công cụ và cách dùng endpoint/key này.
- [ ] Workspace là repo Git sạch hoặc có bản sao lưu.
- [ ] Không có secret trong workspace.
- [ ] Đã test approval approve/reject.
- [ ] Đã test Developer chỉ sửa file dự kiến.
- [ ] Đã kiểm tra diff sau run.
- [ ] Chưa cấp MCP/skill có quyền ghi/xóa khi chưa cần.
- [ ] Server vẫn bind localhost.
