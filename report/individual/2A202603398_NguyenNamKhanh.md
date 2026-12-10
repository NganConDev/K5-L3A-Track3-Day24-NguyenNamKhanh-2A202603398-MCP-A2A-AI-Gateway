# Báo cáo Day 26 · Track 3 · Nguyễn Nam Khánh · 2A202603398

Fork: https://github.com/NganConDev/K5-L3A-Track3-Day24-NguyenNamKhanh-2A202603398-MCP-A2A-AI-Gateway
Commit cuối: <cập nhật ở commit nộp bài cuối>

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `d1188c0`

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm (`503`), mọi trong 561 lời gọi MCP thành công ngay lần thử đầu tiên nên không có retry và không có fallback. |
| `fault=0.05` | ~29 | 0 | Với 561 requests và `RetryPolicy(max_attempts=3)`, số retry kỳ vọng là $561 \times (0.05 + 0.05^2) \approx 29.5$. Xác suất 1 request lỗi cả 3 lần là $0.05^3 = 0.000125$, nên số lỗi vượt ngưỡng retry kỳ vọng là $561 \times 0.000125 \approx 0.07$ (thường là 0 fallback, hiếm khi 1). |
| `fault=0.2` | ~135 | ~4–5 | Với $p=0.2$, số retry kỳ vọng là $561 \times (0.2 + 0.2^2) \approx 134.6$. Xác suất 1 request lỗi cả 3 lần là $0.2^3 = 0.008$, nên số request chạm `GatewayError` và rơi vào fallback kỳ vọng khoảng $561 \times 0.008 \approx 4.5$ case. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Tại `fault=0.05`: dự đoán `retries` (~29) khớp đúng số thực đo (`29`), nhưng dự đoán `fallback_cases = 0` lệch 1 case so với thực đo (`1` fallback ở `L3A_MOCK_084`). Nguyên nhân: biến ngẫu nhiên nhị thức với $p^3 = 0.000125$ trên 556 requests vẫn có xác suất khoảng $6.7\%$ xuất hiện ít nhất 1 chuỗi 3 lỗi liên tiếp.
- Tại `fault=0.2`: dự đoán `retries` (~135) cao hơn thực đo (`126`) và `fallback_cases` (~4–5) thấp hơn thực đo (`6`). Nguyên nhân là khi một lời gọi sớm (như `get_order` ở `L3A_MOCK_019`, `L3A_MOCK_045`, `L3A_MOCK_057`) thất bại cả 3 lần và ném `GatewayError`, case dừng ngay để ghi fallback nên các tool sau không được gọi nữa — làm `requests` giảm từ `561` (`fault=0`) xuống `543` (`fault=0.2`), kéo số `retries` thực tế xuống `126`.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `ffa2af184429` | 561 | 561 | 0 | 0 | 0 |
| `fault=0.05` | `ffa2af184429` | 556 | 585 | 29 | 1 | 1 |
| `fault=0.2` | `ffa2af184429` | 543 | 669 | 126 | 6 | 6 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? Với `max_attempts=3`, tại `fault=0` có `0` retry và `0` fallback; tại `fault=0.05`, retry xử lý thành công 28/29 lượt lỗi tạm thời (chỉ còn `1` failure và `1` fallback trên 556 requests); sang `fault=0.2`, tỷ lệ lỗi vượt ngưỡng retry tăng lên `6` failures / `6` fallback_cases trên 543 requests.
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? Mỗi lần `ResilientGateway` gặp lỗi `503 service unavailable` (thuộc `TRANSIENT_MARKERS`) và thử lại, nó gửi thêm 1 request HTTP mới tới server trong khi số logical `requests` giữ nguyên. Do đó `server_calls = requests + retries`: tại `fault=0.05` chênh lệch là `585 - 556 = 29` (= `retries`); tại `fault=0.2` chênh lệch là `669 - 543 = 126` (= `retries`).
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? 6 case bị fallback ở `fault=0.2` là `L3A_MOCK_004` (`get_refunds`), `L3A_MOCK_019` (`get_order`), `L3A_MOCK_041` (`get_payments`), `L3A_MOCK_045` (`get_order`), `L3A_MOCK_057` (`get_order`), và `L3A_MOCK_078` (`get_payments`). Tất cả 6 case này bị hạ cấp về `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0.0` (ví dụ `L3A_MOCK_004` ở `fault=0` là `refund_pending` với `confidence = 0.95` nhưng khi `get_refunds` lỗi ở `fault=0.2` thì mất khả năng kết luận).

