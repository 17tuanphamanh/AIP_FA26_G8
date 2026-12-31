"""B11 — node THẬT, VPN (Phase 3) + account/software/access (T20a) (phase3 mục 10.4; PLAN-3g chốt P4–P8, P6 (a), Q-3g-6, Q-3g-7, f4). Node giả (Phase 2,
`FAKE_SCENARIO`): `graph/nodes/fake/b11_slots.py`. Node chờ: `graph/nodes/clarify_wait.py`.

1. `missing` = slot bắt buộc (`config/slots.yaml`) chưa có trong `slots` — T20a P4: `IntentSlots.missing` = `required` thiếu + (khi
   đã có slot `action`) `required_by_action[action]` thiếu, theo thứ tự khai báo (VPN không có `required_by_action` → như cũ).
2. Đủ slot → `validate_targets` (P6 (a)): gọi SONG SONG đúng các tool có `device_id` trong `arg_slots`
   (`check_device_registered`, `check_vpn_cert_expiry`; `caller_step="B11"`) cho `slots.device_id`. Lỗi hệ thống → E2
   `target_check_error`; 404/rỗng = dữ liệu (máy không tồn tại → `device_registered=false`, luật quyết). `infer_vpn` (tên
   thật) tính lại fact PHỤ THUỘC MÁY: bỏ mọi giá trị máy cũ, giữ fact theo người; BỎ `slots` mà `infer_vpn` trả (không tự đặt
   `action`/`device_id` — máy người khác không bao giờ sinh hành động). `build_action` chỉ từ slot đã sanitize + metadata +
   facts (P8; key lạ → `FactKeyViolation` → E9).
   **T20a (phase5 5.1.5):** VPN giữ nguyên từng dòng trên. Intent trong `DIAGNOSERS` (account, software, access):
   `module.target_calls(requester, slots)` (đủ bộ tool trên slot cuối) → lỗi hệ thống → E2 `target_check_error` →
   `facts = module.infer(...)` THAY TOÀN BỘ fact của B6 (mọi fact của 3 intent phụ thuộc slot cuối: `rf`, path, tên, máy,
   `account_type`) → slot suy ra BỎ → `build_action` → căn cứ quy trình như dưới.
   **Căn cứ quy trình (Phase 4 S0-P10, Q-4-U A+, D-34):** sau `build_action`, TRƯỚC `goto(S_ASSESSING)`: tài liệu
   `ActionMeta.procedure_doc` của `action_type` phải có trong KB HIỆN HÀNH (alias đọc lúc này — chốt S0-A3, không dùng
   `kb_version` ghim ở B8), enabled, người gửi được xem (`RagPort.procedure_available`, `base_filter`). Không → E3
   `no_procedure` (kèm `intended_action` để L2 thấy hành động dự kiến); `RetrievalSystemError` → E2 `rag_system_error`.
   Có → `S_ASSESSING`; audit `procedure_doc` + `procedure_kb_version`.
3. Đã hỏi đủ `MAX_CLARIFICATION_TURNS` lượt mà vẫn thiếu → E4 `clarification_exhausted`.
4. Hỏi ≤ 2 slot: LLM fast `b11_clarify_question` v4 (Q3 M2: + `missing_desc` = `slot_text.describe_missing` — nhãn + giải thích + ví
   dụ từng slot, slot `action` kèm nhãn các việc của intent; `action_label` = nhãn `slots.action` hoặc "chưa rõ" — chỉ HẰNG, không chữ
   người dùng; `diagnostics_summary` = `facts` + `device_id` các máy CỦA người gửi — f4;
   `previous_reply` ∈ none/usable/unusable — ĐP 08/11 P6: chỉ chào lượt đầu, trả lời trước không dùng được thì "Mình chưa rõ ý
   bạn,", tối đa 2 câu. **Q11 (ĐP 09/11):** + `user_request` = `state["redacted_request"]` — bản ĐÃ che, cùng bản B3 đọc, KHÔNG có câu gốc
   trong state; ticket con: `redacted_request` của con = span của con (B3 `_seed`); context builder cắt đuôi theo `budget_in` vai fast
   (`trim_vars`) — và `last_question` = `domain.messages.last_question(state)` (tin `question` cuối, đã qua scrub + output guard) hoặc
   "(chưa có)" ở lượt đầu) → output guard (P4) → vi phạm: E3 `output_guard_block`, 0 tin. `notify_user` (needs=answer) + hạn `clarify` 24 h qua
   `effects.once`, khoá RIÊNG từng lượt hỏi (`sub=f"q{n}"`, P5) → `S_CLARIFYING`.
5. be-target-guard (L-03): intent ∈ {account, access}, `ctx_flags.target_is_other` bật mà CHƯA có `target_user` → `missing =
   ["target_user", *missing]` (`target_required`). Câu hỏi CỐ ĐỊNH `domain/target.TARGET_QUESTION` — KHÔNG gọi LLM (`prompt` None),
   vẫn qua output guard, `notify_user`, hạn như bước 4; hết lượt → E4 `clarification_exhausted` như bước 3. Không dựng `Action` trên
   người gửi khi người dùng chưa nêu đích. Cờ KHÔNG hạ dù người dùng trả lời mã của chính mình (→ HITL/chốt B15).

7. Q2 M4 (ĐP 09/11) — TRƯỚC KHI HỎI, intent `vpn`, có slot `device_id` mà B6 đã tra ĐÚNG máy đó (`device_lookup`: fact
   `device_registered` có mặt; danh sách `diagnostics.check_device_registered` — tra theo mã trả máy bất kể chủ, 404 → None):
   - máy có trong danh sách và `device_owner_is_requester is False` → KHÔNG hỏi hành động: E5 `approval_target_unverified`
     ngay (step B11, audit `owner_mismatch_early=true`) — trước kiểm hết lượt hỏi;
   - máy không có (404) → bỏ slot `device_id` + fact máy (`vpn.DEVICE_FACTS`), hỏi câu CỐ ĐỊNH `messages.device_not_found_question`
     (không LLM, `prompt` None; output guard, notify, hạn, hết lượt như bước 5; audit `device_not_found=true`). Máy người dùng gửi
     lại KHÔNG do B6 tra → lần sau đi luồng cũ (không hỏi câu này lần 2, không tự suy máy khác).
   B6 tra theo người (có `device_count`) mà máy không có trong danh sách → không kết luận (luồng cũ).
   ĐP 09/11 điểm 1: máy 404 ĐỦ slot (B3 đã gợi ý hành động — bằng chứng (d)) cũng hỏi lại mã như trên, giữ slot `action`, KHÔNG dựng
   Action, không gọi tool. Máy của người khác ở đường đủ slot giữ luồng cũ (`_build` → B12 → chốt P6 ở B15).
   D-85 (12/11): software cũng hỏi lại mã máy 404 như trên (chỉ nhánh "not_found"; máy của người khác giữ luồng cũ).

8. D-81 (chấm thử 11/11, T4) — trong `_build`, SAU khi tra lại fact theo slot cuối: `unlock_account` cho tài khoản CỦA CHÍNH người gửi
   mà `target_account_locked is False` → KHÔNG dựng Action (không B12/B14/phiếu duyệt): bỏ slot `action`, giữ fact mới, hỏi câu CỐ ĐỊNH
   `messages.not_locked_question` (không LLM; guard, notify, hạn, hết lượt như bước 5; audit `unlock_not_locked=true`). Người dùng trả
   lời "đặt lại mật khẩu" → `reset_password` đi luồng thường; vẫn đòi mở khoá → hỏi lại tới hết lượt → E4. Tài khoản người khác: không
   đổi (luồng cũ — người duyệt/kỹ thuật viên).

9. D-102 (kiểm thử 17/11) — ĐẦU nút, CHỈ lượt đầu (`clarification_turns == 0`): câu nêu ≥ 2 đối tượng khác nhau cùng loại nối liền
   ("nv005 và nv007", "Zoom và 7-Zip", "LAP-0342 và PC-0977", hai thư mục — `domain/multi_object`) → bỏ slot đó, hỏi câu CỐ ĐỊNH
   `multi_object_question` "mỗi yêu cầu một …, làm cái nào trước, cái còn lại gửi riêng" (không LLM; guard, notify, hạn, đếm lượt như
   bước 5; audit `multi_object` = loại). Lượt sau không xét lại (không lặp). Trước đây làm một, bỏ một không báo.

Lỗi LLM → E2 `llm_schema_error`/`llm_unavailable`; hết hạn cả lượt (LLM hoặc tool) → E2 `turn_budget_exceeded`, bắt tường
minh (`step="B11"`). Không `except Exception`. Chẩn đoán lại D-20: không có ở 3g (Q-3g-7 — cờ bật thì không khởi động).
5b. Q3 M1 (ĐP 09/11): MỌI slot đang thiếu thuộc `FIXED_QUESTION_SLOTS` (account_type, action, permission_level) → câu CỐ ĐỊNH của intent
   (`IntentSlots.fixed_question` — `config/slots.yaml` `fixed_questions`, ghép ≤ 2 câu theo thứ tự thiếu), KHÔNG gọi LLM (`prompt` None) —
   như bước 5: output guard, `notify_user`, hạn, khoá theo lượt. Còn slot tự do → bước 4 (LLM).
6. be-b11-khoa-slot: câu LLM viết (chỉ nhánh LLM) qua `domain/slot_text.scrub_slot_keys` TRƯỚC output guard / notify / conversation — bỏ
   "(device_id)"… và thay khoá trơn bằng nhãn tiếng Việt, với MỌI khoá slot của `config/slots.yaml`; rỗng sau khi dọn, hoặc LLM trả câu
   chỉ có khoảng trắng / dấu câu (26/12) → câu cố định.
Audit `detail`: tên slot thiếu, lượt hỏi, tool đã gọi, `facts` (enum/bool/int), `target_required`, `slot_keys_removed` (số đếm),
`owner_mismatch_early`, `device_not_found` (bool) — không câu người dùng, không chữ LLM (kể cả sau Q11: `user_request`/`last_question`
chỉ đi vào prompt, không vào audit).
"""

