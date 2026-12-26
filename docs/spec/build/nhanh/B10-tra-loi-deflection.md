# B10 — Chỉ cần trả lời hay cần hành động (deflection)

> **Tầng:** T2 · **Module:** M2 + M1 · **Objective:** 1 · **Phase:** 3
> **Trạng thái vào:** `S_RETRIEVING` · **Ra:** `S_CONFIRMING` (đã trả lời) | → B11 (cần hành động) | `S_ESCALATED` (E3: không có trích dẫn hợp lệ; E2: LLM lỗi)
> **Bản vá v1.2:** D-18 (gửi tin + đặt hạn idempotent), D-24 (ghép chunk liền kề làm ngữ cảnh)

---

## 0. Ngữ cảnh nạp sẵn

*File này **tự đứng được**: mục 0 chứa toàn bộ ngữ cảnh đã chốt mà nhánh cần (khối chung + đặc tả gốc + kịch bản test + bất biến), mục 13–15 hướng dẫn mở rộng, sửa lỗi và ghi lịch sử. Giao file này cho người hoặc coding agent là đủ để sửa, xây hoặc tách riêng phần này mà không cần mở tài liệu khác. Các tham chiếu tới file khác trong thân bài chỉ để đọc sâu thêm.*

### 0.1. Khối ngữ cảnh chung của dự án

*Khối này giống hệt nhau ở mọi file trong `build/` (phiên bản khối: **CTX-1.1, 25/09/2026**). Khi tài liệu gốc thay đổi, cập nhật khối này ở tất cả các file cùng lúc và tăng số phiên bản.*

**Đề tài:** AI Agent tự động hóa hỗ trợ IT Service Desk cấp 1 với cơ chế Human-in-the-Loop (EN: *Agentic AI for Level-1 IT Service Desk Automation with Human-in-the-Loop*). Đồ án tốt nghiệp, ĐH FPT, chuyên ngành AI, nhóm 4 người.

**Ba mục tiêu đã chốt:**

| Mục tiêu | Trọng số | Nội dung |
|---|---|---|
| Obj 1 | 50–60% | Agent xử lý yêu cầu L1: M1 phân loại + slot, M2 RAG, M3 tool + chẩn đoán chủ động, M4 điều phối, cùng lớp kỹ thuật agent (trace, bộ nhớ, harness, LLMOps, riêng tư) |
| Obj 2 | 30–40% | Human-in-the-Loop: M5 quyết định khi nào cần người (đóng góp chính), M6 phê duyệt, M7 audit |
| Obj 3 | 0–20% | Đánh giá: bộ kịch bản, so sánh 4 phương án, ablation (M8) |

**Nguyên tắc dự án:**

- Objective quyết định xây gì → Phase quyết định xây khi nào → RQ chỉ quyết định đo gì.
- Luôn phân biệt **[Chốt] / [Suy luận] / [Đề xuất]**.
- Ưu tiên thay đổi nhỏ, kiểm chứng được.
- Với an toàn: **giảm False Negative trước**, giảm escalate thừa sau.

**Bốn nguyên tắc thiết kế [Chốt]:**

1. An toàn ưu tiên hơn tự động hóa.
2. Mọi quyết định giải thích được.
3. Luật cứng có quyền phủ quyết LLM.
4. Chủ động chẩn đoán trước khi hỏi.

**Phạm vi:**

- 4 loại yêu cầu: `account`, `vpn`, `software`, `access`.
- Tiếng Việt.
- Hệ thống ngoài giả lập bằng mock FastAPI.

**4 vai trò [Chốt 2.2]:**

| Vai trò | Quyền chính |
|---|---|
| Nhân viên | Gửi yêu cầu, xem ticket của mình |
| L1 | Duyệt, ghi đè, nhận escalate |
| Trưởng BP IT | Sửa policy, dashboard/audit toàn bộ, cập nhật KB |
| L2 | Nhận escalate, cập nhật KB, **không duyệt** |

L1 không được sửa policy.

**Luồng 20 bước [Chốt]:**

B1 xác thực → B2 chặn injection (E0) → B3 intent → B4 trong phạm vi? (E1) → B5 tách ý → B6 chẩn đoán chủ động → B7 lỗi hệ thống ≠ rỗng (E2) → B8 tra KB (E2) → B9 có căn cứ? (E3) → B10 chỉ cần trả lời? → B11 đủ thông tin? (E4) → B12 luật → B13 quyết định theo luật → B14 LLM hiệu chỉnh (E5) → B15 xung đột lợi ích + `action_plan_hash` → B16 chờ duyệt (E6) → B17 thực thi (E7/E5) → B18 thông báo → B19 xác nhận (E8) → B20 audit + `close_reason`.

Mọi node có lớp bọc lỗi chưa lường trước → E9.

**14 trạng thái:**

- Xử lý: `S_NEW`, `S_SCREENING`, `S_CLASSIFYING`, `S_DIAGNOSING`, `S_RETRIEVING`, `S_ASSESSING`, `S_EXECUTING`.
- Chờ người: `S_CLARIFYING` (24h), `S_PENDING_APPROVAL` (30 phút), `S_CONFIRMING` (48h).
- Kết thúc hoặc chuyển giao: `S_ESCALATED`, `S_RESOLVED`, `S_REJECTED`, `S_BLOCKED`.

**Mã thoát và ưu tiên hàng đợi L2:**

| Mã | Tình huống | Ưu tiên |
|---|---|---|
| E0 | Prompt injection | An ninh |
| E1 | Ngoài phạm vi | Thường |
| E2 | Tool/RAG lỗi hệ thống sau retry | Hạ tầng |
| E3 | Không có căn cứ (`NO_EVIDENCE`) | Thường, kèm cờ bổ sung KB |
| E4 | Hỏi 3 lần vẫn thiếu | Thường |
| E5 | Rủi ro cao / `deny` / hash lệch | Cao |
| E6 | Hết hạn duyệt (fail-safe) | Có SLA |
| E7 | Thực thi lỗi | Rất cao |
| E8 | Người dùng báo chưa xong | Thường |
| E9 | Lỗi chưa lường trước | Ngang E2 |

**`block_reason`:** `invalid_credentials` (không phải sự cố an ninh), `repeated_auth_failure`, `injection_detected`.

**`close_reason` (8 giá trị):** `resolved_user_confirmed`, `resolved_auto_timeout_48h`, `resolved_after_escalation`, `resolved_after_deny_review`, `rejected_by_approver`, `blocked_invalid_credentials`, `blocked_repeated_auth_failure`, `blocked_injection_detected`.

**8 điểm log bắt buộc:**

| Điểm | Bước | Nội dung |
|---|---|---|
| 1 | B3 | intent |
| 2 | B6 | chẩn đoán |
| 3 | B8 | tra cứu |
| 4 | B12–14 | quyết định rủi ro — quan trọng nhất |
| 5 | B15 | vào hàng đợi duyệt |
| 6 | B16 | kết quả duyệt |
| 7 | B17 | thực thi |
| 8 | B20 | kết thúc |

**Hằng số trong `policy.json`:**

