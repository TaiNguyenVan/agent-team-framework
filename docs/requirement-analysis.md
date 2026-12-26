# Phân tích requirement

Workflow `requirement-analysis` nhận một requirement khách hàng viết bằng chữ và trả về một tài liệu dùng cho hai việc:

1. Trao đổi với khách hàng: requirement được tách thành các câu nhỏ kiểm chứng được (R1, R2, ...), mỗi chỗ còn mơ hồ thành một câu hỏi (Q1, Q2, ...) kèm lý do cần hỏi, các phương án và phương án đề xuất.
2. Kiểm thử hệ thống: các use case (UC-01, ...) và bảng test case (TC-01, ...) có input cụ thể và kết quả mong đợi chính xác. Test case nào phụ thuộc câu hỏi chưa trả lời thì ghi kết quả theo phương án đề xuất và ghi mã câu hỏi ở cột `Question`, nên khi khách hàng trả lời bạn biết ngay test nào phải sửa.

Workflow chỉ đọc: không bước nào được ghi file hay chạy lệnh. Workspace chỉ được đọc để xem sản phẩm hiện làm gì (nếu có code, spec hay tài liệu của tính năng đó).

## Các bước

| Bước | Agent | Làm gì |
|---|---|---|
| 1 | Requirement Analyst (agent mới, dưới PO) | Tách requirement thành R1, R2, ...; thuật ngữ cần định nghĩa; phạm vi; câu hỏi làm rõ Q1, Q2, ... (vì sao cần hỏi, 2-4 phương án, phương án đề xuất, ảnh hưởng tới R nào); giả định |
| 2a | Analyzer (cùng lúc với 2b) | Sản phẩm hiện làm gì với từng R và Q, có file:line; không có code liên quan thì ghi một dòng |
| 2b | Investigator (cùng lúc với 2a) | Edge case cho từng R: biên, input rỗng/sai, lồng nhau, lỗi, độ chính xác, định dạng, phi chức năng; câu hỏi mới N1, N2, ... |
| 3 | QA | Gộp câu hỏi thành một danh sách, viết acceptance criteria (Given / When / Then) và các điều kiện cần test cho từng R |
| 4 | System Test | Tài liệu cuối: Summary, Requirement statements, Clarifying questions, Assumptions, Use cases, Test cases, Traceability, Open items |

Nội dung được viết theo ngôn ngữ của requirement (requirement tiếng Việt thì tài liệu tiếng Việt); tên mục, tên cột và mã (R1, Q1, UC-01, TC-01) giữ nguyên để đọc lại được bằng máy.

Requirement Analyst chỉ dùng `ask_user` khi không biết requirement nói về sản phẩm hay màn hình nào; câu hỏi dành cho khách hàng nằm trong danh sách Q, không hỏi bạn trong lúc chạy.

## Chạy

Trên dashboard: dán requirement vào ô yêu cầu, chọn workflow **Requirement analysis**, bấm chạy. Kết quả hiện ở phần Kết quả và tải được dạng `.md`.

Qua API:

```bash
curl -s -X POST http://127.0.0.1:8765/api/runs \
  -H "Content-Type: application/json" \
  -d '{"task": "Tính năng calculator của app cần hỗ trợ thứ tự: trong ngoặc trước rồi mới tới nhân chia cộng trừ.", "workflow": "requirement-analysis"}'
```

Khi run xong:

- `GET /api/runs/{id}/report`: cả tài liệu, Markdown.
- `GET /api/runs/{id}/test-cases.csv`: bảng test case dạng CSV (UTF-8 có BOM nên Excel hiện đúng tiếng Việt). Ô bắt đầu bằng `=`, `+`, `-`, `@` được thêm dấu `'` ở đầu, để Excel không coi input như `-3+4` là công thức.
- `GET /api/runs/{id}/test-cases.json`: cùng bảng đó dạng JSON (`columns`, `test_cases`).

Hai đường dẫn test case trả 404 khi kết quả không có bảng test case (ví dụ run của workflow khác). Bảng được tìm dưới mục `Test cases` (hoặc `Ca kiểm thử`), là bảng có cột đầu `ID` và các dòng bắt đầu bằng `TC-`.

Chạy với Gemini miễn phí qua endpoint tương thích OpenAI:

```powershell
$env:AI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
$env:AI_API_KEY = "<key của bạn>"
$env:AI_MODEL = "gemini-2.5-flash"
py -3 main.py
```

Workflow có 5 bước nên khoảng 6 tới 10 lần gọi model mỗi run; bản miễn phí có giới hạn số lần gọi mỗi phút, lỗi 429 được tự gọi lại theo `Retry-After`.

## Sau khi khách hàng trả lời

Bấm "Chạy tiếp từ kết quả này" trên run cũ (API: `continue_from`), hoặc dán tài liệu cũ vào "Phân tích hoặc kế hoạch có sẵn" (API: `prior`), và ghi câu trả lời của khách hàng vào ô yêu cầu, ví dụ "Q1: chỉ ngoặc tròn. Q3: chia cho 0 báo lỗi Không chia được cho 0". Requirement Analyst đánh dấu từng câu hỏi ANSWERED, STILL OPEN hoặc NO LONGER NEEDED, và tài liệu mới có mục "Changes since the earlier analysis" liệt kê test case nào đổi kết quả mong đợi.

## Ví dụ: calculator có ngoặc

Requirement: "Tính năng calculator của app cần hỗ trợ thứ tự: trong ngoặc trước rồi mới tới nhân chia cộng trừ."

