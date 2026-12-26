"""Node chờ `S_CLARIFYING` (B11) — node THẬT (phase3 mục 10.4, 8.6; PLAN-3g chốt P2, P3, Q-3g-4). Bản giả (gate2,
`FAKE_SCENARIO`): `graph/nodes/fake/clarify_wait.py`. KHÔNG side effect nào trước `interrupt()` — resume chạy lại node từ đầu.

Sau `interrupt()`, thứ tự cố định:
1. `screen_reply` (L0 + L2) trên câu trả lời — khớp → `security_events(injection_detected)` qua `effects.once` → E0
   `injection_in_reply`; câu trả lời KHÔNG vào `conversation`, không gọi LLM (3-Q3).
2. Hết hạn 24 h (worker) → E4 `clarify_timeout`.
3. Che L1 bằng `redact_text` THUẦN (P3, Q-3g-4 — API đã che, node không tin đầu vào; không ghi sự kiện/notice lần hai). Từ
   đây CHỈ bản đã che được gửi LLM, đưa vào `sanitize_slots`, lưu `conversation`; bản thô không lưu ở đâu cả.
3b. (D-84, 12/11) Câu trả lời xin thao tác NGƯỢC ("thôi đừng gia hạn", "khoá hẳn", "gỡ…" — `domain/reverse_action`) → E1
   `reverse_action_requested`, câu trả lời (đã che) vào `conversation`, KHÔNG gọi LLM trích slot, không dựng hành động.
3c. (12/11) Ticket `account`, câu trả lời nhắc tài khoản dịch vụ bên ngoài ("Gmail cá nhân", Zalo… — `domain/personal_account`) → E1
   `out_of_scope` như B3, không trích slot (không để "Gmail" thành `account_type=email` rồi đặt lại email CÔNG TY).
4. LLM fast `b11_extract_slots` (biến `question` = chữ của tin `kind="question"` CUỐI trong `conversation` — câu B11 vừa gửi, đã qua
   dọn khoá slot + output guard, kể cả câu cố định L-03; không có → "" — M4 bn-a) → `sanitize_slots(spec, got.slots, text=bản đã che,
   allowed=missing)` (P2: slot phải có trong CÂU TRẢ LỜI — câu hỏi KHÔNG vào `text`, chỉ nhận slot đang thiếu, key fact bị bỏ — 3-Q1). Không slot sạch hoặc LLM báo lạc đề → `off_topic_streak`+1;
   2 lần liên tiếp → E4 `off_topic_twice` [Chốt].
5. Còn lại → `S_CLARIFYING` → `b11_slots` (hỏi tiếp hoặc dựng Action).
   Q-T20a-6 (Phase 5 T20a, duyệt DỪNG 2): `target_user` bị `sanitize_slots` bỏ (BẤT KỲ lý do, kể cả `unknown_key` vì không phải
   slot đang thiếu) → người dùng nhắm NGƯỜI KHÁC ở lượt trả lời → ghi `ctx_flags={"target_is_other": True}` (như B3, Q-T20a-4);
   không thêm giá trị slot vào audit. B11 không ghi `ctx_flags`; B12 `build_ctx` đọc.
   be-target-guard (L-03): cờ còn bật khi intent ∈ {account, access}, slot (đã gộp) CHƯA có `target_user` hợp lệ VÀ câu TRẢ LỜI nêu
   người khác hoặc có khoá bị bỏ `unknown_key` NGOÀI `spec.keys` (khoá đã khai báo mà không đang hỏi KHÔNG tính) —
   `domain/target.target_check`. Không bao giờ hạ cờ. `detail` thêm `other_target_mention`, `other_target_reason` (không câu/token).

Q1 (D-75, ĐP 09/11): `triage == "waiting"` (B3 vừa hỏi câu phân loại) → sau bước 1–3 (DÙNG CHUNG: E0 trước, rồi timeout E4, rồi che L1)
KHÔNG trích slot, KHÔNG gọi LLM: `redacted_request` = câu gốc (đã che) + "\n" + câu trả lời (đã che), ≤ `TEXT_MAX` (giữ NGUYÊN câu trả lời,
cắt phần ĐẦU câu gốc ở ranh giới từ — `messages.combine_triage`; ĐP chốt điểm 3) → `S_CLARIFYING → S_SCREENING` (step B11 như mọi goto của node chờ này — g25, event
`triage_reply`, `triage="done"`) → B2 sàng lọc ĐẦY ĐỦ câu ghép → B3 lần 2. Audit: `reply_chars` (số), `combined_trimmed` (bool).

Lỗi LLM → E2 `llm_schema_error`/`llm_unavailable`; hết hạn cả lượt → E2 `turn_budget_exceeded` (bắt tường minh, `step="B11"`).
Audit `detail`: key slot bị bỏ + lý do (chỉ key đã khai báo — Q-3f-5), cờ lạc đề — không câu người dùng, không giá trị slot.
"""