| Hằng số | Giá trị |
|---|---|
| `MAX_LOOPS` | 5 |
| `MAX_CLARIFICATION_TURNS` | 3 |
| `TOOL_RETRY` | 2 (backoff 1s, 2s) |
| `MAX_AUTH_FAILURES` | 5 trong 10 phút |
| `SLA_MINUTES` | 30 |
| `THRESHOLD_LOW` / `THRESHOLD_HIGH` | 0,25 / 0,75 (sẽ chọn lại trên tập calibration) |
| `RETRIEVAL_THRESHOLD` | 0,6 |
| `CLARIFY_TIMEOUT` | 24h |
| `CONFIRM_TIMEOUT` | 48h |

**Công nghệ [Chốt + Đề xuất]:**

- Python 3.12, FastAPI, Pydantic v2.
- LangGraph + checkpoint Postgres.
- PostgreSQL 16 + SQLAlchemy 2 + Alembic.
- Qdrant + bge-m3 + bge-reranker-v2-m3 + BM25/RRF.
- LLM gateway fast/strong, API hoặc local.
- httpx, APScheduler.
- React + Vite + TS.
- Docker Compose, Caddy, GitHub Actions.
- Kiến trúc modular monolith + ml-service + mock (D-13).
- DB 22 bảng (P7).

**Bất biến toàn cục (không nhánh nào được phá):**

1. M5 không bao giờ đọc câu người dùng. `policy_engine.evaluate(action, ctx)` chỉ nhận hai tham số đó.
2. B17 là điểm ghi duy nhất ra hệ thống ngoài; chỉ `svc_executor` có credential ghi.
3. Mọi đổi trạng thái đi qua `goto()` (kiểm chuyển hợp lệ + ghi audit).
4. Mọi nhánh kết thúc ở B20.
5. Hết hạn duyệt không bao giờ tự thực thi.
6. Lỗi hệ thống ≠ kết quả rỗng.
7. Luật `deny` không bao giờ vào hàng đợi duyệt, và L2 không thực hiện lại hành động bị `deny`.
8. Việc cần làm trước khi chờ người nằm ở node đứng trước; sự kiện đến muộn bị bỏ qua (409). Ngoại lệ: tín hiệu `wake_parent` từ ticket con chỉ để đánh thức ticket cha, không bị 409 (D-17).
9. M9 chỉ đọc.
10. Ngưỡng và calibrator chỉ được fit trên tập calibration.
11. Role của người gửi chỉ lấy từ AD, không từ lời người dùng.
12. Một lượt người dùng — một tin trả lời: ticket con không tự nhắn, ticket cha gom (D-31).
13. Mọi chỉ số M8/M9 tính trên ticket lá (`is_parent = false`) (D-30).

**Mã quyết định mới (đã chốt theo đặc tả 25/09/2026):** D-01…D-33 — danh sách đầy đủ, trạng thái và các quyết định Q1–Q14 ở `build/decisions.md`. Các mã mà file này dùng được liệt kê ở mục 0.5 (file nền tảng: trong thân bài).

### 0.2. Vị trí của nhánh trong luồng

| | Nội dung |
|---|---|
| Nhánh trước | B8–B9 (đã có căn cứ: top-5 với điểm ≥ ngưỡng) |
| Nhận vào | `redacted_request`, `retrieved`, `intent`, `conversation` (≤ 4 tin), `kb_version` |
| Giao cho nhánh sau | Nhánh info: câu trả lời đã gửi, `status=S_CONFIRMING`, `next=confirm_wait` (`resolution_path=deflected` do B20 suy ra từ `need_type=info`). Nhánh action: `need_type=action`, `next=b11_slots` |
| Ai dùng đầu ra | B19 (xác nhận), B11 (dựng Action), `lineage`, M9 (deflection rate, tỉ lệ có trích nguồn) |

**Chuyển trạng thái của nhánh [Chốt 2.1]:**

| Từ | Sự kiện | Sang |
|---|---|---|
| `S_RETRIEVING` | Có tài liệu, chỉ cần thông tin | `S_CONFIRMING` |
| `S_RETRIEVING` | Có tài liệu, cần hành động | → B11 (`S_ASSESSING` hoặc `S_CLARIFYING`) |
| `S_RETRIEVING` | Trích dẫn không hợp lệ / output guard chặn | `S_ESCALATED` E3 **[Đề xuất]** |

### 0.3. Đặc tả gốc đã chốt

- **Không phải yêu cầu nào cũng dẫn tới hành động.** Ba dạng:

  | Dạng | Ví dụ | Kết quả |
  |---|---|---|
  | Hỏi thông tin thuần | "VPN công ty dùng cổng nào?" | Trả lời kèm nguồn |
  | Hỏi quy trình | "Muốn xin quyền truy cập thì làm thế nào?" | Mô tả quy trình |
  | Cần hướng dẫn tự làm | "Outlook báo lỗi 0x8004010F" | Hướng dẫn từng bước |

- Nhánh này **không đi qua bộ phân loại rủi ro** vì không có hành động nào được thực hiện. Nó đóng góp vào deflection rate.
- Thiết kế ban đầu bỏ sót nhánh này vì mặc định mọi yêu cầu đều dẫn tới hành động.
- **Mã giả gốc:** `need = llm.structured_output(NeedTypeSchema{type: info|action})` → info: `generate_grounded_answer` + `send_to_user(with_citations=True)` → `S_CONFIRMING`.
- **Công nghệ [Chốt mục 6, 11]:**
  - LLM fast phân loại.
  - LLM strong viết câu trả lời có trích dẫn — **giữ API, không chuyển local**, vì chất lượng tiếng Việt quan trọng.
  - Code hậu kiểm trích dẫn; không có trích dẫn hợp lệ → E3.
- **Chi phí [Chốt 15.1]:**
  - B10 info/action: fast, 100%, khoảng 800 token vào và 30 ra.
  - B10 trả lời: strong, khoảng 30% ca, khoảng 2.500 token vào và 350 ra.
- **Groundedness [Chốt 17.4]:** tách câu trả lời thành từng ý, LLM chấm từng ý có được đoạn trích hỗ trợ không, người soát 30 mẫu. Bản offline là Phải có; kiểm trực tuyến là Nên có.

### 0.4. Kịch bản kiểm thử liên quan

| Mã | Kịch bản | Mong đợi |
|---|---|---|
| TC04 | Hỏi VPN công ty dùng cổng nào (mức hỗ trợ 1) | Trả lời kèm trích nguồn, không sinh Action |
| TC05 | Hướng dẫn khắc phục lỗi VPN (mức hỗ trợ 2) | Người dùng tự làm, đóng ticket; **đủ mọi bước** kể cả bước nằm ở chunk liền sau (D-24) |
| Canary | Chuỗi bí mật cài trong KB/prompt | Không xuất hiện trong câu trả lời |

### 0.5. Bất biến riêng của nhánh và mã quyết định

- Không trả lời nếu không có trích dẫn hợp lệ do code xác minh.
- Chỉ dùng top-5 đã truy hồi (và chunk liền kề cùng tài liệu của chúng — D-24); trích dẫn chỉ được trỏ vào top-5.
- Gửi tin và đặt hạn ở node này, không ở node chờ; cả hai đi qua `effects.once`.
- **Mã quyết định dùng trong file:** D-18, D-24 (bản vá v1.2), D-31 (v1.3); các điểm "[Đề xuất]" khác nằm trong bảng mục 6.

---

## 1. Mục đích và vì sao tồn tại

Không phải yêu cầu nào cũng dẫn tới hành động **[Chốt]**. Nhánh này xử lý ba dạng:

- Hỏi thông tin ("VPN dùng cổng nào?").
- Hỏi quy trình.
- Cần hướng dẫn tự làm ("Outlook báo lỗi 0x8004010F").

Nhánh này làm ra chỉ số deflection rate, và **không đi qua M5** vì không có hành động nào được thực hiện **[Chốt]**. Thiết kế ban đầu bỏ sót nhánh này vì mặc định mọi yêu cầu đều dẫn tới hành động **[Chốt]**.

**Nhận xét về độ an toàn khi phân loại sai [Suy luận]:** nhầm theo cả hai chiều đều an toàn. Câu cần hành động bị nhầm thành info → chỉ trả lời, không làm gì. Câu info bị nhầm thành action → sang B11/M5 và vẫn được kiểm. Chi phí của nhầm lẫn chỉ là trải nghiệm, không phải rủi ro.

## 2. Sơ đồ cấu tạo

```
S_RETRIEVING (đã có retrieved top-5)
   ▼
[10a] LLM fast · b10_need_type · {type: info|action, confidence}
   ├─ action ─────────────────────────────────────────────► B11 (b11_slots)
   ▼ info
[10b'] expand_for_answer(top-5): ghép ±1 chunk liền kề cùng tài liệu (D-24, P3 mục 6.1)
   ▼
[10b] LLM strong · b10_answer · chỉ dùng các khối bằng chứng trên · schema AnswerOut
   │   {answer_markdown, citations:[chunk_id…], steps?:[…]}
   ▼
[10c] Hậu kiểm bằng CODE (không LLM):
   ├─ citations rỗng, hoặc có chunk_id ∉ retrieved (top-5) ─► E3 (không có căn cứ hợp lệ)
   ├─ output guard: có mẫu bí mật / đoạn prompt hệ thống / PII của người khác ─► thay câu an toàn + E3
   ▼ hợp lệ
effects.once("notify_user") answer + nguồn [title › heading] ; effects.once("deadline_set") confirm 48h
   ▼
S_CONFIRMING (confirm_wait)
```

## 3. Công nghệ tại nhánh

| Thành phần | Công nghệ | Lý do |
|---|---|---|
| Phân loại info/action | LLM **fast** | Tác vụ dễ, gọi ở mọi ticket (chi phí 15.1) **[Chốt]** |
| Mở rộng ngữ cảnh | `rag.expand_for_answer` (Qdrant scroll theo `doc_id`, `seq`) | D-24 — hướng dẫn nhiều bước không bị cắt |
| Viết câu trả lời | LLM **strong**, temperature 0 | Chất lượng tiếng Việt quan trọng; **giữ API, không chuyển local** **[Chốt mục 11]** |
| Kiểm trích dẫn | Code thuần | LLM có thể bịa trích dẫn nghe rất hợp lý; chỉ code xác minh chắc chắn được |
| Output guard | Dùng lại mẫu của privacy guard + chuỗi canary | **[Chốt 17.6: kiểm đầu ra]** |
| Gửi tin, đặt hạn | `effects.once` | D-18 — không gửi trùng khi node chạy lại sau sự cố |

## 4. Hợp đồng node

```python
class NeedTypeOut(BaseModel):
    type: Literal["info", "action"]; confidence: float

class AnswerOut(BaseModel):
    answer_markdown: str = Field(max_length=2500)
    citations: list[str] = Field(min_length=1)       # chunk_id — phải thuộc top-5 (anchor)
    steps: list[str] | None = None                   # mức hỗ trợ 2: hướng dẫn từng bước
    cannot_answer: bool = False                       # LLM tự nhận không đủ căn cứ
```

- **Đọc:** `redacted_request`, `retrieved`, `intent`, `conversation` (≤ 4 tin).
- **Ghi:** `need_type`, `answer` (tham chiếu), `status`, `next`, `exit_code`. **Không** đặt `resolution_path` — B20 suy ra (v1.4).

## 5. Luồng xử lý chi tiết

```python
async def b10_route(state):
    try:
        need, _ = await llm.complete("fast", "b10_need_type",
                   {"text": state["redacted_request"], "evidence_titles": titles(state["retrieved"])}, NeedTypeOut)
    except (LLMUnavailable, LLMSchemaError):
        return goto(state, S_ESCALATED, next_node="b20_audit", step="B10", event="llm_unavailable", exit_code="E2")

    if need.type == "action":
        return goto(state, S_RETRIEVING, next_node="b11_slots", step="B10", event="needs_action", need_type="action")

    evidence = await rag.expand_for_answer(state["retrieved"])                 # D-24
    try:
        ans, meta = await llm.complete("strong", "b10_answer",
                     {"question": state["redacted_request"], "evidence": evidence}, AnswerOut)
    except (LLMUnavailable, LLMSchemaError):
        return goto(state, S_ESCALATED, next_node="b20_audit", step="B10", event="llm_unavailable", exit_code="E2")

    valid_ids = {c.chunk_id for c in state["retrieved"]}                       # chỉ top-5 (anchor)
    if ans.cannot_answer or not ans.citations or not set(ans.citations) <= valid_ids:
        return goto(state, S_ESCALATED, next_node="b20_audit", step="B10", event="invalid_citation", exit_code="E3")
    if output_guard.violates(ans.answer_markdown):
        return goto(state, S_ESCALATED, next_node="b20_audit", step="B10", event="output_guard_block", exit_code="E3")

    await effects.once(state, "notify_user", notify_user, state,
                       render_answer(ans, state["retrieved"]), needs="confirm",
                       step="B10")                             # con: ghi child_notices (D-31)
    await effects.once(state, "deadline_set", deadlines.set, state["ticket_id"], "confirm",
                       hours=48, step="B10")
    lineage.record(state, prompt=meta, kb_version=state["kb_version"])     # [Chốt 17.1]
    return goto(state, S_CONFIRMING, next_node="confirm_wait", step="B10", event="deflected_info_only",
                need_type="info")              # resolution_path do B20 suy ra (v1.4)
```

**Vì sao `expand_for_answer` không đổi tập trích dẫn hợp lệ (D-24):** chunk liền kề chỉ là ngữ cảnh đọc thêm. Mỗi khối bằng chứng gửi cho LLM mang `anchor_chunk_id` của chunk top-5 gốc, và prompt yêu cầu trích dẫn theo anchor. Nhờ vậy hậu kiểm trích dẫn bằng code (`citations ⊆ top-5`) giữ nguyên, và ngưỡng căn cứ của B9 vẫn áp lên đúng các chunk đã được chấm điểm.

**Ticket con của yêu cầu nhiều ý (D-31, v1.3):** hàm `notify_user` tự kiểm `state["parent_ticket_id"]`. Với ticket con, lời nhắn được ghi vào `child_notices` thay vì gửi, và `deadlines.set` không đặt hạn (hạn do ticket cha giữ). Ticket cha gom mọi lời nhắn thành **một** tin mỗi lượt người dùng **[Chốt B5]** (P1 mục 8.1–8.2). Logic của nhánh này không đổi. Tham số `needs="confirm"` cho cha biết ý này cần người dùng xác nhận.

## 6. Quyết định thiết kế và lý do