## 2. Naive so với resilient (`day26 simulate`)

| `scenario` | `naive` | `naive calls` | `resilient` | `resilient calls` | `retry` | `dedup` | `llm` | `detail` |
|---|---|---|---|---|---|---|---|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | - | - |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | - | `naive: TimeoutError: MCP tool get_payments timed out` |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | - | `naive: RuntimeError: MCP tool get_order failed: 503 service unavailable` |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | - | - |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | - | `transient -> insufficient_evidence` |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | - | `not_found -> insufficient_evidence` |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | - | `invalid_response -> insufficient_evidence` |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | - | - |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | `secondary` | `naive: LLMError: overloaded` |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | `secondary` | `naive: ValueError: no JSON object in response` |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | `rule_fallback` | `LLM down -> rule` |

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: Ở kịch bản `server_503_twice`, client naive crash ngay ở lần gọi đầu tiên (`1` call) khi gặp lỗi `503 service unavailable`. Trong `src/student_agent/resilience.py`, hàm `classify()` nhận diện chuỗi `"503"` / `"unavailable"` trong `TRANSIENT_MARKERS` thành `ErrorKind.TRANSIENT`, kết hợp với `RetryPolicy(max_attempts=3)` (exponential backoff + jitter) thử lại 2 lần (`retry=2`, tổng `4` calls) giúp hệ thống vượt qua lỗi tạm thời và trả kết quả `OK`. Tương tự, ở `duplicate_calls`, naive gọi server `5` lần cho cùng dữ liệu, còn `ResilientGateway` dùng `idempotency_key(case_id, tool_name, arguments)` và cache trong phiên để khử trùng `3` lần gọi thừa (`dedup=3`, chỉ còn `2` `server_calls`).

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`

- **Case**: `L3A_MOCK_007`
- **Lời khách**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Agent & tool**: `order-agent` gọi `get_order(order_id="17730abfa8d9d28e57620c6e99043790")`, nhận phản hồi `data.found=false` với `evidence_ref = ev_MOCK_NsMgBsaVpwzPozNI7o1Em5xxEcNDEh10`.
- **Kết luận**: `order-agent` ghi `handoff(ORDER_NOT_FOUND)` và rẽ nhánh sớm sang `verifier`; output chốt `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0.0`, trích dẫn chính `evidence_ref` trên làm bằng chứng của sự vắng mặt.

### 3.2 Một case có `data_conflicts`

- **Case**: `L3A_MOCK_021`
- **Lời khách**: `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Agent & tool**: `order-agent` gọi `get_order` (`ev_MOCK_-fE3L--hGCTMVbnYog3qmdfgcjR7tNW-`) và `get_order_items` (`ev_MOCK_fVagEm9TGJWZMqziEiPdJDs_guFA4Oty`); `payment-agent` gọi `get_payments` (`ev_MOCK_NEcuEdjEuxYSuFLCJUHcZw9Q2iPOGaHq`); `refund-agent` gọi `get_refunds` (`ev_MOCK_lWBW2zBOMwKh7kpz1um5z657w8I08e71`); `shipment-agent` gọi `get_shipment` (`ev_MOCK_cCStZcIokdaADqdNi5HfYdLtcL7RjbS_`).
- **Xung đột & kết luận**: Ngày giao trên bản ghi `order` lệch với `shipment.delivered_at`. `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_LHciIYAmJhFODQ_7L8dk1pDY9q2WGh0L`) và `get_policy(topic="late_delivery")` (`ev_MOCK_MBCSGlYvSl9YBDT8Z2W6GRCfShNBsasd`), chọn `shipment` là nguồn chuẩn (`POLICY_SHIPMENT_AUTHORITATIVE`), ghi vào `data_conflicts`, kết luận `primary_issue = "late_delivery_logistics"`, `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, `recommended_refund_brl = 14.1`, `confidence = 0.94`.

### 3.3 Một case bạn làm sai hoặc không chắc

- **Case**: `L3A_MOCK_005`
- **Lời khách**: `"Order 68664ce4c84bcf1e6682d90992c7504d: item out of stock and I was charged anyway."`
- **Agent & tool**: `order-agent` gọi `get_order` (`ev_MOCK_bXifqr7sI58dBWgaSMlXKrxIkyKB9FeT`) thấy `order_status = "unavailable"`, gọi `get_order_items` (`ev_MOCK_qSqE_o3_JUVGJk-BrMcFxj7FsfaYFRAr`) nhưng `items` rỗng; `payment-agent` gọi `get_payments` (`ev_MOCK_OZS89BCsQ7cpJ_MEy3Wzyqnqb8YoZEs9`) thấy đã capture `245.66` BRL; `policy-agent` gọi `get_policy(topic="refund")` (`ev_MOCK_jbcnkpB90gpa-Vm1aMdjP1Bpa4e6mG_K`).
- **Điểm chưa chắc & hướng sửa**: Output kết luận `primary_issue = "unavailable_order_paid"`, `recommended_refund_brl = 245.66`, `confidence = 0.96`, nhưng `affected_entities.seller_ids` rỗng và `responsible_parties` có `party_type = "seller"` với `party_id = null` do `get_order_items` trả về danh sách rỗng nên không lấy được `seller_id` để gọi `get_seller`. Nếu mở rộng thêm, cần kiểm tra xem có nguồn/bảng phụ nào khác cung cấp `seller_id` hay hạ `party_id = null` kèm ghi chú rõ trong trace khi `items` rỗng.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các luật như `duplicate_charge` hay `refund_sla = 15 ngày` chỉ đúng trên dữ liệu mô phỏng này; khi áp dụng vào sàn thương mại điện tử thật cần đọc chính sách động theo từng phương thức thanh toán và quốc gia. |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại từ khoá `_classify_intent()` hoạt động tốt trên mẫu câu tiếng Anh chuẩn, nhưng sẽ giảm độ chính xác với tin nhắn đa ngôn ngữ, viết tắt hoặc mô tả mơ hồ của khách hàng thật. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi `503` được tiêm độc lập theo xác suất cố định thay vì lỗi dây chuyền/bão hoà thật; các tham số `RetryPolicy` (`base_delay=0.5s`) đạt 0 fallback ở `fault=0` nhưng không đảm bảo tránh retry storm trên hệ thống production. |
| Chấm bằng scorer so với đáp án có sẵn | Scorer đánh giá độ khớp với đáp án chuẩn (confidence, mã lỗi, số tiền hoàn), chưa đo được chất lượng giao tiếp với khách hàng hay quyết định cân bằng chi phí vận hành của nhân viên CSKH thật. |

## 5. Ghi nhận hỗ trợ

- **AI đã dùng**: Sử dụng trợ lý lập trình AI (Antigravity / Gemini) để hỗ trợ lập kế hoạch từng bước, kiểm tra cấu trúc schema/payload MCP, viết và chỉnh sửa `src/student_agent/workflow.py`, `ARCHITECTURE.md` và hoàn thiện số liệu báo cáo.
- **Tài liệu đã đọc**: [README.md](../../README.md), [docs/GUIDE.md](../../docs/GUIDE.md), [docs/mock-server.md](../../docs/mock-server.md), [docs/resilience.md](../../docs/resilience.md), [RULES.md](../../RULES.md), [RUBRIC.md](../../RUBRIC.md), và các schema trong `contracts/schemas/`.
- **Người đã trao đổi**: Làm việc cá nhân.

## 6. Bonus (nếu làm)

Không thực hiện phần bonus.
