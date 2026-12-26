"""B20 — ghi kết quả cuối, điểm log 8, escalate L2 (B20 mục 2, 5, 5.1; D-18, D-27, D-30).

Thứ tự (lệch mã giả có chủ đích — quyết định Q-C 2b-2):
1. `finalize_once` TRƯỚC: `UPDATE tickets … WHERE final_state IS NULL`, trả dòng ĐANG CÓ trong DB.
2. Điểm log 8 ghi từ CHÍNH dòng đó (khoá idempotent theo lượt). Mã giả ghi audit trước: B20 lỗi giữa
   hai bước rồi chạy lại sau vài phút thì audit giữ `total_duration` lần 1, `tickets` giữ lần sau — hai
   nguồn lệch nhau. Làm ngược lại thì audit và `tickets` luôn giống hệt.
3. Có `exit_code` (cha đóng bình thường không bao giờ có — D-30; cha đi đường lỗi CÓ — T20b Q-T20b-5): `effects.once("escalation_create")` (priority lấy từ
   bảng `exit_code_priority`, ghi chú bàn giao 4 phần theo mẫu) + `effects.once("notify_user")` với tin
   theo mã [Chốt 7.1] (Q3 M5: `CodeTemplate.user_message_for(reason)` — câu theo lý do nếu mẫu khai `user_message_by_reason`, hiện chỉ
   E5 và E1; D-98 (17/11): E1 `injection_suspected` dùng câu riêng của E1 (không mượn mẫu E0), E0 có câu nêu lý do chung; D-76: cờ ENABLE_IT_HELP bật → `user_message_it_help` nếu mã khai — E1;
   Q13c: trong cùng phiên đã có ticket khác kết thúc bằng mã có `user_message_repeat` (E1/E3/E4) → biến thể lần lặp, bớt lặp câu phạm vi). Tin nằm trong `conversation` của checkpoint (không thêm bảng): trả về cùng lượt
   nên chạy lại cũng chỉ có một tin.

Không làm ở đây: `wake_parent` (runner gọi SAU khi nhả khoá ticket con — tránh deadlock, 2b-Q7);
cảnh báo E0/E7/E9 (M9 Phase 7, P9 luật 2, 4); hộp thư `child_notices` của ticket con (Phase 5).
Exception ở đây: boundary ghi audit rồi ném tiếp → worker chạy lại, có giới hạn (2b-Q6).
"""

import logging
from typing import Any

from langgraph.graph import END

from app.audit.final import summarize_final
from app.audit.handoff import HandoffNote, build_handoff, is_deny_case
from app.domain.children import (
    CHILDREN_STATUS_UNAVAILABLE,
    HANDOFF_CHILDREN,
    handoff_children_line,
)
from app.domain.messages import factor_reason_labels
from app.graph import effects
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.graph.goto import audit_key
from app.graph.tracing import NodeFn

log = logging.getLogger(__name__)
POINT_8_EVENT = "closed"
# Phase 5 T20b Q-T20b-5 (i) — lệch D-30 CÓ CHỦ ĐÍCH: cha chỉ có `exit_code` khi đi đường LỖI (E2 hạ tầng / E9 boundary, recover cạn,
# E7 khi `begun`…); khi đó cha có escalation + tin theo mã như ticket lá, MỌI mã (duyệt MẪU B lượt 2: bỏ giới hạn E2/E9), để L2 và người
# dùng THẤY (cha lỗi có thể để con treo). Cha đóng bình thường (tổng hợp từ con — `parent_wait`) không bao giờ có `exit_code` → không
# escalation (D-30 giữ nguyên). Q-T20b-9 (i): ghi chú bàn giao của cha lỗi thêm vào `done_so_far` MÃ trạng thái từng con (đọc DB —
# `tickets.children_status`; chỉ mã + id con, không chữ người dùng) để L2 tự kiểm con nào đã chạy B17 / đang chờ người dùng / chưa
# khởi động; nhãn `close_reason` của con KHÔNG đổi. Danh sách con đọc từ DB theo `parent_ticket_id`, KHÔNG theo `state.children` (cha E9
# ngay ở B3 chạy lại — `SplitChanged` — chưa có `children` trong checkpoint mà dòng con đã tạo; soát lượt 4 mục 4); ticket lá → không dòng.


