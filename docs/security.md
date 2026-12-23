# Bảo mật

## Nguyên tắc mặc định

- Server chỉ bind địa chỉ loopback; `AGENT_HOST=0.0.0.0` hoặc IP mạng làm server từ chối khởi động.
- Server chỉ trả lời request có `Host` local và (nếu có) `Origin` local; `POST` phải là JSON. Nhờ vậy trang web khác đang mở trong trình duyệt không gọi được API, kể cả qua DNS rebinding.
- API key chỉ lấy từ biến môi trường.
- API `/health` chỉ báo key đã cấu hình hay chưa, không trả giá trị key.
- Agent chỉ truy cập file trong `AGENT_WORKSPACE`. Symlink trỏ ra ngoài workspace bị bỏ qua khi liệt kê/tìm kiếm và bị chặn khi đọc.
- `write_file` không được ghi vào `.git/` (hook hoặc config có thể làm git chạy chương trình sau này, ngoài approval). Đường dẫn được kiểm tra trước khi hỏi duyệt, nên không bao giờ có approval cho một lần ghi sẽ bị từ chối.
- Thẻ duyệt `write_file` hiện diff so với file hiện tại. Với file secret (`.env`, key...), nội dung cũ không được đưa vào diff hay lưu vào database, chỉ hiện nội dung mới.
- Approval chỉ được quyết định một lần, và chỉ qua đúng run sở hữu nó.
- Workflow `code-review`, `analysis` và `brainstorming` chỉ đọc: không có tool ghi file/chạy lệnh, agent không chạy được tool không được cấp, và `ToolExecutor(read_only=True)` từ chối mọi tool cần approval trước khi hỏi.
- Ghi file và chạy lệnh cần approval.
- Tool file không đọc file secret và bỏ chúng khỏi kết quả liệt kê, tìm kiếm, `git_diff`, `git_show` (xem mục Secret trong workspace).
- `run_command` không truyền cho lệnh các biến môi trường trông như secret, gồm API key của endpoint AI.
- `run_command` chỉ chạy chương trình trong danh sách cho phép, không chạy shell, công cụ mạng hay lệnh đẩy dữ liệu đi (`git push`, `npm publish`), không đụng `.git`, và luôn chạy trong workspace. Lệnh bị chặn không được đưa lên để duyệt.
- `AGENT_SANDBOX=docker` chạy lệnh trong container riêng của run: chỉ thấy workspace, `.git` chỉ đọc, file secret bị che, user thường, giới hạn RAM/CPU/tiến trình, không mạng, không biến môi trường của server.
- `AGENT_MAX_RUN_TOKENS` có thể dừng run khi dùng quá số token cho phép.
- Agent lập kế hoạch không có tool sửa code.
- Researcher/Analyzer/Investigator/QA chỉ đọc.
- Mock mode là mặc định khi chưa cấu hình endpoint/key.

## Điều hệ thống chưa bảo vệ được

### Chạy lệnh

`run_command` chạy lệnh thật trong workspace sau approval. Approval là lớp bảo vệ chính. Hãy đọc kỹ command trước khi duyệt, đặc biệt lệnh xóa file, cài package, gọi mạng, sửa Git hoặc truy cập đường dẫn tuyệt đối.

Khi không dùng Docker, lệnh chạy trên máy với quyền của user Windows. Danh sách lệnh chặn shell, công cụ mạng và tham số trỏ ra ngoài workspace, nhưng chỉ kiểm tra trên chữ của lệnh: một chương trình được phép như `python -c "..."`, `node -e`, `npm run` hay một test script vẫn có thể đọc file ngoài workspace, kể cả file secret mà tool file chặn, và gọi mạng. Nên bật `AGENT_SANDBOX=docker` khi trỏ `AGENT_WORKSPACE` tới project thật.

Với Docker sandbox, lệnh không thấy gì ngoài workspace, nhưng vẫn sửa, xóa được file trong workspace và đọc được file trong đó trừ file secret đã che lúc container khởi động (file secret tạo sau đó thì không bị che). Container dùng chung nhân hệ điều hành với máy (với Docker Desktop là máy ảo của nó), nên không kín như máy ảo riêng. Bật mạng (`AGENT_SANDBOX_NETWORK=on`) thì lệnh gửi được dữ liệu trong workspace ra ngoài.

Sau khi server chết, Resume không tự chạy lại một `run_command` đã duyệt mà chưa ghi được kết quả, vì lệnh có thể đã chạy một phần hoặc toàn bộ. Approval mới hiện `resume_note`; chỉ duyệt nếu chạy lại lệnh đó là an toàn.

Snapshot workspace lưu nội dung file vào object của git repo trong workspace, dưới `refs/agent-team/`. File secret (`.env`, key...) và file trong `.gitignore` không được lưu. Đừng `git push --mirror` repo này nếu không muốn đẩy cả các snapshot đó.