Dưới đây là một ví dụ viết tay cho thấy dạng tài liệu mà workflow nhắm tới, rút gọn (một run thật thường dài hơn và nội dung phụ thuộc model):

### Requirement statements

- R1: Biểu thức trong ngoặc được tính trước phần bên ngoài ("trong ngoặc trước").
- R2: Ngoài ngoặc, nhân và chia được tính trước cộng và trừ ("rồi mới tới nhân chia cộng trừ").
- R3: Kết quả hiện cho người dùng sau khi tính xong biểu thức (ngầm hiểu, cần xác nhận).

### Clarifying questions

| ID | Question | Why it matters | Options | Proposed default | Affects |
|---|---|---|---|---|---|
| Q1 | Loại ngoặc nào được hỗ trợ? | Quyết định parser và bộ test | Chỉ `( )` / thêm `[ ]` và `{ }` | Chỉ `( )` | R1 |
| Q2 | Ngoặc lồng nhau, ví dụ `((2+3)*4)`, có được không, tối đa mấy tầng? | Lồng nhau là case khó nhất | Không giới hạn / tối đa N tầng | Không giới hạn trong độ dài biểu thức | R1 |
| Q3 | Nhân và chia cùng mức thì tính trái sang phải? `8/4*2` là 4 hay 1? | Hai cách cho hai kết quả khác nhau | Trái sang phải / chia trước | Trái sang phải (như toán học thông thường) | R2 |
| Q4 | Ngoặc thiếu hoặc thừa (`(2+3`, `2+3)`) thì làm gì? | Cần thông báo lỗi cụ thể | Báo lỗi / tự đóng ngoặc | Báo lỗi, không tính | R1 |
| Q5 | Ngoặc rỗng `()` thì sao? | Không có giá trị để tính | Báo lỗi / coi là 0 | Báo lỗi | R1 |
| Q6 | `2(3+4)` có hiểu là `2*(3+4)` không? | Nhân ngầm thường bị hiểu khác nhau | Có / báo lỗi | Báo lỗi | R1, R2 |
| Q7 | Số âm và dấu trừ một ngôi: `-(2+3)`, `2*-3`? | Ảnh hưởng thứ tự tính | Hỗ trợ / không | Hỗ trợ | R2 |
| Q8 | Chia cho 0, kể cả `5/(2-2)`? | Cần kết quả hoặc lỗi rõ ràng | Báo lỗi / Infinity | Báo lỗi "Không chia được cho 0" | R2 |
| Q9 | Số thập phân, dấu chấm hay dấu phẩy, làm tròn mấy chữ số? | `0.1+0.2` và định dạng theo vùng | Chấm / phẩy theo vùng; N chữ số | Dấu chấm, tối đa 10 chữ số, bỏ số 0 thừa | R3 |
| Q10 | Có lũy thừa, phần trăm hay phép khác không? | Thứ tự với các phép này chưa được nói | Không / có, thứ tự ... | Không trong phạm vi | R2 |

### Use cases

- UC-01 Tính biểu thức hợp lệ: người dùng nhập biểu thức có ngoặc và bấm `=`, app hiện kết quả theo R1-R3.
- UC-02 Biểu thức không hợp lệ: ngoặc thiếu/thừa/rỗng, ký tự lạ, nhân ngầm; app báo lỗi và không hiện kết quả.
- UC-03 Lỗi khi tính: chia cho 0, kể cả khi số chia là kết quả trong ngoặc.

### Test cases

| ID | Use case | Requirement | Question | Type | Preconditions | Input / steps | Expected result | Priority |
|---|---|---|---|---|---|---|---|---|
| TC-01 | UC-01 | R1 | - | positive | Màn hình calculator đang mở | `2*(3+4)` | 14 | high |
| TC-02 | UC-01 | R2 | - | positive | | `2+3*4` | 14 | high |
| TC-03 | UC-01 | R1, R2 | - | positive | | `(2+3)*4` | 20 | high |
| TC-04 | UC-01 | R1 | Q2 | positive | | `((1+2)*(3+4))/7` | 3 | high |
| TC-05 | UC-01 | R2 | Q3 | boundary | | `8/4*2` | 4 | high |
| TC-06 | UC-01 | R2 | Q3 | boundary | | `10-4-3` | 3 | medium |
| TC-07 | UC-01 | R2 | Q7 | positive | | `-(2+3)*2` | -10 | medium |
| TC-08 | UC-01 | R3 | Q9 | boundary | | `0.1+0.2` | 0.3 | medium |
| TC-09 | UC-02 | R1 | Q4 | error | | `(2+3` | Báo lỗi ngoặc chưa đóng, không hiện kết quả | high |
| TC-10 | UC-02 | R1 | Q4 | error | | `2+3)` | Báo lỗi ngoặc thừa | high |
| TC-11 | UC-02 | R1 | Q5 | error | | `()` | Báo lỗi biểu thức rỗng | medium |
| TC-12 | UC-02 | R1 | Q6 | negative | | `2(3+4)` | Báo lỗi thiếu phép tính | medium |
| TC-13 | UC-02 | R1 | Q1 | negative | | `[2+3]*4` | Báo lỗi ký tự không hỗ trợ | medium |
| TC-14 | UC-03 | R2 | Q8 | error | | `5/(2-2)` | Báo lỗi "Không chia được cho 0" | high |

### Traceability

- R1: TC-01, TC-03, TC-04, TC-09 tới TC-13
- R2: TC-02, TC-03, TC-05, TC-06, TC-07, TC-14
- R3: TC-08
- Q3 mở: kết quả của TC-05, TC-06 đổi nếu khách hàng chọn chia trước.
