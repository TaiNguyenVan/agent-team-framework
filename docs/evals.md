# Eval chất lượng

Eval đo xem team làm việc tốt tới đâu với một model và bộ prompt, để biết đổi model hay sửa prompt làm kết quả tốt lên hay tệ đi. Nó chạy vài task mẫu có tiêu chí, trên câu trả lời model **đã ghi lại** (recording), nên chạy lại bao nhiêu lần cũng không tốn token và chạy được trong CI.

## Cách dùng

```powershell
# 1. Ghi lại: chạy mọi task mẫu với model đang cấu hình (AI_BASE_URL, AI_API_KEY, AI_MODEL)
#    và lưu câu trả lời vào evals/recordings/<label>/
py -3 -m app.evals --record deepseek-coder-v1

# 2. Chấm điểm: phát lại mọi recording, không gọi model
py -3 -m app.evals

# Chỉ một label hoặc một case, ghi báo cáo JSON, báo lỗi nếu điểm dưới 80%
py -3 -m app.evals --label deepseek-coder-v1 --case bugfix-average --json report.json --fail-under 0.8
```

Ghi lại tốn token thật: mỗi case là một run đầy đủ. Khi có `AGENT_MODELS`, agent nào được chuyển sang model khác thì được ghi bằng model đó, và dòng của nó trong recording ghi `provider:model`; các agent còn lại dùng model mặc định. Label nên nói rõ model và phiên bản prompt, ví dụ `qwen2.5-coder-prompt2`. Ghi một label mới mỗi khi đổi model hoặc prompt rồi so với label cũ.

Báo cáo cho mỗi label:

- **score**: tỷ lệ tiêu chí đạt, trên mọi case.
- **VERDICT lines**: bao nhiêu bước test và QA (gate của vòng sửa lỗi) kết thúc bằng dòng `VERDICT: PASS` hoặc `VERDICT: FAIL`. Đây là số cho biết model có làm theo `VERDICT_INSTRUCTION` đều không; `NO-GO` không có dòng VERDICT không được tính.
- token, số lần gọi model, số lần vòng sửa lỗi quay lại Developer.
- **drift**: số lần gọi mà prompt khác với lúc ghi. Câu trả lời ghi lại vẫn được dùng, nhưng điểm lúc đó là điểm của prompt cũ.

## Task mẫu

Mỗi case là một file `evals/cases/<id>.json`:

| Trường | Ý nghĩa |
|---|---|
| `id` | Tên case, cũng là tên file recording |
| `workflow` | `feature`, `bugfix` hoặc `code-review` |
| `task` | Yêu cầu gửi cho team |
| `files` | File tạo sẵn trong workspace tạm, `đường dẫn: nội dung` |
| `changes` | File ghi đè rồi commit thành commit thứ hai, để review `HEAD~1...HEAD`. Có `changes` hoặc `target` thì workspace là một git repo |
| `target` | Git target cho `code-review` |
| `approve` | `writes` (mặc định: duyệt ghi file, từ chối `run_command`), `all` hoặc `none` |
| `criteria` | Danh sách tiêu chí, xem dưới |
| `timeout_seconds` | Hủy run sau số giây này, mặc định 300 |

Tiêu chí (`type`), mỗi tiêu chí có thể có `name` để báo cáo dễ đọc:

| `type` | Đạt khi |
|---|---|
| `run_status` | Run kết thúc với `equals` (mặc định `completed`) |
| `verdict_lines` | Mọi gate (hoặc các agent trong `agents`) kết thúc bằng dòng VERDICT |
| `output_matches` | Output của `agent` khớp regex `pattern` |
| `output_excludes` | Không output nào (hoặc output của `agent`) khớp `pattern` |
| `file_contains` | File `path` trong workspace sau run tồn tại và khớp `pattern` (nếu có) |
| `tool_called` | `agent` (hoặc bất kỳ agent nào) gọi `tool` ít nhất `min` lần (mặc định 1) |
| `max_tokens` | Run dùng không quá `value` token |
| `max_fix_attempts` | Vòng sửa lỗi quay lại không quá `value` lần |

Ba case có sẵn: `feature-greeting` (feature nhỏ qua cả team), `bugfix-average` (sửa chia cho 0) và `review-sql` (review một thay đổi có SQL injection).

## Recording

Recording là file JSON Lines, mỗi dòng một câu trả lời của model: agent, nội dung, tool call, token, model và dấu vân tay (hash) của request. Câu trả lời được ghép với request theo agent và thứ tự: lần gọi thứ ba của Developer nhận câu trả lời thứ ba đã ghi của Developer. Chỉ câu trả lời được lưu, prompt thì không, nên recording không chứa nội dung file của workspace. Dù vậy hãy đọc lại recording trước khi commit, vì câu trả lời của model có thể trích lại những gì nó đã đọc.

`evals/recordings/mock/` được ghi từ mock provider để test và CI có dữ liệu chạy. Mock không làm việc thật, nên điểm của nó thấp là đúng; đó không phải điểm của một model.

Ghi lại run bình thường trên dashboard: đặt `AGENT_RECORD=đường/dẫn.jsonl` trước khi chạy server. `AGENT_REPLAY=đường/dẫn.jsonl` thì server trả lời mọi lần gọi model từ file đó, không gọi model thật.

## Trong CI

GitHub Actions chạy `python -m app.evals` sau test, trên recording đã commit. Test `EvalTests` kiểm tra ghi và phát lại cho cùng kết quả, dòng VERDICT bị thiếu được báo, và recording thiếu câu trả lời làm run thất bại có lý do.