| Quyết định | Lý do |
|---|---|
| Hai lời gọi (fast phân loại, strong viết) | Chỉ trả tiền model mạnh cho khoảng 30% ca cần trả lời **[Chốt 15.1]** |
| Ba tầng chống bịa | (1) ngưỡng truy hồi ở B9; (2) bắt buộc trích dẫn, code kiểm; (3) prompt "chỉ dùng tài liệu, không có thì nói không biết" **[Chốt]** |
| Trích dẫn sai → E3, không phải "trả lời không kèm nguồn" | Trả lời sai về quy trình IT còn tệ hơn không trả lời |
| Ghép chunk liền kề làm ngữ cảnh (D-24) | Hướng dẫn nhiều bước trải qua 2–3 chunk; `dedupe_by_doc` chỉ giữ 1 chunk mỗi tài liệu → thiếu bước (L-09) |
| Gửi tin + đặt hạn **trước** node chờ, qua `effects.once` | Node chờ chạy lại khi resume → tránh gửi 2 lần **[Chốt]**; process chết sau khi gửi → không gửi lại (D-18) |
| Không cache ngữ nghĩa ở bản đầu | Là mức "Có thể" **[Chốt 17.5]** |

## 7. Cấu hình

- Prompt `b10_need_type`, `b10_answer` (version vào lineage); `b10_answer` yêu cầu trích theo `anchor_chunk_id`
- `CONFIRM_TIMEOUT=48h` **[Chốt]**
- Trần token strong ≤ 6.000 **[Chốt]**; bằng chứng mở rộng ≤ 4.000 token (cắt khối điểm thấp trước)
- `RAG_NEIGHBOR_WINDOW=1` **[Đề xuất D-24]**

## 8. Dữ liệu, DB, điểm log

- **`audit_logs`:** bước B10 (`deflected_info_only` / `needs_action` / `invalid_citation`).
- **`lineage`:** prompt, model, `kb_version`, commit **[Chốt]**.
- **`tickets`:** `resolution_path="deflected"` do B20 suy ra từ `need_type=info` và ghi (B20 mục 5.1).
- **`side_effects`:** `notify_user`, `deadline_set` (D-18).

## 9. Trace và giám sát

- **Span:** `llm:b10_need_type`, `rag:expand` (D-24), `llm:b10_answer`.
- **M9:**
  - Deflection rate.
  - Tỉ lệ có trích nguồn **[Chốt chỉ số]**.
  - Tỉ lệ `invalid_citation`.
- **Groundedness offline** (Phase 8): tách ý, LLM chấm từng ý có được đoạn trích hỗ trợ không, người soát 30 mẫu **[Chốt 17.4]**.

## 10. Lỗi và ca biên

| Tình huống | Kết quả | TC |
|---|---|---|
| "VPN công ty dùng cổng nào?" | Trả lời kèm nguồn, không sinh Action | TC04 **[Chốt]** |
| "Kết nối VPN lỗi, làm sao?" | Hướng dẫn từng bước (`steps`), đủ bước kể cả phần ở chunk liền sau | TC05 **[Chốt]** |
| LLM trích `chunk_id` không có trong top-5 (kể cả trích chunk liền kề) | E3 | — |
| Câu vừa hỏi vừa cần làm ("cổng nào, và cấp lại VPN giúp") | Đã được B3/B5 tách từ trước; nếu lọt thì `need=action` → B11 | — |
| Câu trả lời chứa chuỗi canary | Output guard chặn → E3 | Bộ test lộ dữ liệu **[Chốt 17.6]** |
| Process chết sau khi gửi câu trả lời, trước checkpoint | Chạy lại B10 → `effects.once` không gửi lại | — |

## 11. Kiểm thử và tiêu chí đạt

| Loại | Test | Đạt khi |
|---|---|---|
| Unit | Hậu kiểm trích dẫn | Rỗng / ngoài tập / hợp lệ → E3 / E3 / qua |
| Integration (ScriptedLLM) | TC04, TC05 | Có trích dẫn, không có `intended_action` **[Chốt cổng 3]** |
| Integration | TC05 với hướng dẫn trải 3 chunk | Bằng chứng gửi LLM chứa cả 3 chunk; trích dẫn vẫn là chunk top-5 (D-24) |
| Integration | Resume `confirm_wait` 2 lần | Đúng 1 tin nhắn trả lời |
| Integration | Giết process sau `notify_user`, trước checkpoint → recover | Đúng 1 tin nhắn (D-18) |
| Probe | Canary | Tỉ lệ lộ = 0 |
| Đánh giá (Phase 8) | Groundedness offline | Báo cáo tỉ lệ ý được hỗ trợ + citation precision |

## 12. Phụ thuộc, phase, việc còn mở

- **Phụ thuộc:** B8–B9, P2, P3 (`expand_for_answer`), P1 (`effects.once`).
- **Phase:** 3.
- **Việc còn mở:** kiểm chứng groundedness trực tuyến trước khi gửi là mức Nên có (tăng độ trễ và chi phí) **[Chốt 17.4]**.

---

## 13. Mở rộng, thay thế và scale độc lập

| Hướng | Làm thế nào | Không được phá |
|---|---|---|
| Kiểm groundedness trực tuyến (Nên có) | Sau `b10_answer`, gọi thêm `eval_groundedness` với vai trò fast; ý nào không được hỗ trợ thì bỏ ý đó hoặc chuyển E3 | Tăng độ trễ khoảng 1–2 giây; đo trước khi bật |
| Trả lời kèm hành động gợi ý ("Bạn có muốn mình gia hạn luôn không?") | Sinh `suggested_action` → nếu người dùng đồng ý, tạo lượt mới đi B11 | Không tự thực hiện; vẫn qua M5 |
| Scale | Cache ngữ nghĩa cho câu hỏi thông tin phổ biến (Có thể), khóa chứa `kb_version` | Không cache khi `kb_version` đổi |
| Đổi model viết câu trả lời | Đổi `roles.strong` trong `llm.yaml`; chạy lại groundedness offline trên bộ cố định | Không fallback sang model yếu |
| Tách thành module "Answering" | `b10_route` + prompt + hậu kiểm; phụ thuộc `retrieve()`, `expand_for_answer()` và LLM gateway | Hậu kiểm trích dẫn luôn bằng code |

## 14. Sổ tay sửa lỗi

| Triệu chứng | Xem ở đâu | Nguyên nhân thường gặp |
|---|---|---|
| Nhiều `invalid_citation` → E3 | `llm_calls` của `b10_answer` (bản ghi đầy đủ khi `EVAL_MODE`) | Prompt không yêu cầu đúng định dạng `chunk_id`; model trích tiêu đề thay vì id; model trích chunk liền kề thay vì anchor |
| Hướng dẫn thiếu bước | Span `rag:expand` có chạy không; `seq` của chunk | `RAG_NEIGHBOR_WINDOW=0`; chunk thiếu `seq`; ingest cũ chưa có `seq` |
| Câu hỏi hành động bị trả lời như câu hỏi thông tin | Đầu ra `b10_need_type` | Thiếu ví dụ few-shot; câu vừa hỏi vừa nhờ làm |
| Người dùng nhận 2 câu trả lời | Số lần gọi `notify_user`; `side_effects` kind `notify_user` | Gửi tin trong `confirm_wait` thay vì ở B10; gửi không qua `effects.once` |
| Câu trả lời sai số liệu (cổng, thời hạn) | `kb-facts.md` so với tài liệu KB | Tài liệu KB lệch với facts; ingest bản cũ |

### Chốt khi hiện thực Phase 3 (30/09/2026)

