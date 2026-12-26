# Mô hình Agile Agent Team

## 1. Cấu trúc team

| Primary agent | Subagent | Vai trò chính |
|---|---|---|
| PO | Scrum Master, Requirement Analyst | Giá trị sản phẩm, acceptance criteria, kế hoạch sprint, phân tích requirement |
| Architect | Tech Lead | Kiến trúc, trade-off, kế hoạch triển khai |
| Developer | Researcher, Analyzer, Investigator | Nghiên cứu, phân tích code, điều tra vấn đề, triển khai |
| Tester | Unit Test, Integration Test, System Test | Chiến lược và bằng chứng kiểm thử |
| QA | — | Đánh giá chất lượng cuối và go/no-go |

Tổng cộng có **5 primary agent** và **8 subagent**.

## 2. Trách nhiệm từng vai trò

### PO

- Viết user story.
- Xác định giá trị và phạm vi.
- Đưa acceptance criteria đo được.
- Nêu non-goals để tránh phình phạm vi.

### Scrum Master

- Chia task thành increment nhỏ.
- Xác định owner, dependency, rủi ro và blocker.
- Định nghĩa definition of done.

### Requirement Analyst

- Đọc requirement khách hàng viết bằng chữ, tách thành các câu nhỏ kiểm chứng được (R1, R2, ...).
- Tìm mọi chỗ requirement chưa nói rõ và biến mỗi chỗ thành một câu hỏi cho khách hàng (Q1, Q2, ...), kèm phương án và phương án đề xuất.
- Không tự lấp chỗ trống: điều tự giả định được ghi là giả định.
- Chỉ chạy trong workflow `requirement-analysis`; chỉ đọc workspace.

### Architect

- Đề xuất kiến trúc đơn giản nhất đủ dùng.
- Xác định component, boundary, data flow.
- Nêu trade-off và rủi ro bảo mật/vận hành.

### Tech Lead

- Chuyển kiến trúc thành bước triển khai.
- Xác định interface và module/file có thể thay đổi.
- Đặt review gate và tiêu chuẩn code.

### Researcher

- Tìm fact, API, ví dụ và giới hạn liên quan.
- Tách fact đã kiểm chứng khỏi giả định.
- Chỉ đọc workspace ở v0.1.

### Analyzer

- Phân tích code hiện tại.
- Xác định vùng ảnh hưởng và regression risk.
- Chỉ ra edge case.

### Investigator

- Điều tra bug/hành vi chưa rõ.
- Đưa giả thuyết nguyên nhân và cách kiểm chứng.
- Không kết luận khi chưa có bằng chứng.

### Developer

- Triển khai increment nhỏ nhất đúng yêu cầu.
- Dùng tool đọc/tìm/sửa file và chạy lệnh.
- Ghi file/chạy lệnh phải qua approval.
- Báo cáo file đã đổi và bằng chứng kiểm chứng.

### Unit Test

- Thiết kế test cho hàm/module nhỏ.
- Chạy lệnh test khi được phê duyệt.
- Báo cáo command và kết quả thật.

### Integration Test

- Kiểm tra API và tương tác giữa component.
- Xác định test data và contract cần giữ.

### System Test

- Kiểm tra hành trình người dùng đầu-cuối.
- Đối chiếu acceptance criteria.
- Kiểm tra khởi động, lỗi, log và vận hành cơ bản.

### Tester

- Tổng hợp chiến lược test.
- Phân biệt phần đã test thật với phần mới chỉ là kế hoạch.
- Nêu coverage gap và rủi ro còn lại.

### QA

- Đối chiếu toàn bộ increment với acceptance criteria.
- Xếp defect theo mức độ nghiêm trọng.
- Kết luận `GO`, `GO WITH RISKS` hoặc `NO-GO`.

## 3. Handoff chuẩn

Mỗi agent nên trả handoff gồm:

```markdown
## Kết quả
- ...

## Bằng chứng
- File/tool/test output...

## Giả định
- ...

## Rủi ro / việc còn thiếu
- ...

## Handoff cho agent tiếp theo
- ...
```

