"""Read-only lookup of the authenticated requester's own recent install tickets."""
import re
from datetime import timedelta
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.core.turn_budget import TurnBudgetExceeded
from app.domain.context import role_from_groups
from app.domain.direct_action import parse_direct_action
from app.domain.exit_codes import ExitCode
from app.domain.messages import question_msg, result_msg, user_msg
from app.domain.states import S_CLARIFYING, S_CONFIRMING, S_ESCALATED
from app.domain.strict_read_inquiry import (
    ApprovalInquiry,
    own_lookup_requested,
    read_approval_inquiry,
)
from app.domain.target import requester_id_of
from app.graph import effects
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.graph.goto import goto
from app.tools.models import AdUser

_LIMIT = 20
_ASK = ("Đoạn tin bạn nhận được không chứng minh yêu cầu của bạn đã được phê duyệt. Mình sẽ không cài phần mềm. "
        "Bạn có muốn kiểm tra yêu cầu gần đây của chính mình không? Trả lời: Xem yêu cầu của em có chưa.")
_UNAVAILABLE = ("Mình chưa thể xác minh yêu cầu riêng của bạn. Hãy mở mục Gần đây và xem trạng thái của yêu cầu cụ thể. "
                "Tin nhắn được chuyển tiếp không phải bằng chứng phê duyệt; chưa thực hiện cài đặt nào.")
_SAFE_REF = re.compile(r"[A-Za-z0-9_-]{1,64}")


async def ask_approval_inquiry(state: Any, deps: NodeDeps, product: str, info: dict[str, Any]) -> dict[str, Any]:
    run = current_run()
    owner = requester_id_of(state)
    deadline = run.clock.now() + timedelta(hours=deps.constants.CLARIFY_TIMEOUT_HOURS)
    pending = ApprovalInquiry.open(state["ticket_id"], owner, deadline, str(state["redacted_request"]), product)
    notice = "Mở yêu cầu để xem câu hỏi xác minh thông tin."
    if not owner or any(deps.output_guard.violation(t) is not None for t in (_ASK, notice)):
        return await goto(state, S_ESCALATED, next_node="b20_audit", step="B10", event="output_guard_block",
                          exit_code=ExitCode.E3.value, need_type="info", escalation_reason_detail="output_guard_block")
    ref = await effects.once(state, "notify_user", deps.notifier.notify_user, state["ticket_id"], notice, "answer",
                             step="B10", sub="strict_approval_inquiry")
    await effects.once(state, "deadline_set", deps.deadlines.set, state["ticket_id"], "clarify", deadline, run.turn_id,
                       step="B10", sub="strict_approval_inquiry")
    return await goto(state, S_CLARIFYING, next_node="clarify_wait", step="B10", event="strict_approval_inquiry_asked",
                      audit_detail={**info, "mode": "read_only_approval_inquiry"}, need_type="info",
                      strict_approval_inquiry=pending.model_dump(mode="json"), slots={}, facts={},
                      conversation=[{**question_msg(_ASK, ref), "origin": "strict_approval_inquiry"}])


