"""Display a verified facts-only answer privately; never authorize a mutation."""

from datetime import timedelta
from typing import Any

from app.domain.exit_codes import ExitCode
from app.domain.messages import result_msg, user_msg
from app.domain.states import S_CONFIRMING, S_ESCALATED
from app.graph import effects
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.graph.goto import goto
from app.graph.strict_fact_read import FactRead


async def finish_fact_read(state: Any, deps: NodeDeps, fact: FactRead, *, reply: str | None = None) -> dict[str, Any]:
    step = "B11"
    # Keep the existing initial-answer delivery/idempotency key (including
    # optional generic email). It is a notification label, never a tool caller.
    notice_step = "B10" if reply is None else "B11"
    successful = fact.outcome in {
        "verified", "no_record", "already_sufficient", "stronger_existing",
        "already_installed", "not_installed",
    }
    event = "strict_fact_answer"
    if reply is None:
        event = "strict_fact_answer_verified" if successful else "strict_fact_answer_unavailable"
    body = fact.text
    notice = "Mở yêu cầu để xem kết quả kiểm tra thông tin."
    if fact.kind != "answer" or not body or any(deps.output_guard.violation(t) is not None for t in (body, notice)):
        return await goto(
            state, S_ESCALATED, next_node="b20_audit", step=step, event="output_guard_block",
            exit_code=ExitCode.E3.value, need_type="info", escalation_reason_detail="output_guard_block",
            intended_action=None, action_consent=None, strict_mode_receipt=None, strict_mode_selected=None,
            action_plan_hash=None, smart_scope_options=None, smart_scope_selected=None, strict_fact_read_phase=None,
        )
    run = current_run()
    ref = await effects.once(
        state, "notify_user", deps.notifier.notify_user, state["ticket_id"], notice, "confirm",
        step=notice_step, sub="strict_fact_read",
    )
    deadline = run.clock.now() + timedelta(hours=deps.constants.CONFIRM_TIMEOUT_HOURS)
    await effects.once(
        state, "deadline_set", deps.deadlines.set, state["ticket_id"], "confirm", deadline, run.turn_id,
        step=notice_step, sub="strict_fact_read",
    )
    messages = [user_msg(reply)] if reply is not None else []
    messages.append({**result_msg(body, ref), "origin": "strict_fact_read"})
    return await goto(
        state, S_CONFIRMING, next_node="confirm_wait", step=step,
        event=event,
        strict_transaction_required=True, need_type="info", slots={}, missing_slots=[], need_choice=None,
        strict_mode_receipt=None, strict_mode_selected=None, action_consent=None, intended_action=None,
        action_plan_hash=None, risk=None, smart_scope_options=None, smart_scope_selected=None,
        answer_ref=ref, conversation=messages, strict_fact_read_phase=None,
        audit_detail={"mode": "verified_fact_read", "fact_event": fact.event, "outcome": fact.outcome,
                      "rule_id": fact.rule_id, "tools_called": list(fact.tools)},
    )
