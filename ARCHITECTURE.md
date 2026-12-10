# Architecture Record · Day 26 · Track 3

Tài liệu mô tả kiến trúc hệ multi-agent điều tra khiếu nại thương mại điện tử trong `src/student_agent/workflow.py`.

## 1. System overview

Mỗi case trong `inputs/<case_id>.json` được CLI (`day26 run`) nạp và truyền vào `solve_case(case, gateway, trace)`:

```text
inputs/<case_id>.json
   │
   ▼
Coordinator (workflow.py) ──(task_assigned)──▶ Specialist Agents
   ▲                                              │
   │                                    gateway.call() / ResilientGateway
   │                                              │
   │                                              ▼
   │                                    MCP Evidence Server (day26 mock-server)
   │                                              │
   └──────────(handoff + evidence_refs)───────────┘
   │
   ▼
Verifier (_verify_and_finalize) ──(verification_completed)──▶ outputs/<case_id>.json
                                                              traces/trace.jsonl
```

1. CLI ghi `case_received` và mở kết nối `ResilientGateway` tới MCP server.
2. `Coordinator` trích `referenced_order_ids`, phân loại sơ bộ ý định khách hàng (`_classify_intent`), rồi lần lượt giao việc cho các specialist agent.
3. Mỗi specialist agent chỉ gọi các tool thuộc miền của mình qua `ResilientGateway`, ghi `tool_result_consumed` kèm `evidence_ref`, và trả kết quả về `Coordinator` bằng `handoff`.
4. Khi phát hiện lệch nguồn dữ liệu hoặc cần áp dụng luật nghiệp vụ, `Policy Agent` gọi `get_policy(topic)` và ghi `policy_decided`.
5. `Verifier` kiểm tra toàn bộ invariant trước khi chốt kết quả, ghi `verification_completed`, rồi CLI ghi `outputs/<case_id>.json` và `case_finalized`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator (`coordinator`) | `case` (`case_id`, `referenced_order_ids`, `customer_message`) | Phân loại sơ bộ lời khiếu nại, giao việc theo thứ tự phụ thuộc, tổng hợp output nháp; **không gọi MCP tool** | `task_assigned` tới từng specialist, output nháp gửi `verifier` |
| Order/Item (`order-agent`) | `order_id` | Gọi `get_order`, `get_order_items` (và `get_seller` nếu `order_status == "unavailable"` và có `seller_id`); phát hiện đơn không tồn tại (`found=false`) | `ORDER_NOT_FOUND` hoặc `ORDER_STATUS_<STATUS>`, `items_total`, `freight_total` |
| Payment (`payment-agent`) | `order_id`, `items_total` | Gọi `get_payments`; tổng hợp tiền đã capture, phát hiện `duplicate_charge` (trùng `authorization_id` + `payment_value`), `payment_mismatch` (thu thừa), hoặc `valid_split_payment` | `PAYMENTS_CHECKED` kèm danh sách capture trùng và tổng tiền đã trả |
| Refund (`refund-agent`) | `order_id` | Gọi `get_refunds`; kiểm tra trạng thái hoàn tiền (`pending`, `failed`) và số tiền hoàn | `REFUNDS_FOUND` hoặc `NO_REFUNDS` |
| Shipment (`shipment-agent`) | `order_id` | Gọi `get_shipment`; kiểm tra ngày giao thực tế, ngày bàn giao hãng vận chuyển và phát hiện xung đột `delivered_at` giữa `order` và `shipment` | `SHIPMENT_FOUND` hoặc `SHIPMENT_NOT_FOUND` |
| Policy (`policy-agent`) | `topic` (`refund`, `payments`, `late_delivery`, `refund_sla`, `data_sources`) | Gọi `get_policy(topic)` để lấy luật nghiệp vụ và nguồn chuẩn khi có xung đột | `policy_decided` + `POLICY_APPLIED` / `DATA_CONFLICT_RESOLVED` |
| Verifier (`verifier`) | Output nháp, `collected_refs`, `consumed_refs`, `known_entities` | Kiểm chéo toàn bộ invariant; hạ cấp về `insufficient_evidence` nếu vi phạm; **không gọi MCP tool** | `verification_completed` (`PASS` hoặc `DOWNGRADED_<REASON>`) |

## 3. Giao tiếp giữa các agent

