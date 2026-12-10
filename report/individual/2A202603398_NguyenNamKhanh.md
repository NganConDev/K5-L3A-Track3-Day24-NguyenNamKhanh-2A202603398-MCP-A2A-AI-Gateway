# Báo cáo Day 26 · Track 3 · Nguyễn Nam Khánh · 2A202603398

Fork: https://github.com/NganConDev/K5-L3A-Track3-Day24-NguyenNamKhanh-2A202603398-MCP-A2A-AI-Gateway
Commit cuối: <điền mã commit sau khi hoàn tất>

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <cập nhật hash sau khi commit mục 0>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm (`503`), mọi trong 561 lời gọi MCP thành công ngay lần thử đầu tiên nên không có retry và không có fallback. |
| `fault=0.05` | ~29 | 0 | Với 561 requests và `RetryPolicy(max_attempts=3)`, số retry kỳ vọng là $561 \times (0.05 + 0.05^2) \approx 29.5$. Xác suất 1 request lỗi cả 3 lần là $0.05^3 = 0.000125$, nên số lỗi vượt ngưỡng retry kỳ vọng là $561 \times 0.000125 \approx 0.07$ (thường là 0 fallback, hiếm khi 1). |
| `fault=0.2` | ~135 | ~4–5 | Với $p=0.2$, số retry kỳ vọng là $561 \times (0.2 + 0.2^2) \approx 134.6$. Xác suất 1 request lỗi cả 3 lần là $0.2^3 = 0.008$, nên số request chạm `GatewayError` và rơi vào fallback kỳ vọng khoảng $561 \times 0.008 \approx 4.5$ case. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day26 simulate`)

<điền bảng kết quả `day26 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