import asyncio
from datetime import timedelta
from typing import Any, Final, Literal

from app.core.turn_budget import TurnBudgetExceeded
from app.domain.action import TARGET_USER_INTENTS, build_action, requested_for_of
from app.domain.exit_codes import ExitCode
from app.domain.intents import ANSWER_ONLY_INTENTS
from app.domain.messages import (
    ACTION_LABELS,
    device_not_found_question,
    last_question,
    not_locked_question,
    question_msg,
    rejection_msg,
    result_msg,
)
from app.domain.multi_object import multi_object, multi_object_question
from app.domain.requester_choice import CONSENT_STOP_NOTE
from app.domain.slot_text import (
    UNKNOWN_ACTION,
    describe_missing,
    full_access_question,
    scrub_slot_keys,
)
from app.domain.states import (
    S_ASSESSING,
    S_CLARIFYING,
    S_CONFIRMING,
    S_ESCALATED,
    S_RETRIEVING,
)
from app.domain.strict_scope import (
    foreign_personal_account_read_blocked,
    potential_write,
    strict_enabled,
    strict_question,
    valid_action_mode,
)
from app.domain.target import TARGET_QUESTION, requester_id_of, sole_employee_code
from app.graph import effects
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.graph.goto import goto
from app.graph.ports import ToolResult
from app.graph.requester_consent import strict_access_record_matches
from app.graph.smart_scope import (
    named_renewal_limit_text,
    proposal_metadata,
    scope_option_state,
    smart_scope_hint,
)
from app.graph.strict_fact_read import resolve_fact_read
from app.graph.strict_fact_result import finish_fact_read
from app.graph.tracing import NodeFn
from app.llm import LLMBudgetExceeded, LLMSchemaError, LLMUnavailable
from app.llm.schemas import QuestionOut
from app.rag.models import RetrievalSystemError
from app.tools.diagnosis import DIAGNOSERS, vpn
from app.tools.retry import retries_of