Lệnh không nhận các biến môi trường có tên bắt đầu bằng `AI_` hoặc `COMPANY_AI_`, kết thúc bằng `_KEY`, hoặc chứa `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`, `CREDENTIAL`, `APIKEY`, `API_KEY`. Các biến khác như `PATH` vẫn được giữ. Secret có tên khác vẫn lọt qua, nên đừng để secret trong biến môi trường của server nếu không cần.

### MCP server

MCP server khai báo trong `AGENT_MCP_CONFIG` chạy với quyền của bạn, ngoài workspace và ngoài Docker sandbox. Tool MCP phải duyệt trừ khi bạn liệt kê nó trong `read_only`; hãy chỉ liệt kê tool thật sự chỉ đọc. Server stdio không nhận biến môi trường trông như secret, trừ biến bạn đưa qua `env`. Với `AGENT_SANDBOX_REQUIRE=1`, tool MCP cần duyệt bị từ chối trừ khi server có `allow_unsandboxed`. Xem [mcp.md](mcp.md).

### Prompt injection

Code, tài liệu, issue, web page hoặc MCP output có thể chứa chỉ dẫn độc hại nhằm dụ agent chạy tool. Approval gate giảm rủi ro nhưng không loại bỏ hoàn toàn. Không duyệt hành động chỉ vì agent nói nó cần thiết; hãy kiểm tra payload.

### API chưa có authentication

Server từ chối bind địa chỉ không phải loopback. Đừng đưa cổng ra mạng LAN/internet bằng cách khác (port forwarding, reverse proxy, tunnel): mọi tiến trình hoặc người có thể gửi request với `Host` local đều điều khiển được agent, kể cả duyệt `run_command`. Nếu cần truy cập từ máy khác, phải thêm authentication, authorization, HTTPS và audit log trước.

Mọi chương trình đang chạy trên cùng máy vẫn gọi được API. Kiểm tra Host/Origin chỉ chặn trang web trong trình duyệt, không chặn tiến trình local.

### Endpoint AI dùng HTTP

Nếu `COMPANY_AI_BASE_URL` là `http://`, API key và toàn bộ prompt (gồm cả code trong workspace) đi qua mạng không mã hóa. Dùng `https://` nếu endpoint hỗ trợ.

### Review code không tin cậy

Phần việc có sẵn (`prior`, `continue_from`) cũng là dữ liệu vào cho model: một kết quả cũ chứa nội dung lấy từ code có thể chứa prompt injection. Agent được dặn coi mọi nhận định trong đó là chưa kiểm chứng, và workflow chỉ đọc vẫn không sửa được gì. Câu trả lời `ask_user` là lời của bạn và đi thẳng vào prompt.

Khi chạy `code-review` trên repo của người khác, nội dung diff và code có thể chứa prompt injection. Workflow này chỉ đọc nên không thể sửa file hay chạy lệnh, nhưng output review vẫn có thể bị dẫn dắt; đối chiếu với diff thật trước khi tin kết luận.

### Dữ liệu công ty

- Không gửi config, key, domain/IP nội bộ hoặc log công ty ra ngoài.
- Không đồng bộ database/log/workspace công ty sang máy nhà.
- Chỉ dùng endpoint/key/công cụ theo chính sách công ty.
- Kiểm tra MCP/skill có gửi dữ liệu ra dịch vụ ngoài hay không.

### Secret trong workspace

Tool file chặn mặc định các file và thư mục sau (không phân biệt hoa thường, kể cả khi đi qua symlink):

- `.env` và `.env.*`, trừ mẫu `.env.example`, `.env.sample`, `.env.template`, `.env.dist`
- `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.keystore`, `*.kdbx`
- `id_rsa`, `id_dsa`, `id_ecdsa`, `id_ed25519`, `.netrc`, `_netrc`, `.pgpass`, `.pypirc`, `.npmrc`, `.git-credentials`, `.htpasswd`
- mọi file trong `.ssh`, `.aws`, `.azure`, `.gnupg`, `.kube`

`read_file` báo lỗi với các file này; `list_files`, `search_text`, `git_diff` và `git_show` bỏ qua chúng. Riêng git tool cũng bỏ qua các file mẫu `.env.*`. Danh sách nằm trong `app/tools.py` (`SECRET_DIRS`, `SECRET_FILE_NAMES`, `SECRET_SUFFIXES`). Secret nằm trong file có tên khác (ví dụ `config.json`) vẫn đọc được, nên vẫn không nên để credential trong workspace.

## Checklist trước khi dùng project thật

- [ ] Chính sách công ty cho phép công cụ và cách dùng endpoint/key này.
- [ ] Workspace là repo Git sạch hoặc có bản sao lưu.
- [ ] Không có secret trong workspace.
- [ ] Đã test approval approve/reject.
- [ ] Đã test Developer chỉ sửa file dự kiến.
- [ ] Đã kiểm tra diff sau run.
- [ ] Chưa cấp MCP/skill có quyền ghi/xóa khi chưa cần.
- [ ] Server vẫn bind localhost.