# D-98 (17/11): vế lý do của tin E5 — tối đa REASON_MAX nhãn, theo thứ tự B14 chọn (ca `llm_high_risk`) hoặc luật deny (`policy_deny`).
REASON_MAX = 3
_REASON_SOURCES = {"llm_high_risk": "factors", "policy_deny": "rule"}


def user_reason_suffix(state: Any, templates: Any) -> str:
    """Hàm thuần: " Lý do chính: a; b." cho E5 `llm_high_risk` (`state.risk_factors`) / `policy_deny` (`risk.matched_rule_id`), hoặc
    "" — chỉ ghép nhãn cố định của `escalation_templates.yaml` theo MÃ, không chép chữ tự do nào của LLM hay người dùng."""
    if state.get("exit_code") != "E5":
        return ""
    source = _REASON_SOURCES.get(str(state.get("escalation_reason_detail") or ""))
    raw = state.get("risk")
    risk = raw.model_dump(mode="json") if hasattr(raw, "model_dump") else (raw or {})
    if source is None or not isinstance(risk, dict):
        return ""
    if source == "rule":
        label = templates.user_reason_rules.get(str(risk.get("matched_rule_id") or ""))
        labels = [label] if label else []
    else:
        labels = factor_reason_labels(state.get("risk_factors") or (), templates.user_reason_factors, REASON_MAX)
    if not labels:
        return ""
    return f" {templates.reason_prefix} {'; '.join(labels[:REASON_MAX])}."


# D-98 (TA chốt 17/11) thay D-52 (ĐT 4.4): E1 `injection_suspected` KHÔNG còn mượn tin trung tính của E0 — mẫu E1 có câu riêng theo lý
# do (`user_message_by_reason.injection_suspected`), nói rõ vì sao chuyển mà không nêu điểm hay lớp chặn. Chặn nhầm câu gộp nhiều việc
# là ca thường gặp (kiểm 17/11), người dùng cần biết lý do và cách gửi lại.