NO_LAST_QUESTION: Final = "(chưa có)"  # biến `last_question` ở lượt hỏi đầu (Q11) — đúng chữ lời giao, prompt v4 giải thích nghĩa


def _info(missing: list[str], turns: int, target_required: bool) -> dict[str, Any]:
    return {"missing": missing, "turn": turns, "prompt": None, "llm_error": None, "guard": None, "tools_called": [],
            "tool_retry_count": 0, "facts": None, "procedure_doc": None, "procedure_kb_version": None,
            "rag_error": None, "target_required": target_required, "slot_keys_removed": 0,
            "owner_mismatch_early": False, "device_not_found": False, "unlock_not_locked": False,
            "multi_object": None}  # fmt: skip


def unlock_not_needed(state: Any, slots: dict[str, Any], facts: dict[str, Any]) -> bool:
    """D-81: mở khoá tài khoản CỦA CHÍNH người gửi (không `target_user` khác, cờ `target_is_other` tắt) mà fact MỚI tra theo slot cuối
    (`target_account_locked`, đầu ra `check_account_status`) là False → không có gì để mở khoá. Fact thiếu (tool 404) → False (luồng cũ)."""
    requester = state["requester_context"].user_id
    return (
        state["intent"] == "account"
        and slots.get("action") == "unlock_account"
        and requested_for_of("account", slots, requester) == requester
        and (state.get("ctx_flags") or {}).get("target_is_other", False) is False
        and facts.get("target_account_locked") is False
    )


def target_required(state: Any, slots: dict[str, Any]) -> bool:
    """L-03: account/access, cờ `target_is_other` bật, chưa có `target_user` → phải hỏi đích trước khi dựng `Action`."""
    flag = (state.get("ctx_flags") or {}).get("target_is_other", False) is not False
    return state["intent"] in TARGET_USER_INTENTS and flag and not slots.get("target_user")


def _error_kind(error: str) -> str:
    """"TimeoutException: …url…" → "TimeoutException" — không chép URL (có user_id/device_id) vào state/audit."""
    return error.split(":", 1)[0].strip()[:64]


def diagnostics_summary(state: Any, facts: dict[str, Any]) -> dict[str, Any]:
    """f4: chỉ enum/bool/số (`facts`) + `device_id` các máy CỦA người gửi (B6 tra theo `user_id`) — không chữ tự do.
    be-target-guard-2 (ĐP Q1 = a): cờ `target_is_other` bật → `devices = []` — câu hỏi không gợi ý máy của người gửi."""
    if (state.get("ctx_flags") or {}).get("target_is_other", False) is not False:
        return {"facts": dict(facts), "devices": []}
    requester = state["requester_context"].user_id
    devices = (state.get("diagnostics") or {}).get("check_device_registered") or []
    return {"facts": dict(facts), "devices": [d["device_id"] for d in devices if d.get("owner_id") == requester]}


# D-85 (kiểm thử 12/11: "Cài 7-Zip lên máy LAP-0717" — mã không có — ra E5 "cần kỹ thuật viên xem trực tiếp" thay vì hỏi lại mã như VPN):
# software dùng chung phần tra máy với VPN (`vpn.device_facts`, TQ-4) nên hỏi lại mã một lần như Q2 M4.
DEVICE_LOOKUP_INTENTS: Final = frozenset({"vpn", "software"})