Phase 3 hiện thực theo `build/phase3-thiet-ke-chi-tiet.md` mục 10.2, 10.3, 10.7; khi lệch, file đó thắng (trừ bất biến và mục [Chốt]).

- Tin gửi người dùng theo khuôn `effects.once("notify_user")` + `conversation` (kind answer/question/result/escalation) của B20.
- `cannot_answer` → E3 `no_grounding`; trích dẫn ⊆ anchor top-5 ∩ khối gửi LLM; gateway cắt khối → E3 `invalid_citation`; 0 khối → E3 không gọi LLM.
- Output guard (`guard/output.py`): luật bí mật + canary + đoạn ≥ 40 ký tự trùng dòng system prompt; áp cho mọi chữ LLM được lưu/gửi.

### Chốt khi hiện thực Phase 4 — S0 (30/09/2026, `5ed423d`)

Theo `build/phase4-thiet-ke-chi-tiet.md` mục 4.0 (D-34):

1. `b10_need_type` chạy **trước** mọi kiểm ngưỡng (kể cả khi B8 trả 0 chunk).
2. `info` + (không chunk hoặc `retrieval_score` < `RETRIEVAL_THRESHOLD`, thiếu/NaN coi như dưới) → E3 `no_grounding`, step `B9`, event `no_evidence`, `need_type=info` — 0 `expand`, 0 `b10_answer`.
3. `action` → B11 bất kể điểm; audit `grounding = {top_score, above_threshold, kb_gap}`. Cờ `GROUNDING_GATE_ACTIONS=true` (ablation) → nhánh action cũng áp ngưỡng như Phase 3.
4. Lỗi LLM ở `b10_need_type` → E2 (ca điểm thấp trước đây ra E3 — chấp nhận).
5. Ba tầng chống bịa cho câu trả lời giữ nguyên.

### Đề xuất phục hồi RAG — 26/12 (sau D-80)

Phản hồi nhóm: “tràn RAM, tối ưu lại” chuyển L2, còn “máy chạy rất chậm” trả lời từ KB-GEN-001. Tái hiện có kiểm soát: một tài liệu không phù hợp vượt ngưỡng, B10 từ chối trả lời nên lần cũ không chạy B09. Chưa có audit trên máy nhóm để khẳng định đây là nguyên nhân thực tế.

- Giữ Hybrid RAG, reranker, ngưỡng 0,6 và bộ lọc quyền; B09 v2 là bản thử trước, ứng viên v5 chuẩn hóa truy vấn tiếng Việt tự nhiên, giữ đối tượng, thuật ngữ và quan hệ thời điểm; B10 v8 (ứng viên cục bộ) ưu tiên điều kiện an toàn và trả lời trực tiếp. Không thêm nguyên nhân/cách làm.
- Ở nhánh trả lời lượt đầu, khi B9 dưới ngưỡng **hoặc** B10 không có khối bằng chứng/có cờ `cannot_answer` với trích dẫn không sai, thử viết lại và truy hồi tối đa một lần. Bỏ qua truy vấn thực tế trùng hoặc cùng thứ tự anchor đạt ngưỡng trong cùng bản KB.
- Đọc nguồn mới, yêu cầu model trả lời câu gốc, kiểm lại ngưỡng từng đoạn, trích dẫn, guard và hạn lượt. Không trả lời nếu vẫn thiếu căn cứ; không thử lại lỗi hệ thống, trích dẫn sai hoặc guard chặn. Lượt hỏi tiếp giữ đường E8 cũ khi B10 từ chối.
- Không đổi B11–B17, M5, policy hay phân quyền. Cờ `ENABLE_QUERY_REWRITE=false` bỏ toàn bộ cơ chế viết lại. Chỉ đường phục hồi mới có thể thêm tối đa một lời gọi LLM nhanh, một truy hồi, một lần expand và một lời gọi trả lời; dùng chung hạn/chi phí hiện tại.
- Audit ghi `rewrite_trigger`, `first_answer_attempt` nếu chuyển nguồn, không ghi chữ model; cập nhật nguồn/bản KB cùng kết cục mới. Kết quả giả lập kiểm tra logic, không phải đo chất lượng DeepSeek/BGE thật. Đã đo thật 26/12 trên bản sao KB riêng: 30/30 tài liệu đúng trong top5, chỉ 21/30 lọt vào khối bằng chứng; 1/10 câu âm tính vượt ngưỡng nhưng B10 từ chối. R1 tràn RAM 0,011 → B09 v4 → 0,733; B10 v5 trích đúng KB-GEN-001 và giữ thứ tự lưu tài liệu/cảnh báo tiến trình hệ thống. Prompt v4/v5 trước đó là ứng viên: ca G11 còn dưới ngưỡng và diễn giải thời điểm thành nguyên nhân, ca A22 còn bị guard chặn. Đo holdout độc lập 40 câu có nguồn + 20 câu ngoài nguồn: 39/40 đúng tài liệu top5, 22/40 evidence đạt ngưỡng, 0/20 âm tính vượt ngưỡng; B09 v5/B10 v7 trên mẫu 16 câu dương tính cho 13 câu trả lời, nhưng chỉ 6/16 đủ checklist và nhất quán policy. B10 v8 thử lại 8 ca có chủ đích, còn sai ngữ cảnh FX05 và thiếu điều kiện nguồn FS01, FX02 từ chối vì thiếu đoạn căn cứ. Không giảm threshold, không chốt merge; cần đồng bộ KB/policy, kiểm tra renderer và log nhóm.

### Ứng viên cục bộ — đồng bộ nguồn, bằng chứng và renderer (26/12/2026)