def make(deps: NodeDeps) -> NodeFn:
    async def b20_audit(state: Any) -> dict[str, Any]:
        run = current_run()
        ticket_id = state["ticket_id"]
        now = run.clock.now()
        summary = summarize_final(
            state, created_at=await deps.tickets.created_at(ticket_id),
            total_turns=await deps.tickets.count_turns(ticket_id), now=now,
        )  # fmt: skip
        stored = await deps.tickets.finalize_once(ticket_id, summary)

        loop_seq = int(state.get("reasoning_loops", 0) or 0)
        await run.audit.record({
            "ticket_id": ticket_id, "turn_id": run.turn_id, "loop_seq": loop_seq,
            "idempotency_key": audit_key(ticket_id, "B20", POINT_8_EVENT, run.turn_id, loop_seq),
            "step": "B20", "event": POINT_8_EVENT, "from_status": state["status"],
            "to_status": state["status"], "created_at": now,
            "final_state": stored.final_state, "exit_code": stored.exit_code,
            "block_reason": stored.block_reason, "close_reason": stored.close_reason,
            "total_turns": stored.total_turns,
            "total_duration_seconds": stored.total_duration_seconds,
            "detail": {"resolution_path": stored.resolution_path,
                       "aggregate_status": stored.aggregate_status,
                       **({"consent_stop": state["consent_stop"]} if state.get("consent_stop") in {"cancelled", "expired"} else {})},
        })  # fmt: skip

        update: dict[str, Any] = {"next": END}
        code = state.get("exit_code")
        if code:  # cha chỉ có `exit_code` khi đi đường LỖI (T20b Q-T20b-5) — mọi mã đều escalate
            note = build_handoff(
                state, deps.templates, retrieval_threshold=deps.constants.RETRIEVAL_THRESHOLD
            )  # S0-A1: tài liệu dưới ngưỡng ghi rõ "không dùng làm căn cứ"
            note = await _with_children(note, ticket_id)  # Q-T20b-9 (i) — no-op khi không có con
            await effects.once(
                state, "escalation_create", deps.escalations.create, step="B20",
                ticket_id=ticket_id, exit_code=code,
                reason_detail=state.get("escalation_reason_detail"),
                handoff_note=note.model_dump(),
                is_deny_case=is_deny_case(code, state.get("escalation_reason_detail")), created_at=now,
            )  # fmt: skip
            # Q3 M5: câu theo `escalation_reason_detail` nếu mã khai báo (E5), không thì câu mặc định của mã
            # D-76: cờ ENABLE_IT_HELP bật → câu có vế "hướng dẫn sự cố IT thường gặp" nếu mã khai (hiện chỉ E1)
            text = deps.templates.of(code).user_message_for(
                state.get("escalation_reason_detail"), it_help=deps.enable_it_help,
                repeat=await _session_repeats(state, code, ticket_id),
            ) + user_reason_suffix(state, deps.templates)  # fmt: skip
            if state.get("consent_stop") == "invalid":
                text = ("Chưa thực hiện thao tác nào vì không có xác nhận hợp lệ cho thao tác hiện tại. IT chỉ kiểm tra an toàn, "
                        "không thực hiện thay. Nếu vẫn cần, hãy tạo yêu cầu mới.")  # fmt: skip
            ref = await effects.once(
                state, "notify_user", deps.notifier.notify_user, ticket_id, text, "none", step="B20"
            )
            update["conversation"] = [
                {"role": "assistant", "kind": "escalation", "text": text, "ref": ref}
            ]
        return update

    async def _session_repeats(state: Any, message_code: str, ticket_id: str) -> int:
        """Q13c: số ticket khác trong cùng phiên đã nhận câu cùng nhóm (mã có `user_message_repeat`) — 0 khi mã không có biến thể, thiếu
        `session_id` hoặc đọc store lỗi (câu đầy đủ; KHÔNG chặn escalation — log chỉ tên lớp lỗi)."""
        codes = deps.templates.repeat_codes
        session_id = state.get("session_id")
        if message_code not in codes or not session_id:
            return 0
        try:
            return await deps.tickets.session_exit_count(str(session_id), codes, exclude=ticket_id)
        except Exception as exc:  # noqa: BLE001 — chỉ chọn câu; escalation + tin phải đi
            log.warning("B20 %s: đếm ticket cùng phiên lỗi (%s) — dùng câu đầy đủ", ticket_id, type(exc).__name__)
            return 0

    async def _with_children(note: HandoffNote, ticket_id: str) -> HandoffNote:
        """Đọc trạng thái con lỗi (DB) → ghi mã cố định, KHÔNG chặn escalation (soát lượt 4 NGHI (a)); log chỉ tên lớp lỗi."""
        try:
            rows = await deps.tickets.children_status(ticket_id)
        except Exception as exc:  # noqa: BLE001 — chỉ phần phụ của ghi chú bàn giao; escalation phải tạo được
            log.warning("B20 %s: đọc trạng thái ticket con lỗi (%s) — ghi %s", ticket_id, type(exc).__name__, CHILDREN_STATUS_UNAVAILABLE)
            line = HANDOFF_CHILDREN.format(items=CHILDREN_STATUS_UNAVAILABLE)
        else:
            if not rows:
                return note
            line = handoff_children_line(rows)
        return note.model_copy(update={"done_so_far": f"{note.done_so_far} {line}"})

    return b20_audit