from typing import Any

from langgraph.types import interrupt

from app.core.hashing import hash_action
from app.core.turn_budget import TurnBudgetExceeded
from app.domain.exit_codes import ExitCode
from app.domain.messages import combine_triage, last_question, rejection_msg, user_msg
from app.domain.personal_account import personal_account_mentioned
from app.domain.requester_choice import (
    CONSENT_CANCELLED_TEXT,
    CONSENT_EXPIRED_TEXT,
    CONSENT_STOP_NOTE,
    ActionConsent,
    read_action_consent,
    read_need_choice,
)
from app.domain.reverse_action import reverse_action_kind
from app.domain.slots import audit_dropped, sanitize_slots
from app.domain.states import (
    S_CLARIFYING,
    S_ESCALATED,
    S_REJECTED,
    S_RETRIEVING,
    S_SCREENING,
)
from app.domain.target import requester_id_of, target_check
from app.graph import effects
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.graph.goto import goto
from app.graph.tracing import NodeFn
from app.guard.screen import screen_event
from app.llm import LLMBudgetExceeded, LLMSchemaError, LLMUnavailable
from app.llm.schemas import ExtractSlotsOut


def make(deps: NodeDeps) -> NodeFn:
    known = deps.slots.declared_names

    async def clarify_wait(state: Any) -> dict[str, Any]:
        ev = interrupt({"wait": "clarify"})
        raw = str(ev.get("text") or "")
        if (hit := screen_event(raw, ev)) is not None:  # 3-Q3: trước mọi nhánh, trước khi che hay gửi LLM; D-92: cả bản gốc
            await effects.once(
                state, "security_event", deps.security_events.record, "injection_detected",
                ticket_id=state["ticket_id"], detail={"layer": "regex_reply", "pattern_id": hit.id}, step="B11",
            )  # fmt: skip
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="injection_in_reply",
                exit_code=ExitCode.E0.value, escalation_reason_detail="injection_in_reply",
            )  # fmt: skip
        if state.get("action_consent") is not None:
            # Existing screening still runs first. The command is never interpreted by LLM.
            return await _requester_reply(state, ev, deps.privacy.redact_text(raw).text)
        if ev["kind"] == "timeout":
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="clarify_timeout",
                exit_code=ExitCode.E4.value, escalation_reason_detail="clarify_timeout",
            )  # fmt: skip
        text = deps.privacy.redact_text(raw).text  # P3: từ đây chỉ dùng bản ĐÃ CHE
        if state.get("need_choice") is not None:
            pending = read_need_choice(state["need_choice"])
            selected = pending.choose(
                text, ticket_id=state["ticket_id"], actor_id=ev.get("actor_id"), now=current_run().clock.now(),
            ) if pending is not None and ev.get("kind") == "user_reply" else None
            if pending is None or selected is None:
                return await goto(
                    state, S_ESCALATED, next_node="b20_audit", step="B11", event="need_choice_invalid",
                    exit_code=ExitCode.E4.value, escalation_reason_detail="clarification_exhausted", need_choice=None,
                )  # fmt: skip
            return await goto(
                state, S_RETRIEVING, next_node="b10_route", step="B11", event="need_choice_selected",
                need_choice=pending.model_copy(update={"selected": selected}).model_dump(mode="json"),
                audit_detail={"selected_mode": selected},
                conversation=[user_msg("Hướng dẫn" if selected == "info" else "Thực hiện")],
            )  # fmt: skip
        if state.get("triage") == "waiting":  # Q1: trả lời câu hỏi phân loại → về B2 với câu ghép (không LLM ở đây)
            combined, trimmed = combine_triage(str(state["redacted_request"]), text)
            return await goto(
                state, S_SCREENING, next_node="b02_screen", step="B11", event="triage_reply",
                audit_detail={"reply_chars": len(text), "combined_trimmed": trimmed}, redacted_request=combined,
                triage="done", triage_reply_chars=len(text), conversation=[user_msg(text)],
            )  # fmt: skip
        info: dict[str, Any] = {"prompt": None, "llm_error": None, "off_topic": None, "streak": None,
                                "other_target_mention": False, "other_target_reason": None, "reverse_action": None,
                                "personal_account": False, **audit_dropped({}, known)}  # fmt: skip
        if (kind := reverse_action_kind(text, {str(state.get("intent") or "")})) is not None:  # D-84: "thôi đừng gia hạn…" → người
            info["reverse_action"] = kind
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="reverse_action_requested", audit_detail=info,
                exit_code=ExitCode.E1.value, conversation=[user_msg(text)], escalation_reason_detail="reverse_action_requested",
            )  # fmt: skip
        if personal_account_mentioned(text, {str(state.get("intent") or "")}):  # 12/11: hỏi "email hay ERP?" → "Gmail cá nhân"
            info["personal_account"] = True
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="intent_out_of_scope", audit_detail=info,
                exit_code=ExitCode.E1.value, conversation=[user_msg(text)], escalation_reason_detail="out_of_scope",
            )  # fmt: skip
        try:
            return await _extract(state, text, info)
        except TurnBudgetExceeded:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="turn_budget_exceeded", audit_detail=info,
                exit_code=ExitCode.E2.value, conversation=[user_msg(text)],
                escalation_reason_detail="turn_budget_exceeded",
            )  # fmt: skip

    async def _requester_reply(state: Any, ev: dict[str, Any], text: str) -> dict[str, Any]:
        receipt = read_action_consent(state.get("action_consent"))
        action = state.get("intended_action")
        selected = receipt.choose(
            text, ticket_id=state["ticket_id"], actor_id=ev.get("actor_id"), action_hash=hash_action(action),
            now=current_run().clock.now(),
        ) if receipt is not None and action is not None and ev.get("kind") == "user_reply" else None
        bound = (
            receipt is not None and action is not None and receipt.ticket_id == state["ticket_id"]
            and receipt.requester_id == requester_id_of(state) and receipt.action_hash == hash_action(action)
            and receipt.selected is None
        )
        if bound and receipt is not None:
            if selected == "cancelled":
                return await _close_requester(state, receipt, cancelled=True)
            if current_run().clock.now() >= receipt.expires_at:
                return await _close_requester(state, receipt, cancelled=False)
        if receipt is None or selected != "confirmed":
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="requester_confirmation_stopped",
                exit_code=ExitCode.E5.value, escalation_reason_detail="recheck_failed", escalation_note=CONSENT_STOP_NOTE,
                audit_detail={"consent": "invalid", "write_calls": 0}, risk=None, consent_stop="invalid",
            )  # fmt: skip
        return await goto(
            state, S_CLARIFYING, next_node="b11_slots", step="B11", event="requester_confirmed",
            action_consent=receipt.model_copy(update={"selected": selected}).model_dump(mode="json"),
            audit_detail={"consent": "confirmed", "action_hash": receipt.action_hash},
            conversation=[user_msg("Xác nhận thực hiện")],
        )  # fmt: skip

    async def _close_requester(state: Any, receipt: ActionConsent, *, cancelled: bool) -> dict[str, Any]:
        outcome = "cancelled" if cancelled else "expired"
        text = CONSENT_CANCELLED_TEXT if cancelled else CONSENT_EXPIRED_TEXT
        ref = await effects.once(
            state, "notify_user", deps.notifier.notify_user, state["ticket_id"], text, "none",
            step="B12", sub="requester_confirmation_closed",
        )  # fmt: skip
        updated = receipt.model_copy(update={"selected": "cancelled"}) if cancelled else receipt
        message = {**rejection_msg(text, ref), "origin": f"requester_{outcome}"}
        messages = [user_msg("Hủy thao tác"), message] if cancelled else [message]
        return await goto(
            state, S_REJECTED, next_node="b20_audit", step="B11", event="requester_confirmation_closed",
            action_consent=updated.model_dump(mode="json"), consent_stop=outcome,
            risk=None, close_reason=None, exit_code=None, conversation=messages,
            audit_detail={"consent": outcome, "write_calls": 0},
        )  # fmt: skip

    async def _extract(state: Any, text: str, info: dict[str, Any]) -> dict[str, Any]:
        missing = list(state.get("missing_slots") or [])
        try:
            got, meta = await deps.llm.complete(
                "fast", "b11_extract_slots",
                {"text": text, "missing": missing, "intent": state["intent"], "question": last_question(state)},
                ExtractSlotsOut,
            )  # fmt: skip
        except LLMSchemaError as exc:
            info["llm_error"] = type(exc).__name__
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="llm_schema_error", audit_detail=info,
                exit_code=ExitCode.E2.value, conversation=[user_msg(text)], escalation_reason_detail="llm_schema_error",
            )  # fmt: skip
        except (LLMUnavailable, LLMBudgetExceeded) as exc:
            info["llm_error"] = type(exc).__name__
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="llm_unavailable", audit_detail=info,
                exit_code=ExitCode.E2.value, conversation=[user_msg(text)], escalation_reason_detail="llm_unavailable",
            )  # fmt: skip
        spec = deps.slots.intents[state["intent"]]
        prefixes = deps.slots.device_prefixes  # Q4
        clean, dropped = sanitize_slots(spec, got.slots, text=text, allowed=frozenset(missing), device_prefixes=prefixes)  # 3-Q1 + P2
        if got.off_topic:
            clean = {}  # prompt requires off-topic => no slots; never build from contradictory model output
        merged = {**(state.get("slots") or {}), **clean}
        mention, reason = target_check(state["intent"], merged, dropped, spec.keys, text, requester_id_of(state),
                                       device_prefixes=prefixes)  # L-03  # fmt: skip
        streak = 0 if clean and not got.off_topic else int(state.get("off_topic_streak") or 0) + 1
        info.update(prompt=f"{meta.prompt_id}@{meta.prompt_version}", off_topic=got.off_topic, streak=streak,
                    other_target_mention=mention, other_target_reason=reason, **audit_dropped(dropped, known))  # fmt: skip
        if streak >= 2:  # [Chốt] lạc đề 2 lần liên tiếp
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="off_topic_twice", audit_detail=info,
                exit_code=ExitCode.E4.value, off_topic_streak=streak, conversation=[user_msg(text)],
                escalation_reason_detail="off_topic_twice",
            )  # fmt: skip
        flags = {"ctx_flags": {"target_is_other": True}} if reason is not None else {}  # Q-T20a-6 + L-03
        return await goto(
            state, S_CLARIFYING, next_node="b11_slots", step="B11", event="user_replied", audit_detail=info,
            slots=merged, off_topic_streak=streak, conversation=[user_msg(text)],
            **flags,
        )  # fmt: skip

    return clarify_wait