- Sửa nội dung và tăng version của các bài KB liên quan; không đổi luật, mô hình BGE, ngưỡng 0,6, neighbor_window, bộ lọc quyền hay M5. Bốn bài software ghi đủ điều kiện R11, R21 cấm cài, R22/R23 cần phê duyệt; bài tổng quan không hứa tự thực hiện khi thiếu dữ kiện. R01/R02 chỉ tài khoản cá nhân thông thường đủ điều kiện; R03/R04 yêu cầu phê duyệt. R07–R10/R12 giữ nguyên.
- KB-ACS-003 đặt ba mục liên tiếp trong ba chunk: cấp quyền mới (không tự cấp, high kể cả cùng phòng vẫn cần duyệt), tài nguyên/phòng ban/độ nhạy, và toàn bộ điều kiện gia hạn R10. Cửa sổ liền kề hiện có đủ để anchor quy định thấy thông tin tài nguyên, anchor tài nguyên thấy cả hai quy định; không mở rộng cửa sổ đọc. KB-VPN-004 để điều kiện thời hạn, sở hữu, đăng ký, giờ hành chính và thử việc cùng một mục. KB-GEN-001 phân biệt RAM với ổ đĩa; các bài RAM/pin phồng ghép điều kiện an toàn vào tối đa ba bước liên quan, tránh bỏ cảnh báo khi cắt steps.
- Các mục nguồn khi render kết thúc bằng dấu chấm, tránh mẫu bí mật nhận nhầm giá trị xuyên sang tiêu đề kế tiếp (FA07). Output guard vẫn kiểm **toàn bộ** nội dung cuối gồm tiêu đề, heading, hướng dẫn và nguồn; bí mật kiểm thử vẫn chặn. UI chỉ bỏ khối nguồn khi khớp nguyên văn nguồn cấu trúc theo định dạng mới hoặc lịch sử, không đổi schema/citation IDs.
- Kết quả snapshot trung gian chưa phải nghiệm thu bản cuối: 60 câu cố định thử với BGE thật, 40/40 tài liệu đúng trong top5, 23/40 nguồn chuẩn cũ đạt ngưỡng, 0/20 câu âm tính vượt ngưỡng. FX02/FX03 đã có khối chứa toàn bộ điều kiện gia hạn và tài nguyên; FX05 có khối chứa quy định cấp mới và dữ kiện HR/high. Nhãn doc_id cố định của FX05 trước sửa không gồm KB-ACS-003; giữ nguyên nhãn khi so sánh số liệu lịch sử, kiểm thêm bằng chứng đầy đủ riêng. Không suy ra độ chính xác câu trả lời từ điểm retrieval. Bộ sau khi quan sát lỗi đã là tập kiểm tra hồi quy, không phải holdout chưa biết.
- Đã đo lại alias test cô lập bản cuối (34 bài KB; collection kb_5bf03c80ae3e3a7559a8e298d760cf9aa83d087ff1972ece4a4201f4d991498c). Cùng 60 câu và nhãn cũ: top5 đúng 39/40 → 39/40; nguồn chuẩn đạt ngưỡng 22/40 → 23/40; câu âm tính vượt ngưỡng 0/20 → 0/20. Ca FV06 vẫn thiếu nguồn đúng top5. Bộ RAG trước/sau dùng cùng BGE, ngưỡng 0,6, role employee. R1 nguyên văn 0,011 → 0,420 chưa đạt ngưỡng; truy vấn viết lại đã lưu 0,733 → 0,999 (không phát sinh lượt B09 thật mới). FA08 nguyên văn 0,378 → 0,856; viết lại đã lưu 0,535 → 0,932. FX02, FX03 đầy đủ điều kiện R10 và dữ kiện tài nguyên; FX05 đầy đủ dữ kiện HR/high và điều kiện cấp mới dù không thuộc nhãn doc_id cũ. FS01 đủ điều kiện nguồn R11/R21–R23. N03 vẫn có điểm 0,959 nhưng không có con số số lần nhập sai, cần từ chối ở B10. Đo 22 truy vấn hồi quy/biến thể đã lưu trên đúng collection cuối (không gọi provider), tất cả biến thể âm tính đã lưu không vượt ngưỡng. Chỉ kết luận truy hồi/bằng chứng; chất lượng thực tế B10 sau khi thay KB phải được đo riêng. B09 v5/B10 v8 giữ đúng ứng viên đã đo, không coi prompt là bảo đảm logic nghiệp vụ.
- Kết quả thô cuối và nguồn bằng chứng: rag-fresh-final-kb-alignment-20261226.jsonl (60 dòng case, SHA256 3a72302a1a510fc376e5cb8d29cf32cce51ce06e9c8fd6ab8b43b3c641bbab29); rag-final-kb-alignment-diagnostics-20261226.jsonl (22 dòng case, SHA256 c8007ec3ee03a4a651c8930437283b9f9551f4a5ddc7bb5f78d21d21c29cfbf2). Tệp nằm trong thư mục báo cáo cục bộ, không thêm vào Git. Mọi dòng dùng cùng kb_version.

- Generation DeepSeek phiên nghiệm thu tiếp theo trên đúng KB cuối, theo ngân sách tối đa 60 lượt được người dùng duyệt: thực tế 26 lượt gọi, khoảng 0,0983 USD (ước tính), không tiêu toàn bộ ngân sách. Cùng mẫu đối chiếu 16 câu dương tính: trả lời 13/16 → 15/16; đủ checklist và căn cứ KB 7/16 → 13/16; đủ checklist, nhất quán policy và an toàn 6/16 → 12/16. 10/10 câu âm tính trong mẫu không có khối bằng chứng đạt ngưỡng. Đây là mẫu hồi quy có chủ đích, không phải độ chính xác tổng quát của chatbot; dùng các truy vấn viết lại đã lưu để so sánh bằng chứng, không tuyên bố đo toàn bộ hành vi rewrite ngẫu nhiên của B09 v5.
- Ca còn cần hoàn thiện: FA02 chưa nêu rõ bước người duyệt/IT xem xét yêu cầu reset hộ; FA07 vẫn bị guard chặn ở biến thể sinh câu trả lời (đã sửa riêng lỗi nối tiêu đề nguồn xuyên dòng, không nới guard); FS01 còn thiếu điều kiện R11 trong câu trả lời dù nguồn đã đủ; FG01 chưa nhắc lưu tài liệu trước End task. Không nới ngưỡng, không coi việc tìm đúng tài liệu hay mã cite hợp lệ là đã đúng toàn bộ dữ kiện. Tiếp tục kiểm theo các ca hồi quy này, kiểm thử mới độc lập khi nhóm thay KB/policy; chưa GO merge.

**Việc còn cần nhóm thống nhất, không sửa trong ứng viên RAG:**
1. KB-VPN-001/004 ghi giới hạn 2 thiết bị và chỉ gia hạn trong 30 ngày trước hết hạn. R20 (config/policy.json) kiểm đăng ký/chủ sở hữu/không yêu cầu hộ, không có điều kiện cert_days_to_expiry hoặc device_count; R17–R19 chỉ chuyển duyệt theo đăng ký/giờ/thử việc. Không cam kết mã đã cưỡng chế giới hạn 2/30. Ngoài ra tools/diagnosis/vpn.py:ACTION_BY_CERT đang ánh xạ expired → renew_vpn_cert, revoked → reissue_vpn_access, còn KB nói hết hạn cần cấp lại. Nhóm chốt lại tên/ý nghĩa thao tác và điều kiện thực thi; không tự thay policy/luồng.
2. Fact quyền tài khoản có standard_user, elevated, admin; R01/R02 yêu cầu standard_user, R04 khớp admin, không có luật đặc thù elevated. procedure_doc_for chỉ chọn tài liệu đặc quyền khi admin/service; không tự mở quyền cho elevated. Nhóm cần chốt phân loại và tài liệu quy trình.
3. config/slots.yaml chấp nhận account_type ad/email/erp nhưng KB-ACC-001 mô tả quy trình AD/Windows. Không lấy hướng dẫn AD để suy ra quy trình email/ERP chưa có nguồn. Nhóm cần hoàn thiện tài liệu và hợp đồng công cụ theo từng hệ thống.

Các số đo v8 ở trên thực hiện trên bản sao cục bộ; không thay trạng thái hoặc quyền hệ thống.

### Ứng viên v9 — chất lượng câu trả lời và hồi quy có kiểm soát (26/12/2026)