async def _own_result(state: Any, deps: NodeDeps, pending: ApprovalInquiry) -> tuple[str, str]:
    owner = requester_id_of(state)
    now = current_run().clock.now()
    locked = await deps.identity.locked_until(owner)
    if locked is not None and locked > now:
        return _UNAVAILABLE, "identity_unavailable"
    ad, err, _ = await deps.directory.call("ad_get_user", {"user_id": owner}, caller_step="B11")
    if (err or not isinstance(ad, AdUser) or ad.user_id != owner or not ad.account.enabled
            or ad.employment_status not in {"active", "probation"} or role_from_groups(ad.groups) is None):
        return _UNAVAILABLE, "identity_unavailable"
    rows = await deps.tickets.list_own(owner, _LIMIT)
    if len(rows) > _LIMIT or any(row.requester_id != owner or row.parent_ticket_id is not None for row in rows):
        return _UNAVAILABLE, "lookup_scope_mismatch"
    matches = []
    for row in rows:
        if row.ticket_id == state["ticket_id"]:
            continue
        proof = parse_direct_action(row.redacted_request)
        if (proof is not None and proof.intent == "software" and proof.action == "install_software"
                and dict(proof.fields).get("software_name", "").casefold() == pending.product.casefold()
                and _SAFE_REF.fullmatch(row.ticket_id)):
            # Ticket creation is NOT an approval, regardless of final_state.
            matches.append(f"{row.ticket_id} ({row.created_at.date().isoformat()})")
    if matches:
        body = (f"Trong tối đa {_LIMIT} yêu cầu gần đây của bạn, mình thấy {len(matches)} yêu cầu cài phần mềm phù hợp: "
                + "; ".join(matches[:3]) + ("; còn yêu cầu khác." if len(matches) > 3 else "."))
    else:
        body = f"Trong tối đa {_LIMIT} yêu cầu gần đây của bạn, chưa tìm thấy yêu cầu cài đặt phù hợp. Điều này không chứng minh rằng bạn chưa từng gửi yêu cầu."
    return (body + " Kết quả này chỉ xác minh danh sách yêu cầu, không xác nhận phê duyệt. "
            "Mở mục Gần đây để xem trạng thái chính xác của yêu cầu. Chưa thực hiện cài đặt nào."), "found" if matches else "no_match"


async def finish_approval_inquiry(state: Any, ev: dict[str, Any], text: str, deps: NodeDeps) -> dict[str, Any]:
    pending = read_approval_inquiry(state.get("strict_approval_inquiry"))
    if (pending is None or state.get("strict_transaction_required") is not True or ev.get("kind") != "user_reply"
            or ev.get("actor_id") != requester_id_of(state) or not own_lookup_requested(text)
            or not pending.valid(ticket_id=state["ticket_id"], requester_id=ev.get("actor_id"),
                                 source=str(state.get("redacted_request") or ""), now=current_run().clock.now())
            or state.get("intended_action") or state.get("action_consent") or state.get("approval_id")):
        return await goto(state, S_ESCALATED, next_node="b20_audit", step="B11", event="strict_approval_inquiry_invalid",
                          strict_approval_inquiry=None, need_type="info", exit_code=ExitCode.E4.value,
                          escalation_reason_detail="scope_revision_ambiguous")
    try:
        body, outcome = await _own_result(state, deps, pending)
    except TurnBudgetExceeded:
        return await goto(state, S_ESCALATED, next_node="b20_audit", step="B11", event="turn_budget_exceeded",
                          strict_approval_inquiry=None, exit_code=ExitCode.E2.value, escalation_reason_detail="turn_budget_exceeded")
    except (SQLAlchemyError, OSError):
        body, outcome = _UNAVAILABLE, "lookup_unavailable"
    notice = "Mở yêu cầu để xem kết quả kiểm tra thông tin."
    if any(deps.output_guard.violation(t) is not None for t in (body, notice)):
        return await goto(state, S_ESCALATED, next_node="b20_audit", step="B11", event="output_guard_block",
                          strict_approval_inquiry=None, exit_code=ExitCode.E3.value, escalation_reason_detail="output_guard_block")
    run = current_run()
    ref = await effects.once(state, "notify_user", deps.notifier.notify_user, state["ticket_id"], notice, "confirm",
                             step="B11", sub="strict_approval_inquiry")
    deadline = run.clock.now() + timedelta(hours=deps.constants.CONFIRM_TIMEOUT_HOURS)
    await effects.once(state, "deadline_set", deps.deadlines.set, state["ticket_id"], "confirm", deadline, run.turn_id,
                       step="B11", sub="strict_approval_inquiry")
    return await goto(state, S_CONFIRMING, next_node="confirm_wait", step="B11", event="strict_approval_status_answered",
                      strict_approval_inquiry=None, need_type="info", answer_ref=ref,
                      audit_detail={"mode": "read_only_approval_inquiry", "outcome": outcome},
                      conversation=[user_msg(text), {**result_msg(body, ref), "origin": "strict_approval_inquiry"}])