Prompt hiện tại yêu cầu Markdown rõ ràng, nhưng chưa ép schema cứng. Version sau có thể chuyển handoff sang JSON schema để dashboard và workflow xử lý đáng tin cậy hơn.

## 4. Quyền tool theo vai trò

| Agent | Đọc/tìm code | Ghi file | Chạy lệnh |
|---|---:|---:|---:|
| PO, Scrum Master, Architect, Tech Lead | Không | Không | Không |
| Researcher, Analyzer, Investigator, Requirement Analyst | Có | Không | Không |
| Developer | Có | Có, cần approval | Có, cần approval |
| Unit/Integration/System Test | Có | Không | Có, cần approval |
| Tester, QA | Có | Không | Không |

Trong workflow `code-review` và `analysis`, mọi agent tham gia đều được cấp tool đọc code và tool git chỉ đọc (`git_diff`, `git_log`, `git_show`); trong `brainstorming` là tool đọc code, `git_log` và `git_show`. Không workflow nào trong ba workflow này có tool ghi file/chạy lệnh. Tool git chỉ chạy khi workspace chính là thư mục gốc của một git repository.

Nguyên tắc: cấp quyền tối thiểu cho từng vai trò. Agent lập kế hoạch không cần quyền sửa code; agent kiểm chứng không nên tự sửa sản phẩm rồi tự đánh giá.

## 5. Cách team xử lý một yêu cầu

Không phải yêu cầu nào cũng cần cả team. Người dùng chọn workflow khi tạo run:

- `feature` — tính năng mới: 13 agent, mọi agent trừ Requirement Analyst (ví dụ bên dưới).
- `bugfix` — sửa lỗi: Investigator → Analyzer → Developer → Unit Test → QA.
- `code-review` — review một thay đổi git: Analyzer → Researcher → Architect → Tech Lead → QA, chỉ đọc. Xem `architecture.md` mục 5 về cách review đi từ diff ra các tính năng liên quan.
- `analysis` — phân tích một lỗi hay hành vi lạ mà không sửa: Analyzer → Researcher → Investigator → Architect → Tech Lead, chỉ đọc. Kết quả là báo cáo gồm bằng chứng, giả thuyết nguyên nhân gốc và ý tưởng sửa.
- `brainstorming` — hỗ trợ lên kế hoạch cho một ý tưởng: PO → (Researcher, Analyzer, Investigator cùng lúc) → Architect → Tech Lead, chỉ đọc. Kết quả là báo cáo gồm ý tưởng feature, công nghệ, kiến trúc, side effect, rủi ro và kế hoạch.
- `requirement-analysis` — phân tích requirement khách hàng viết bằng chữ: Requirement Analyst → (Analyzer, Investigator cùng lúc) → QA → System Test, chỉ đọc. Kết quả là câu hỏi làm rõ để trao đổi với khách hàng, use case và test case dùng cho system test. Xem `requirement-analysis.md`.

Ví dụ workflow `feature` với yêu cầu: “Thêm health check cho API.”

1. PO viết acceptance criteria: endpoint trả trạng thái, có test, không lộ secret.
2. Scrum Master chia việc và definition of done.
3. Architect chọn vị trí endpoint và response shape.
4. Tech Lead xác định file cần sửa và review gate.
5. Researcher kiểm tra convention hiện tại.
6. Analyzer tìm route/test liên quan.
7. Investigator nêu rủi ro như auth, cache, thông tin nhạy cảm.
8. Developer sửa code sau approval và chạy test sau approval.
9. Unit/Integration/System Test kiểm chứng ở ba mức.
10. Tester tổng hợp bằng chứng.
11. QA đưa go/no-go.

## 6. Điểm cần cải tiến dần

- Cho phép PO hỏi lại người dùng khi yêu cầu mơ hồ.
- Tự chọn workflow từ nội dung yêu cầu (hiện người dùng chọn).
- Chạy song song Researcher/Analyzer/Investigator.
- Chạy song song ba nhánh test khi độc lập.
- Thêm vòng lặp sửa lỗi: QA/Test fail → Developer sửa → test lại, có giới hạn số vòng.
- Thêm memory theo project và profile.
- Gắn MCP/skill theo từng vai trò thay vì cấp cho toàn team.