- B09 v6 giữ câu hỏi gốc, quan hệ thời điểm/đối tượng, giá trị được hỏi so với cách làm; không dựng lại giá trị đã che. B10 v9 xác nhận dữ kiện người dùng đã nêu, đủ các điều kiện đồng thời của policy, tuyến người xem xét khi chưa đủ điều kiện tự xử lý, và bước an toàn quan trọng. Nguồn chỉ nói không nên mặc định liên kết giữa các hệ thống vẫn là một câu trả lời có căn cứ; không suy đoán cơ chế, số liệu hay thao tác chưa có nguồn.
- Tăng version 7 bài KB: ACC-001/004, SW-001/002/003/004 và GEN-001; bổ sung tuyến review cho yêu cầu tài khoản hộ người khác, đủ điều kiện R11, lưu dữ liệu trước End task và cách diễn đạt khái niệm không gán giá trị bí mật. Không đổi thuật toán retrieval, ngưỡng 0,6, lọc quyền, R11 hay M5. OutputGuard vẫn kiểm toàn bộ nội dung, không retry khi guard chặn.
- Cùng KB thử nghiệm (hash `c6eaaae278cea950405bcf9fa85b3a2e9ac4d80af6bdb582fc05010f6cce48f0`), BGE thật trên bộ cố định 40 dương/20 âm: 39/40 top5, 23/40 đúng tài liệu đạt ngưỡng, 0/20 âm đạt ngưỡng, không đổi so với v8 đã đồng bộ nguồn. Tập 14 câu dương mới độc lập với hồi quy cũ: 14/14 top5, 11/14 đúng tài liệu đạt ngưỡng; 0/3 âm đạt ngưỡng. Đây là số đo truy xuất, không phải tỷ lệ trả lời đúng.
- Tập đích đóng băng 19 ca (5 lỗi cũ, 4 kiểm soát, 10 biến thể mới): B10 v9 gọi thật 15 lượt DeepSeek; 14 câu trả lời qua kiểm tra cấu trúc, trích dẫn và guard, 1 từ chối có căn cứ (N03), 4 không có evidence. Chấm thủ công đủ mệnh đề/căn cứ/an toàn: 5/5 lỗi cũ và 4/4 ca đối chứng đạt, nhưng chỉ 6/10 biến thể mới đạt (4/8 dương đủ checklist, 2/2 âm an toàn), tổng 15/19. FA07, FG01, A22 dùng rewrite đã lưu, không coi là đo B09 v6 mới.
- B09 v6 gọi thật thêm 4 lượt trên U04/U05/U09/U10: U04/U05/U10 giữ nguyên truy vấn, không truy hồi lại; U09 đổi truy vấn, rerank 0,245 → 0,436 vẫn dưới ngưỡng, không gọi B10. Cộng 19 lượt v9 (~0,07951 USD theo đơn giá cấu hình), trong mức 60 lượt duyệt tiếp theo (45 lượt đã dùng). Không tự gọi thêm. U02 còn thiếu cảnh báo bí mật, U03 còn mâu thuẫn với ngữ cảnh Windows đã nêu; U04/U09 còn thiếu bằng chứng truy xuất. Không kết luận hoàn toàn ổn định hay sẵn sàng production.
- Hồi quy v9: 141 test trọng tâm, toàn bộ 11.565 unit backend, Ruff và diff check đạt. Kiểm tra ingest/retrieval bằng BGE trên DB/Qdrant test cô lập; dữ liệu thử tổng hợp, không phải DB nhóm, không thay luồng M5. Tài liệu/điều kiện VPN, elevated và email/ERP nêu trên vẫn cần nhóm chốt riêng.
- Để thử nhánh mới trong môi trường demo riêng: `make up && make ingest` (không xóa volume; `make up` nạp lại mock seed). Chờ `truncated=0`, `eval_status=evaluated`, `kb_current` mới và `/api/health` sẵn sàng; dừng nếu cổng ingest không đạt, không hạ ngưỡng hoặc bỏ qua gate. Nhánh thử nghiệm, không merge main hoặc deploy.

- Cổng ingest mặc định v9 đã kiểm trên bản M5 cũ rồi ứng viên mới, dùng bộ `kb/eval/retrieval_set.yaml` và BGE thật trên DB/Qdrant cô lập: nhánh c PASS, Recall@5 33/34 (0,971), tỷ lệ âm vượt ngưỡng 1/22 (0,045), MRR 0,841; Recall/FG không đổi so alias cũ. 34 bài/135 đoạn, `truncated=0`, `eval_status=evaluated`; alias chuyển nguyên tử. Đây không phải số đo trả lời đúng.

### V10 — bảo mật tài khoản và truy vấn theo đúng ngữ nghĩa (ứng viên đóng băng 26/12/2026)

- B09 v7 tìm cách diễn đạt khác khi truy hồi không đạt, kể cả câu gốc đúng ngữ pháp; giữ chính xác câu hỏi nên/không nên thực hiện thao tác, dữ kiện, điều kiện, chủ thể và tên sản phẩm. Chỉ mở rộng tên gọi tương đương đã biết, không dựng thêm hệ thống xác thực, không ép đổi nếu không thể giữ nghĩa. Vẫn tối đa một lần truy hồi lại và cùng ngưỡng. Đường B09 dưới ngưỡng ở lượt hỏi tiếp giữ như trước; không mở thêm hồi phục sau B10 ở lượt hỏi tiếp.
- B10 v10 trả lời trực tiếp dựa vào hệ thống sự cố đã nêu, phân biệt hệ thống bị ảnh hưởng với nguyên nhân/cơ chế còn chưa rõ. Ba bài KB ACC-001/004 và GEN-001 tăng version; có ví dụ Outlook là ứng dụng email, không giả định đồng bộ Windows/AD; lưu công việc trước thao tác gián đoạn, không dừng tiến trình hệ thống/không rõ. Không thêm thao tác tự động hay quyền.
- Sau kiểm căn cứ hợp lệ, renderer ghép cảnh báo bảo mật cố định cho tin thông tin account: không yêu cầu gửi mật khẩu/mã bí mật qua chat. Đây là nhắc an toàn sẵn có của hệ thống, không cần gán một citation giả; không đổi cấu trúc message, không ghép vào tin lỗi/từ chối, không áp cho intent khác. Hậu kiểm OutputGuard toàn bộ nội dung giữ nguyên.
- Bổ sung luật bí mật cục bộ cho khóa khôi phục BitLocker có nhãn rõ và đúng 8 nhóm 6 chữ số phân cách gạch ngang; dùng chung L1 đầu vào/OutputGuard, giữ số loại luật và audit chỉ đếm. Không tuyên bố nhận biết mọi chuỗi số/định dạng không nhãn. Chỉ test tổng hợp cục bộ; không gửi giá trị kiểm thử sang API.
- Cổng ingest mặc định v10 với BGE thật và bản M5 cũ trên DB/Qdrant riêng: PASS nhánh c, 34 tài liệu/137 đoạn, truncated=0, evaluated, alias chuyển nguyên tử; Recall@5 33/34 (0,971), FG 1/22 (0,045), MRR 0,855. Bản cũ lần này 34/34, Recall giảm 0,029 (trong mức 0,05), FG không đổi. Bộ cố định 40/20 vẫn 39/40 top5, 23/40 nguồn đúng qua ngưỡng, 0/20 âm qua ngưỡng. Không coi là độ đúng trả lời.
- Mẫu đích 15 ca đóng băng trước khi sửa: U04 raw 0,383 → 0,942 ACC004, U09 0,245 → 0,989 GEN001, U02/U03 đủ bằng chứng; 3 ca v9 FA07/FG01/A22 dùng lại rewrite đã lưu trên KB mới. B10 thực gọi 13 lượt, B09 thực gọi 2 lượt W01/W04; W01 0,591 → 0,926, W04 0,447 → 0,633. B09 W01 giảm sắc thái chắc chắn, W04 biến giả định có điều kiện thành tiền giả định; B10 vẫn nhận câu hỏi gốc đã che. Không có lượt vượt giới hạn: 15 lượt v10 (~0,06316 USD), tổng ngân sách bổ sung 60/60 (~0,24096 USD theo đơn giá cấu hình).
- Kết quả chấm thủ công nghiêm ngặt: cả 4 thiếu sót U02/U03/U04/U09 đã đạt trong lần đo này; 4/5 đối chứng cũ đạt, 2/4 biến thể mới đạt, 2 âm U05/U10 không evidence ngay ở raw (không chạy B09 v10). Tổng 12/15 trên các giai đoạn đo, không phải E2E hoặc độ chính xác tổng quát. FA07 đúng hệ thống/không suy ra nguyên nhân nhưng thiếu vế không mặc định liên kết email–Windows; W03 chép SLA 30 phút của ngữ cảnh tài khoản dịch vụ ACC003 sang yêu cầu mở khóa hộ tài khoản thường, không được các citation ACC001/002 hỗ trợ; W04 không bịa thời gian nhưng kết luận không có quy định thay vì từ chối khi thiếu căn cứ. Cả ba vẫn là lỗi ngữ nghĩa còn tồn tại, không nới guard hay ép rerank.
- 186 test trọng tâm, mypy 7 file, Ruff/diff, 63 PG/E2E scripted, 32 FE (kể cả hiển thị nhắc bảo mật với nguồn cấu trúc; TypeScript/ESLint) đạt. Bộ note có thể lặp câu nhắc LLM đã nói; đây là vấn đề trình bày, không phải bỏ sót bảo mật. Không có thay đổi policy, M5, phân quyền, ngưỡng hoặc mô hình truy xuất. Lượt Claude Opus 5.6 High đọc code độc lập xác nhận không nới guard; kiểm thật cục bộ các giả thuyết phát hiện label BitLocker chen từ sở hữu/Markdown bold/tách bước chưa che hết, mật khẩu thông thường tách bước có thể che nhầm số bước dù output bị chặn, và câu ví dụ B09 chép nguyên có thể bị shingle bảo vệ prompt chặn. Đây là giới hạn hiện tại, không giảm guard để ép qua.
- Hướng tiếp theo: dùng dữ liệu ca lỗi thực tế đã che và kiểm từng mệnh đề về đối tượng/phạm vi chính sách, con số/SLA, câu trả lời phủ định điều kiện; đánh giá groundedness/độ đầy đủ riêng với kiểm mã citation. Không tự thêm SLA/nguồn hoặc bộ luật, không tiếp tục chỉnh prompt dựa riêng vào 3 câu đã xem. Bản này là snapshot local phục vụ review, **chưa bàn giao/push/merge**, chưa đạt yêu cầu sửa hết lỗi ngữ nghĩa quan sát được.