def device_lookup(state: Any) -> Literal["mine", "other", "not_found"] | None:
    """Q2 M4: kết quả B6 cho ĐÚNG máy trong slot (vpn). None = không kết luận được (không phải vpn, chưa có máy, B6 không tra máy
    này, B6 tra theo người mà máy không trong danh sách). Chỉ đọc dữ liệu tool (`facts`, `diagnostics`) — không đọc câu người dùng."""
    device_id = (state.get("slots") or {}).get("device_id")
    facts = state.get("facts") or {}
    if state.get("intent") not in DEVICE_LOOKUP_INTENTS or not device_id or "device_registered" not in facts:
        return None
    listed = (state.get("diagnostics") or {}).get("check_device_registered") or []
    if not any(isinstance(d, dict) and d.get("device_id") == device_id for d in listed):
        return None if "device_count" in facts else "not_found"  # tra theo người: danh sách chỉ có máy của họ
    if state.get("intent") != "vpn":  # D-85: software chỉ hỏi lại máy 404; máy của người khác giữ luồng cũ (B12/B15)
        return None
    return "other" if facts.get("device_owner_is_requester") is False else "mine"


def previous_reply(state: Any, turns: int) -> str:
    """Biến `previous_reply` của `b11_clarify_question` (từ v2) — enum do node tính, LLM không thấy câu người dùng:
    `none` = câu hỏi đầu tiên (chưa hỏi lượt nào); `unusable` = câu trả lời trước không cho slot sạch nào hoặc lạc đề
    (`off_topic_streak` ≥ 1, đặt ở `clarify_wait`); còn lại `usable`."""
    if turns <= 0:
        return "none"
    return "unusable" if int(state.get("off_topic_streak") or 0) >= 1 else "usable"


def action_label(state: Any) -> str:
    """Q3 M2: biến `action_label` (v3) — nhãn tiếng Việt của `slots.action` (`ACTION_LABELS`), chưa có/không nhãn → "chưa rõ"."""
    action = (state.get("slots") or {}).get("action")
    return ACTION_LABELS.get(action, UNKNOWN_ACTION) if isinstance(action, str) else UNKNOWN_ACTION


def action_choices(deps: NodeDeps, intent: str) -> list[str]:
    """Q3 M2: nhãn các việc của intent (theo thứ tự `action_types`) cho dòng mô tả slot `action`."""
    return [ACTION_LABELS[a] for a in deps.slots.intents[intent].action_types if a in ACTION_LABELS]