- **Correlation**: Mọi lời gọi tool và mọi trace event đều gắn `case_id` hiện tại; `idempotency_key` trong `ResilientGateway` bao gồm `case_id` nên cache không bao giờ rò rỉ giữa các case.
- **Message envelope & trace**: `Coordinator` giao việc bằng `task_assigned(target, decision_code)` và nhận lại `handoff(actor, target="coordinator", decision_code)`. Chỉ ghi mã quyết định và `evidence_refs` quan sát được, không ghi prompt hay suy luận nội bộ.
- **Điều kiện dừng & tránh vòng lặp**: Luồng điều phối là DAG tuần tự (`order-agent` → `payment-agent` → `refund-agent` → `shipment-agent` → `policy-agent` → `verifier`), có tối đa 1 lượt cho mỗi specialist trên một case nên không thể lặp vô hạn. Nếu `order-agent` báo `ORDER_NOT_FOUND`, luồng rẽ nhánh sớm sang `verifier` để kết luận `insufficient_evidence`.
- **Timeout**: `RetryPolicy.call_timeout = 60.0` giây cho mỗi lời gọi MCP; lỗi hết retry ném `GatewayError` để CLI ghi fallback an toàn.

## 4. Evidence lifecycle

1. **Validate response**: `EvidenceGateway.call()` xác thực mọi phản hồi MCP theo `contracts/schemas/mcp-evidence-response-v1.schema.json`.
2. **Track & consume**: `_CaseContext.call_and_consume()` lưu `evidence_ref` vào `collected_refs`, `consumed_refs`, `used_refs` của riêng case đó và emit ngay sự kiện `tool_result_consumed(actor, tool_name, evidence_refs=[ref])`.
3. **Linkage**: `output["evidence_refs"]` chỉ lấy từ `ctx.used_refs` (tối đa 30 ref, khử trùng lặp), đảm bảo 100% ref trong output đều xuất hiện trong `tool_result_consumed` và thuộc `audit.jsonl` của `MCP_API_KEY` hiện tại.
4. **Absence as evidence**: Khi `get_order` trả `found=false`, `evidence_ref` đó vẫn được lưu, emit `tool_result_consumed`, và trích dẫn cho kết luận `insufficient_evidence`.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `found=false` trả về từ `get_order` được `order-agent` kết luận `insufficient_evidence` (confidence `0.2`), trích dẫn chính ref đó | `handoff` (`ORDER_NOT_FOUND`), `verification_completed` (`PASS`) |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Hệ thống dùng bộ phân loại luật `_classify_intent()` làm rule fallback mặc định | Không trace prompt |
| Source conflict | Không | Gọi `get_policy(topic="data_sources")`, chọn nguồn chuẩn (`shipment` cho `delivered_at`) và ghi vào `data_conflicts` | `policy_decided` (`SHIPMENT_AUTHORITATIVE_DELIVERY_DATE`), `handoff` (`DATA_CONFLICT_RESOLVED`) |
| Invalid specialist result | Không | `_verify_and_finalize()` phát hiện vi phạm invariant và hạ cấp output về `insufficient_evidence` / `needs_investigation`, `recommended_refund_brl = 0.0`, `confidence = 0.25` | `verification_completed` (`DOWNGRADED_<ERROR>`) |

## 6. Verification invariants

Trước khi trả output, `_verify_and_finalize()` kiểm tra 7 điều kiện:
1. **Money totals**: `abs(sum(line["amount_brl"] for line in refund_lines) - recommended_refund_brl) <= 0.01`.
2. **No-action consistency**: `case_status == "no_action"` thì `recommended_refund_brl == 0.0`.
3. **Action consistency**: `case_status == "action_required"` thì `resolution_actions` không rỗng.
4. **Insufficient-evidence consistency**: `primary_issue == "insufficient_evidence"` thì `recommended_refund_brl == 0.0`, `refund_lines == []`, `confidence <= 0.4`.
5. **Confidence bounds**: `0.0 <= confidence <= 1.0`.
6. **Evidence ownership & linkage**: Mọi `evidence_ref` trong `output["evidence_refs"]` phải nằm trong `ctx.collected_refs` và `ctx.consumed_refs` của chính `case_id` đó.
7. **Entity scope**: Mọi ID trong `affected_entities` (`order_ids`, `item_ids`, `seller_ids`, `payment_references`, `shipment_ids`) phải thuộc `known_entities` thu được từ evidence của case đó.

## 7. Reproducibility

- **Runtime & Dependencies**: Python 3.15.2, cài đặt editable từ `pyproject.toml` (`httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `mcp>=2,<3`, `python-dotenv>=1.1,<2`, `pytest>=8.4,<9`, `ruff>=0.12,<1`).
- **Model / Classifier**: Không dùng LLM (`LLM_PROVIDER=` rỗng trong `.env`); sử dụng rule-based classifier tất định `_classify_intent()` và các hàm suy luận nghiệp vụ tất định trong `src/student_agent/workflow.py`.
- **Retry & Timeout Config**: `RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0, jitter=0.25, call_timeout=60.0)` trong `src/student_agent/resilience.py`.
- **Commands**:
  - Khởi động server: `day26 mock-server` (hoặc `--fault-rate 0.05` / `0.2` cho thí nghiệm).
  - Chạy toàn bộ 100 case: `day26 run --note "<note>"` và kiểm schema: `day26 validate`.
  - Đóng gói & tự kiểm: `day26 package && day26 verify --mssv 2A202603398`.
