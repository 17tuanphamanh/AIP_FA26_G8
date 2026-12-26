"""B12–B14 — node GIẢ (Phase 2a) — chỉ gate2 dùng (`FAKE_SCENARIO`, 3-Q32 cách A). Bản thật (luật R16–R20, 3h):
`graph/nodes/b12_assess.py`."""

from typing import Any

from app.domain.action import Action
from app.domain.exit_codes import ExitCode
from app.domain.risk_review import NewReview, ReviewCase, ReviewItem
from app.domain.states import S_ASSESSING, S_ESCALATED, S_EXECUTING
from app.graph import effects
from app.graph.context import current_run
from app.graph.fakes import FAKE_ACTION, NodeDeps, fake_risk
from app.graph.goto import goto
from app.graph.tracing import NodeFn


def make(deps: NodeDeps) -> NodeFn:
    async def b12_assess(state: Any) -> dict[str, Any]:
        outcome = deps.scenario.pick(state, "b12_assess")
        if outcome == "auto":
            return await goto(
                state, S_EXECUTING, next_node="b17_execute", step="B13/B14", event="risk_decided",
                risk=fake_risk("AUTO"),
            )  # fmt: skip
        if outcome == "deny":  # hình dạng dòng E5 CŨ (trước D-104 R3A) — test đóng ca/B20 dùng; B12 thật nay kết thúc `S_REJECTED`
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B13/B14", event="risk_decided",
                risk=fake_risk("ESCALATE_L2"), exit_code=ExitCode.E5.value,
            )  # fmt: skip
        if outcome == "high_risk":  # E5 do LLM ước lượng rủi ro cao — KHÔNG có luật deny khớp
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B13/B14", event="risk_decided",
                risk=fake_risk("ESCALATE_L2").model_copy(
                    update={"decided_by": "llm", "policy_decision": None, "matched_rule_id": None,
                            "calibrated_prob": 0.9}),
                exit_code=ExitCode.E5.value,
            )  # fmt: skip
        if outcome == "review":  # D-104 R2: lối vào của node chờ L1 xác minh ở bản giả (bản thật: R4b)
            return await _open_review(state)
        return await goto(
            state, S_ASSESSING, next_node="b15_prepare_approval", step="B13/B14",
            event="risk_decided", risk=fake_risk("HITL"),
        )  # fmt: skip

    async def _open_review(state: Any) -> dict[str, Any]:
        if deps.risk_reviews is None:
            raise ValueError("b12 giả: kết quả `review` cần ENABLE_RISK_REVIEW")
        now = current_run().clock.now()
        raw = state.get("intended_action")
        action = FAKE_ACTION if raw is None else Action.model_validate(raw)
        new = NewReview(
            ticket_id=state["ticket_id"], requested_for=action.requested_for, reason="MISSING_CONTEXT",
            case=fake_review_case(action.target), deadline=now + deps.risk_review_window,
        )  # fmt: skip
        review_id = await effects.once(state, "risk_review_create", deps.risk_reviews.create, new, at=now, step="B14")
        await deps.scenario.hook(state, "after_risk_review_create")
        return await goto(
            state, S_ASSESSING, next_node="risk_review_wait", step="B13/B14", event="review_requested",
            risk_review_id=review_id, audit_detail={"review_id": review_id, "reason": new.reason},
        )  # fmt: skip

    return b12_assess


def fake_review_case(target: str) -> ReviewCase:
    """Hai mục dùng được, một mục nguồn không trả lời: L1 gắn hai mục đầu, mục thứ ba không gắn được."""
    return ReviewCase(
        targets=(target,),
        items=(
            ReviewItem(id="F1", kind="fact", source="backend", known=True),
            ReviewItem(id="N1", kind="note", source="l1", known=True),
            ReviewItem(id="F2", kind="fact", source="backend", known=False),
        ),
    )