def make(deps: NodeDeps) -> NodeFn:
    async def b11_slots(state: Any) -> dict[str, Any]:
        if state["intent"] in ANSWER_ONLY_INTENTS:  # D-76: chỉ-trả-lời không có slot/hành động — tới đây là bug → E9 (fail-closed)
            raise ValueError(f"b11_slots nhận intent chỉ-trả-lời {state['intent']!r} — không bao giờ dựng hành động")
        spec = deps.slots.intents[state["intent"]]
        slots = dict(state.get("slots") or {})
        strict = strict_enabled(state, deps.strict_requester_transactions)
        if strict and state.get("strict_fact_read_phase") == "pending" and state.get("status") == S_RETRIEVING:
            try:
                fact = await resolve_fact_read(state, deps)
            except TurnBudgetExceeded:
                return await goto(
                    state, S_ESCALATED, next_node="b20_audit", step="B11", event="turn_budget_exceeded",
                    exit_code=ExitCode.E2.value, escalation_reason_detail="turn_budget_exceeded",
                    strict_fact_read_phase=None,
                )
            if fact is not None and fact.kind == "answer":
                return await finish_fact_read(state, deps, fact)
            # No verified no-op: return to the existing B10 mode gate, once.
            # Neither a failed read nor this marker authorizes an action.
            return await goto(
                state, S_RETRIEVING, next_node="b10_route", step="B11", event="strict_fact_read_deferred",
                strict_fact_read_phase="checked", audit_detail={"mode": "read_only_verification"},
            )
        if strict and potential_write(state["intent"], slots) and not valid_action_mode(state, current_run().clock.now()):
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="strict_mode_required",
                exit_code=ExitCode.E4.value, escalation_reason_detail="scope_revision_ambiguous",
                audit_detail={"mode": "strict", "outcome": "mode_missing_or_expired"},
                intended_action=None, action_plan_hash=None, strict_transaction_required=True,
                strict_mode_selected=None, strict_mode_receipt=None,
            )  # fmt: skip
        turns = int(state.get("clarification_turns") or 0)
        found = None
        if turns == 0:  # D-102: chỉ lượt đầu — câu trả lời điền slot rồi đi tiếp, không xét lại (không lặp)
            text = str(state.get("redacted_request") or "")
            found = multi_object(state["intent"], text, slots, device_prefixes=deps.slots.device_prefixes)
        if found is not None and strict:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="strict_multi_single_required",
                exit_code=ExitCode.E4.value, escalation_reason_detail="scope_revision_ambiguous",
                audit_detail={"mode": "strict_multi_single_required"}, strict_transaction_required=True,
                strict_mode_selected=None, strict_mode_receipt=None,
            )  # fmt: skip
        if found is not None:  # D-102: hai đối tượng cùng loại nối liền — hỏi câu CỐ ĐỊNH làm cái nào trước, không làm một bỏ một
            slots = {k: v for k, v in slots.items() if k != found.kind}
            asked = [found.kind, *(m for m in spec.missing(slots) if m != found.kind)]
            info = _info(asked, turns, False) | {"multi_object": found.kind}
            facts = dict(state.get("facts") or {})
            if found.kind == "device_id":
                facts = {k: v for k, v in facts.items() if k not in vpn.DEVICE_FACTS}
            return await _ask(state, asked, info, fixed_text=multi_object_question(found),
                              dropped={"slots": slots, "facts": facts})  # fmt: skip
        missing = spec.missing(slots)  # T20a P4
        need_target = target_required(state, slots)
        from_text = None
        if need_target and (from_text := sole_employee_code(str(state.get("redacted_request") or ""), requester_id_of(state))):
            slots["target_user"], need_target = from_text, False  # kiểm thử 17/11: mã nhân viên đã ghi trong câu — không hỏi lại
            missing = spec.missing(slots)
        if need_target:  # L-03: hỏi đích TRƯỚC
            missing = ["target_user", *missing]
        info = _info(missing, turns, need_target)
        info["target_from_text"] = from_text is not None
        try:
            if missing or device_lookup(state) == "not_found":  # ĐP 09/11 điểm 1: máy 404 hỏi lại mã cả khi đủ slot
                return await _ask(state, missing, info)
            return await _build(state, slots, info)
        except TurnBudgetExceeded:  # 9.0: ở LLM hoặc tool — không cho qua, không E9
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="turn_budget_exceeded", audit_detail=info,
                exit_code=ExitCode.E2.value, missing_slots=missing, escalation_reason_detail="turn_budget_exceeded",
            )  # fmt: skip

    async def _build(state: Any, slots: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
        requester = state["requester_context"].user_id
        if strict_enabled(state, deps.strict_requester_transactions) and foreign_personal_account_read_blocked(state, slots):
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="foreign_account_read_blocked",
                exit_code=ExitCode.E5.value, escalation_reason_detail="foreign_account_privacy",
                audit_detail={**info, "private_reads": 0, "write_calls": 0},
                intended_action=None, action_plan_hash=None, strict_transaction_required=True,
            )  # fmt: skip
        intent = state["intent"]
        module = DIAGNOSERS.get(intent)
        if intent != "vpn" and module is None:  # B3 chỉ cho qua intent đã bật — không có bộ chẩn đoán là bug → E9
            raise ValueError(f"b11_slots không có bộ chẩn đoán cho intent {intent!r}")
        if module is None:
            calls = vpn.target_calls(requester, slots["device_id"])
        else:
            calls = module.target_calls(requester, slots)
        info["tools_called"] = [t for t, _ in calls]
        results = await _gather(calls)
        retries = sum(retries_of(r.attempts, failed=r.error is not None) for r in results)
        info["tool_retry_count"] = retries
        if errors := [f"{r.tool}: {_error_kind(r.error)}" for r in results if r.error is not None]:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="target_check_error",
                audit_detail={**info, "tool_errors": errors}, exit_code=ExitCode.E2.value, tool_errors=errors,
                tool_retry_count=retries, escalation_reason_detail="target_check_error",
            )  # fmt: skip
        if module is None:  # VPN (3g P6 (a)) — không đổi
            diag = {t: None for t in vpn.TOOLS} | {r.tool: (None if r.empty else r.data) for r in results}
            _, fresh = vpn.infer_vpn(diag, requester_id=requester, device_id=slots["device_id"])  # slots trả về: BỎ (P6)
            kept = {k: v for k, v in (state.get("facts") or {}).items() if k not in vpn.DEVICE_FACTS}
            facts = kept | {k: v for k, v in fresh.items() if k in vpn.DEVICE_FACTS}
        else:  # T20a: thay TOÀN BỘ fact của B6 theo slot cuối; slot suy ra BỎ (như VPN P6 (a))
            diag = {t: None for t in module.TOOLS} | {r.tool: r.data for r in results}
            _, facts = module.infer(diag, requester_id=requester, slots=slots)
        info["facts"] = facts
        if module is not None and unlock_not_needed(state, slots, facts):  # D-81: không dựng Action, hỏi câu cố định
            if strict_enabled(state, deps.strict_requester_transactions):
                # Verified own exact account is not locked. Do not turn a needless unlock into a reset.
                account_type = slots.get("account_type")
                label = {"ad": "AD", "email": "email", "erp": "ERP"}.get(account_type, "đã chọn") if isinstance(account_type, str) else "đã chọn"
                text = f"Mình đã kiểm tra: tài khoản {label} của bạn hiện không bị khóa, nên không cần mở khóa. Chưa thực hiện thao tác nào. Nếu muốn đặt lại mật khẩu, hãy tạo yêu cầu mới."
                if deps.output_guard.violation(text) is None and not state.get("action_consent"):
                    run = current_run()
                    ref = await effects.once(state, "notify_user", deps.notifier.notify_user, state["ticket_id"], text, "confirm", step="B11", sub="unlock_not_needed")
                    deadline = run.clock.now() + timedelta(hours=deps.constants.CONFIRM_TIMEOUT_HOURS)
                    await effects.once(state, "deadline_set", deps.deadlines.set, state["ticket_id"], "confirm", deadline, run.turn_id, step="B11", sub="unlock_not_needed")
                    return await goto(
                        state, S_CONFIRMING, next_node="confirm_wait", step="B11", event="strict_unlock_not_needed",
                        audit_detail={**info, "unlock_not_locked": True, "write_calls": 0}, facts=facts, missing_slots=[],
                        intended_action=None, action_plan_hash=None, need_type="info", action_consent=None,
                        strict_transaction_required=True, strict_mode_selected=None, strict_mode_receipt=None,
                        smart_scope_options=None, smart_scope_selected=None,
                        conversation=[{**result_msg(text, ref), "origin": "strict_unlock_not_needed"}],
                    )  # fmt: skip
            info["unlock_not_locked"], info["missing"] = True, ["action"]
            kept = {k: v for k, v in slots.items() if k != "action"}
            return await _ask(state, ["action"], info, fixed_text=not_locked_question(slots.get("account_type")),
                              dropped={"slots": kept, "facts": facts})  # fmt: skip
        metadata = deps.action_metadata[intent]
        action = build_action(intent, slots, facts, state["requester_context"], metadata)
        strict = strict_enabled(state, deps.strict_requester_transactions)
        explicit_level = slots.get("permission_level")
        selected = state.get("smart_scope_selected") or {}
        wrong_level = (action.type == "extend_permission" and explicit_level is not None
                       and facts.get("existing_permission_level") != explicit_level)
        record_ok = strict_access_record_matches(action, results, selected=selected, now=current_run().clock.now()) if strict else True
        if strict and wrong_level:
            names = {"read": "chỉ đọc (read)", "write": "chỉnh sửa (write)", "full": "toàn quyền (full)"}
            existing_level = facts.get("existing_permission_level")
            requested = names.get(explicit_level) if isinstance(explicit_level, str) else None
            observed = names.get(existing_level) if isinstance(existing_level, str) else None
            msg = (f"Bạn yêu cầu quyền {requested}; quyền hiện có là {observed}. Mình chưa gia hạn và không tự đổi mức quyền. "
                   "Hãy tạo yêu cầu mới nếu cần mức quyền khác.") if requested and observed else ""
            private = [{**rejection_msg(msg, None), "origin": "access_level_mismatch"}] if msg and deps.output_guard.violation(msg) is None else []
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="access_level_mismatch",
                exit_code=ExitCode.E5.value, escalation_reason_detail="access_level_mismatch",
                audit_detail={**info, "recheck": "requested_level_mismatch", "write_calls": 0},
                intended_action=None, action_plan_hash=None, conversation=private,
            )  # fmt: skip
        if strict and selected.get("device_id") and facts.get("device_owner_is_requester") is not True:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="target_check_error",
                exit_code=ExitCode.E5.value, escalation_reason_detail="device_scope_changed",
                audit_detail={**info, "recheck": "device_owner_changed", "write_calls": 0},
                intended_action=None, action_plan_hash=None,
            )  # fmt: skip
        if strict and not record_ok:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="target_check_error",
                exit_code=ExitCode.E5.value, escalation_reason_detail="smart_scope_stale",
                audit_detail={**info, "recheck": "ambiguous_or_changed_permission_record", "write_calls": 0},
                intended_action=None, action_plan_hash=None,
            )  # fmt: skip
        if strict and (limit_text := named_renewal_limit_text(state, action, deps)) and deps.output_guard.violation(limit_text) is None:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="access_limit_verified",
                exit_code=ExitCode.E5.value, escalation_reason_detail="access_limit_verified",
                audit_detail={**info, "write_calls": 0}, intended_action=None, action_plan_hash=None,
                conversation=[{**rejection_msg(limit_text, None), "origin": "access_limit_verified"}],
                strict_transaction_required=True, strict_mode_selected=None, strict_mode_receipt=None,
            )  # fmt: skip
        info["procedure_doc"] = doc = metadata[action.type].procedure_doc
        try:  # S0-P10: căn cứ của hành động = quy trình khai báo có mặt trong KB hiện hành (kiểm tất định, không độ giống)
            check = await deps.rag.procedure_available(doc, state["requester_context"])
        except RetrievalSystemError as exc:
            info["rag_error"] = exc.stage
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="rag_system_error", audit_detail=info,
                exit_code=ExitCode.E2.value, retrieval_error=exc.stage, tool_retry_count=retries,
                escalation_reason_detail="rag_system_error",
            )  # fmt: skip
        info["procedure_kb_version"] = check.kb_version
        if not check.available:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="no_procedure", audit_detail=info,
                exit_code=ExitCode.E3.value, intended_action=action, facts=facts, missing_slots=[],
                tool_retry_count=retries, escalation_reason_detail="no_procedure",
            )  # fmt: skip
        return await goto(
            state, S_ASSESSING, next_node="b12_assess", step="B11", event="action_built", audit_detail=info,
            intended_action=action, facts=facts, missing_slots=[], tool_retry_count=retries,
        )  # fmt: skip

    async def _ask(
        state: Any, missing: list[str], info: dict[str, Any], *, fixed_text: str | None = None,
        dropped: dict[str, Any] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        if state.get("action_consent") is not None:
            # The confirmed action can no longer be built (slot missing, device gone, unlock not needed): never ask again on that receipt.
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="requester_confirmation_stale",
                exit_code=ExitCode.E5.value, escalation_reason_detail="recheck_failed", missing_slots=missing,
                escalation_note=CONSENT_STOP_NOTE, risk=None, consent_stop="invalid",
                audit_detail={**info, "consent": "slots_changed", "write_calls": 0},
            )  # fmt: skip
        turns = info["turn"]
        seen = None if fixed_text is not None else device_lookup(state)
        if seen == "other":  # Q2 M4: máy của người khác — không hỏi hành động, chuyển L2 ngay (như chốt P6 ở B15)
            info["owner_mismatch_early"] = True
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="approval_target_unverified",
                audit_detail=info, exit_code=ExitCode.E5.value, missing_slots=missing,
                escalation_reason_detail="approval_target_unverified",
            )  # fmt: skip
        dropped = dict(dropped or {})
        if seen == "not_found":  # Q2 M4: mã máy không có — bỏ slot + fact máy cũ (kể cả khi đã đủ slot — ĐP 09/11 điểm 1)
            slots = {k: v for k, v in state["slots"].items() if k != "device_id"}
            facts = {k: v for k, v in (state.get("facts") or {}).items() if k not in vpn.DEVICE_FACTS}
            missing = deps.slots.intents[state["intent"]].missing(slots)
            info["missing"], info["device_not_found"] = missing, True
            dropped = {"slots": slots, "facts": facts}
        if turns >= deps.constants.MAX_CLARIFICATION_TURNS:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="clarification_exhausted",
                audit_detail=info, exit_code=ExitCode.E4.value, missing_slots=missing,
                escalation_reason_detail="clarification_exhausted",
            )  # fmt: skip
        fixed = deps.slots.intents[state["intent"]].fixed_question(missing)  # Q3 M1: mọi slot thiếu đều là slot enum
        strict = strict_enabled(state, deps.strict_requester_transactions)
        hint = None
        if strict:
            form = strict_question(deps.slots.intents[state["intent"]], missing)
            if form is None or len(form) > 300:
                return await goto(
                    state, S_ESCALATED, next_node="b20_audit", step="B11", event="scope_revision_ambiguous",
                    exit_code=ExitCode.E4.value, escalation_reason_detail="scope_revision_ambiguous",
                    audit_detail={**info, "mode": "strict", "outcome": "unsupported_missing_slot"},
                    strict_transaction_required=True, strict_mode_selected=None, strict_mode_receipt=None,
                )  # fmt: skip
            info["strict_slot_form"] = True
            q = QuestionOut(text=form)
            # Directory suggestions are private conversation data, never notification payloads.
            lookup_state = {**state, **dropped}
            hint = await smart_scope_hint(lookup_state, deps, missing)
            if hint is not None:
                info["smart_scope"] = hint.outcome
                if hint.limit_stop and deps.output_guard.violation(hint.text) is None:
                    fields: dict[str, Any] = {"conversation": [{**rejection_msg(hint.text, None), "origin": "access_limit_verified"}],
                              "missing_slots": [], "intended_action": None, "action_plan_hash": None, "smart_scope_options": None,
                              "strict_transaction_required": True, "strict_mode_selected": None, "strict_mode_receipt": None}
                    if hint.outcome == "over_limit_no_route":
                        return await goto(
                            state, S_ESCALATED, next_node="b20_audit", step="B11", event="access_limit_verified",
                            exit_code=ExitCode.E5.value, escalation_reason_detail="access_limit_verified",
                            audit_detail={**info, "write_calls": 0}, **fields,
                        )  # fmt: skip
                    return await goto(
                        state, S_ESCALATED, next_node="b20_audit", step="B11", event="access_limit_verified",
                        exit_code=ExitCode.E5.value, escalation_reason_detail="access_scope_verified",
                        audit_detail={**info, "write_calls": 0}, **fields,
                    )  # fmt: skip
                if (hint.propose_unique and len(hint.values) == 1 and not state.get("action_consent")
                        and not (lookup_state.get("slots") or {}).get(hint.field)):
                    # A verified singleton is a proposed scope, NOT requester selection/consent.
                    # Persist it, then re-enter B11 for fresh target/policy checks before exact preview.
                    values = {**(lookup_state.get("slots") or {}), hint.field: hint.values[0]}
                    return await goto(
                        state, S_CLARIFYING, next_node="b11_slots", step="B11", event="smart_scope_proposed",
                        audit_detail={**info, "scope_provenance": "authoritative_unique", "scope_field": hint.field, "write_calls": 0},
                        slots=values, smart_scope_options=None,
                        smart_scope_selected=proposal_metadata(hint.field, hint.values[0], hint.acl_snapshots, provenance="authoritative_unique"),
                        strict_transaction_required=True, missing_slots=[],
                    )  # fmt: skip
                if deps.output_guard.violation(hint.text) is not None:
                    hint = None
                elif hint.field == "device_id" and not hint.values:
                    q = QuestionOut(text="Nếu biết chính xác mã máy thuộc tài khoản của bạn, hãy nhập mã thực. Nếu không, IT cần kiểm tra hoặc đăng ký máy trước; không cần đoán mã.")
        elif fixed_text is not None:  # D-81: câu CỐ ĐỊNH do `_build` dựng từ fact (không LLM)
            q = QuestionOut(text=fixed_text)
        elif seen == "not_found":  # hỏi lại mã bằng câu CỐ ĐỊNH (không LLM)
            q = QuestionOut(text=device_not_found_question(str(state["slots"]["device_id"])))
        elif info["target_required"]:  # L-03: câu CỐ ĐỊNH, không gọi LLM (`prompt` None) — vẫn qua guard/notify/hạn dưới
            q = QuestionOut(text=TARGET_QUESTION)
        elif (question := full_access_question(state["intent"], state["slots"], missing)) is not None:
            # Chỉ giải thích trước, không tạo phiếu hay quyết tuyến thay B12/B15.
            q = QuestionOut(text=question)
        elif fixed is not None:  # Q3 M1: câu cố định từ `config/slots.yaml` — không LLM, vẫn qua guard/notify/hạn như trên
            q = QuestionOut(text=fixed)
        else:
            summary = diagnostics_summary(state, dict(state.get("facts") or {}))
            asked = missing[:2]
            try:
                q, meta = await deps.llm.complete(
                    "fast", "b11_clarify_question",
                    {"missing": asked, "intent": state["intent"], "diagnostics_summary": summary,
                     "previous_reply": previous_reply(state, turns),
                     "missing_desc": describe_missing(asked, action_choices=action_choices(deps, state["intent"])),
                     "action_label": action_label(state), "user_request": str(state["redacted_request"]),
                     # Q1: lượt B11 đầu không đọc `conversation` — tin `question` có thể là câu hỏi phân loại của B3, không phải "câu B11 vừa hỏi"
                     "last_question": (last_question(state) if turns > 0 else "") or NO_LAST_QUESTION}, QuestionOut,
                )  # fmt: skip
            except LLMSchemaError as exc:
                info["llm_error"] = type(exc).__name__
                return await goto(
                    state, S_ESCALATED, next_node="b20_audit", step="B11", event="llm_schema_error", audit_detail=info,
                    exit_code=ExitCode.E2.value, missing_slots=missing, escalation_reason_detail="llm_schema_error",
                )  # fmt: skip
            except (LLMUnavailable, LLMBudgetExceeded) as exc:
                info["llm_error"] = type(exc).__name__
                return await goto(
                    state, S_ESCALATED, next_node="b20_audit", step="B11", event="llm_unavailable", audit_detail=info,
                    exit_code=ExitCode.E2.value, missing_slots=missing, escalation_reason_detail="llm_unavailable",
                )  # fmt: skip
            info["prompt"] = f"{meta.prompt_id}@{meta.prompt_version}"
            all_keys = {k for spec in deps.slots.intents.values() for k in spec.keys}
            text, removed = scrub_slot_keys(q.text, all_keys, missing[0] if missing else None)
            if text != q.text:  # đã bỏ khoá, hoặc câu LLM không có chữ/số nào → câu dự phòng (`removed` = 0)
                q = QuestionOut(text=text)
            info["slot_keys_removed"] = removed
        info["guard"] = deps.output_guard.violation(q.text)
        if info["guard"] is not None:  # P4: câu hỏi do LLM viết cũng là chữ sắp gửi người dùng
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B11", event="output_guard_block", audit_detail=info,
                exit_code=ExitCode.E3.value, missing_slots=missing, escalation_reason_detail="output_guard_block",
            )  # fmt: skip
        n = turns + 1
        run = current_run()
        ref = await effects.once(
            state, "notify_user", deps.notifier.notify_user, state["ticket_id"], q.text, "answer", step="B11",
            sub=f"q{n}",
        )  # fmt: skip
        deadline = run.clock.now() + timedelta(hours=deps.constants.CLARIFY_TIMEOUT_HOURS)
        await effects.once(
            state, "deadline_set", deps.deadlines.set, state["ticket_id"], "clarify", deadline, run.turn_id, step="B11",
            sub=f"q{n}",
        )  # fmt: skip
        visible = q.text
        if hint is not None:
            visible = hint.text + ("\nTrả lời bằng số hoặc nhập giá trị chính xác theo mẫu bên dưới.\n" if hint.values else "\n") + q.text
        if hint is not None and deps.output_guard.violation(visible) is not None:
            visible, hint = q.text, None
        msg = question_msg(visible, ref)
        if strict:
            dropped["smart_scope_options"] = scope_option_state({**state, **dropped}, hint, deadline) if hint is not None else None
            if hint is not None and hint.values:
                msg["origin"] = "smart_scope_hint"
        if (state["intent"] == "access" and (state.get("slots") or {}).get("action") == "extend_permission"
                and missing == ["resource_path"]):
            msg["clarify_until"] = deadline.isoformat()  # evidence for recovery after a stale worker marks the deadline fired
        if strict:
            dropped["strict_transaction_required"] = True
        return await goto(
            state, S_CLARIFYING, next_node="clarify_wait", step="B11", event="asked", audit_detail=info,
            clarification_turns=n, missing_slots=missing, conversation=[msg], **dropped,
        )  # fmt: skip

    async def _gather(calls: list[tuple[str, dict[str, str]]]) -> list[ToolResult]:
        """Như B6: song song, mọi lời gọi tự cắt theo hạn lượt ở registry; lỗi hợp đồng ưu tiên ném (E9), sau đó hết hạn."""
        outs = await asyncio.gather(
            *[deps.directory.call(t, a, caller_step="B11") for t, a in calls], return_exceptions=True
        )
        excs = [o for o in outs if isinstance(o, BaseException)]
        if bug := next((e for e in excs if not isinstance(e, TurnBudgetExceeded)), None):
            raise bug
        if excs:
            raise excs[0]
        return [o for o in outs if not isinstance(o, BaseException)]

    return b11_slots