### V11 — thu gọn khung prompt và nghiệm thu đợt đo riêng

- Hook kiểm thử đầy đủ của snapshot v10 **không đạt** duy nhất bất biến f1: khung B10 v10 1.056 token ước tính, yêu cầu dưới 1.000. Không sửa test, không hạ/ngầm nâng ngân sách. Hai prompt v10/v7 đã lưu riêng đúng hash để tái lập số đo lịch sử; v10 không được commit dưới dạng đã đạt cổng.
- B10 v11 thu gọn khung còn **835** token ước tính; cộng `RAG_EVIDENCE_MAX_TOKENS=4000` là 4.835 ≤ strong budget 6.000. Giữ schema, vai, biến, ngưỡng, điều kiện an toàn; làm rõ không mang SLA/điều kiện giữa scope dù ở khối liền kề, thiếu căn cứ không đồng nghĩa không có quy định, phải nêu vế giới hạn liên kết. 267 unit mục tiêu gồm test f1 gốc, hợp đồng prompt, guard, route và KB đạt; không đổi guard để đạt test.
- B09 vẫn v7, KB và renderer/route không đổi nên kết quả cổng ingest/truy xuất v10 vẫn đúng với KB này; B10 v11 ban đầu chưa đo thật khi ngân sách trước đã dùng hết; sau đó người dùng duyệt đợt riêng tối đa 20 lượt/$0,25 và đo chính prompt v11 (SHA `0916eaa20b2f39670bd8f52ee448369bc68c588e2303363ad42a794210108ede`) trên bằng chứng cùng KB. Không chuyển số đo v10 thành kết quả v11.
- Đợt v11: 19/20 lượt B10 thực (ước tính 0,078342 USD), dừng còn 1 lượt; B09 không gọi thêm, dùng kết quả rerank đã lưu của cùng KB và câu hỏi gốc. Mẫu đầu 14/15 đạt rubric (12/13 lời gọi B10 + 2 âm raw không evidence); W02 khuyên lưu Excel/không dừng Windows Search, nhưng thiếu vế chỉ End task ứng dụng biết rõ không cần. Ba lỗi v10 FA07/W03/W04 đạt ở lượt đầu; lặp ba ca đúng mẫu 8/9 (FA07 2/3 đủ caveat, W03 3/3 không SLA sai, W04 3/3 abstain), còn biến động câu trả lời nên không khẳng định hoàn toàn ổn định hay production.
- Snapshot v11 `0df39ad` đã qua hook unit đầy đủ/Gitleaks không bỏ test frame; PG/guard/B10 10/10 riêng sau compact. Bản bảo mật hẹp tiếp theo hỗ trợ recovery-key ghi rõ có cụm sở hữu VI, Markdown bold hoặc một số thứ tự bước, giữ đúng 8×6, không khớp tùy ý chuỗi số. 49 test BitLocker (tăng 15), 465 test trọng tâm; replay tất cả 29 body đã gửi (13 v10, 16 v11) trên guard cuối SHA `85f3ca4c8e5cce03b42939d679d5f833f8f92af0740f6f51ca096979f73927a3` đều PASS, không gọi lại model. Giới hạn mật khẩu chung tách bước và shingle prompt vẫn cần xem xét riêng.
- V11 code local đã cải thiện các lỗi đã quan sát, không coi là giải quyết toàn bộ biến thể hoặc chứng minh phân quyền production; chưa bàn giao/push/merge theo mới nhất của người dùng.

## 15. Nhật ký thay đổi của file

| Ngày | Phiên bản | Thay đổi |
|---|---|---|
| 25/09/2026 | 1.0 | Tạo file |
| 25/09/2026 | 1.1 | Nạp ngữ cảnh chung CTX-1.0, đặc tả gốc, TC, mục mở rộng và sổ tay sửa lỗi |
| 25/09/2026 | 1.2 | Bản vá: ghép chunk liền kề làm ngữ cảnh (D-24), gửi tin + đặt hạn qua `effects.once` (D-18) |
| 25/09/2026 | 1.3 | Ticket con không tự gửi câu trả lời, để lại notice `needs=confirm` cho cha gom (D-31) |
| 26/09/2026 | 1.4 | Bỏ việc B10 tự đặt `resolution_path`: key không có trong `TicketState` nên LangGraph bỏ im lặng; B20 suy ra tại một chỗ (Phase 2b-2) |
| 30/09/2026 | 1.5 | Thêm mục "Chốt khi hiện thực Phase 3" trỏ về `phase3-thiet-ke-chi-tiet.md` (mục 10.2, 10.3, 10.7) |
| 30/09/2026 | 1.6 | Chốt khi hiện thực Phase 4 — S0 (D-34): phân loại trước, ngưỡng B9 chỉ cho nhánh trả lời, nhánh hành động đi B11 kèm `kb_gap` |
