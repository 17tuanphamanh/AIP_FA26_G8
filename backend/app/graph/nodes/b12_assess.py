"""B12–B13 — node THẬT (Phase 3 chặng 3h; phase3 mục 11.3, B12-B14 §5; Phase 6 6C — phase6 mục 6). Gate2 (`FAKE_SCENARIO`)
dùng bản giả `graph/nodes/fake/b12_assess.py`.

Input DUY NHẤT của M5: `intended_action` + `build_ctx(state, now, business_hours)` — `build_ctx` chỉ đọc `intended_action`,
`requester_context`, `ctx_flags` (P2, h21); `now` = Clock của lượt. `evaluate(action, ctx)` giữ chữ ký (h22).

- Chiến lược (D-67) = giá trị CHỤP trên ticket lúc tạo (`deps.tickets.strategy_of`; ticket con kế thừa từ cha; NULL → `hybrid`;
  giá trị ngoài tập cho phép của chế độ — vận hành: `RUNTIME_SELECTABLE`, EVAL_MODE: `STRATEGIES` — → `hybrid` + log cảnh báo, KHÔNG
  chạy chiến lược lạ): `needs_rules` → `evaluate`; `needs_llm` → B14. Quyết định CHỈ qua `risk.strategy.decide_runtime` (D-104 R3A) ở MỌI
  chế độ, kể cả EVAL_MODE; bảng cũ `decide` (còn đường LLM → AUTO) không được gọi ở đây.
- Luật khớp (hybrid) → không gọi estimator/LLM (h18), ưu tiên `deny > approval_required > technical_l2 > allow` (D-104 D01):
  `allow` → `S_EXECUTING`/B17; `approval_required` → B15; `technical_l2` → E5 `technical_l2`/B20 (L2 điều tra, đóng `completed` được);
  `deny` → kết thúc `S_REJECTED`, `close_reason=rejected_by_policy`, một tin theo mẫu, B20 chỉ ghi kết quả — KHÔNG mã thoát, KHÔNG
  escalation, KHÔNG phiếu duyệt (D-104 D04; dòng E5 `policy_deny` cũ giữ nguyên).
- Không luật nào khớp, LÚC VẬN HÀNH, `ENABLE_RISK_REVIEW` tắt (R3B; `rule_only` lẫn `hybrid`) → DỪNG: `S_ESCALATED`, E5 `llm_layer_disabled`
  (lối có sẵn, không thực thi, L2 không đóng `completed` được). KHÔNG gọi estimator, KHÔNG phiếu duyệt, KHÔNG B17: model cũ (một p, ngưỡng
  cao/thấp) không còn quyền chọn tuyến ở vận hành. Điểm 4 ghi `runtime_gate=no_rule_fail_closed`, `decided_by=rule`, `policy_decision` null.
- Như trên nhưng cờ BẬT (R4b, `graph/review_source.py`) → hồ sơ cho L1 xác minh dữ kiện, ticket ở nguyên `S_ASSESSING`, node `risk_review_wait`.
  5 mẫu B14 chỉ chạy khi `hybrid` VÀ cổng R1 mở; còn lại 0 lần gọi. Số phiếu và gợi ý chỉ lưu vào hồ sơ: không mở B15, B17 hay L2.
  L1 xác minh xong thì node này chạy lại từ đầu: luật xét trước, khớp thì đi đường của luật. Vẫn không khớp → đọc hồ sơ từ BẢNG (không tin sự
  kiện resume): còn đúng phiên bản nhưng chưa có luật → chờ rà soát thủ công, KHÔNG gọi model lần nữa; đã cũ → mở lại tối đa một lần (`MAX_DOSSIERS`), 0 lần gọi.
- Không luật nào khớp, EVAL_MODE (lượt đo, đích giả lập) → B14 `deps.estimator` bản cũ — trích đoạn KB CHỈ qua `evidence_for_estimator` (Phase 4
  S0-P9). Lỗi estimator (`LLMUnavailable`, `LLMSchemaError`, `LLMBudgetExceeded`) → B15 (event `llm_layer_disabled`, route HITL).
  Có ước lượng → `kb_gap` trên phần bằng chứng THỰC gửi (Q-6C-4: ≤ `MAX_EVIDENCE` khối, trừ khối gateway cắt) → `decide_runtime`:
  LLM KHÔNG BAO GIỜ ra AUTO (D-104 D05, thay D-42) — p thấp → HITL → B15; chuyển L2 → E5 `llm_high_risk`. `hybrid_guarded` (chỉ EVAL_MODE)
  + luật `allow` + p thấp → quyết định của LUẬT (`decided_by=rule`), điểm 4 ghi `guard_raw_prob`.
- `full_auto` (Q-6-8 = C, chỉ EVAL_MODE — `check_strategy` lúc khởi động): không luật, không estimator, không `RiskDecision`
  (`risk=None` → cột `decided_by` NULL); điểm 4 `detail` đúng 3 khoá `{strategy, route: AUTO, policy_sha256}`; → B17 (không
  `action_plan_hash`) — B17 kiểm lại luật: chỉ `allow` thực thi, còn lại → E5.
- Điểm log 4 (3.6) qua `audit_detail` của chính lần `goto` + `policy_sha256`; ca LLM thêm `calibrated_prob`, `thresholds`, `factors`,
  `kb_gap`, `calibrator_version` (6C P5); `detail.strategy` ở MỌI đường điểm 4, cả lúc vận hành (D-67 thay Q-6C-3: trước chỉ khi EVAL_MODE). Dòng `lineage` cùng transaction
  audit; ca LLM thêm `prompt_id`, `prompt_version`, `model`, `calibrator_version`, `p_method`. Không lưu `rationale` (D-40).
- Mỗi nhánh một `goto` với `step`/`exit_code`/`escalation_reason_detail` hằng (P1). `step="B13/B14"`.
"""

import logging
from datetime import timedelta
from typing import Any, cast

from app.core.errors import LLMBudgetExceeded, LLMSchemaError, LLMUnavailable
from app.core.hashing import hash_action
from app.domain.action import PARAMS_BY_ACTION, Action
from app.domain.action_preview import action_preview
from app.domain.context import RequesterContext
from app.domain.exit_codes import CloseReason, ExitCode
from app.domain.facts import check_facts
from app.domain.intents import ANSWER_ONLY_INTENTS
from app.domain.messages import (
    policy_denied_text,
    question_msg,
    rejection_msg,
    target_phrase,
)
from app.domain.requester_choice import (
    CONSENT_STOP_NOTE,
    ActionConsent,
    StrictActionConsent,
)
from app.domain.risk_review import (
    NewReview,
    ReviewBinding,
    ReviewCase,
    ReviewItem,
    ReviewReason,
)
from app.domain.states import (
    S_ASSESSING,
    S_CLARIFYING,
    S_ESCALATED,
    S_EXECUTING,
    S_REJECTED,
)
from app.domain.ticket_state import ChunkRef, RiskDecision
from app.graph import effects
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.graph.goto import goto
from app.graph.requester_consent import (
    consent_matches,
    consent_required,
    strict_active,
    strict_consent_matches,
    strict_operation,
)
from app.graph.review_source import (
    MAX_DOSSIERS,
    Reading,
    ReviewDraft,
    ScriptedReviewSource,
    TicketReviewSource,
    case_block,
    policy_version,
    review_standing,
)
from app.graph.tracing import NodeFn
from app.risk.context import build_ctx
from app.risk.estimator import MAX_EVIDENCE, RiskEstimate, evidence_for_estimator
from app.risk.models import RiskContext, RuleVerdict
from app.risk.policy_engine import evaluate
from app.risk.strategy import (
    RUNTIME_SELECTABLE,
    STRATEGIES,
    FullAutoBypass,
    Strategy,
    decide_runtime,
    needs_llm,
    needs_rules,
)
from app.settings import policy_sha256

log = logging.getLogger(__name__)
DEFAULT_STRATEGY: Strategy = "hybrid"  # trước D-67 chỉ có `hybrid` chạy lúc vận hành → ticket cũ (strategy NULL) chạy như vậy
LLM_DOWN_REASON = "Không ước lượng được rủi ro → không tự làm, chuyển L1 xem"  # D-104 R3A (trước: chuyển L2)
# R3B: không luật nào khớp lúc vận hành → dừng, không để model cũ chọn tuyến. R4b dùng lại khi xác minh xong vẫn không có luật
NO_RULE_GATE = "no_rule_fail_closed"  # `detail.runtime_gate` của điểm 4 — `audit/check.py` nhận dạng dòng này
NO_RULE_REASON = "Không luật nào khớp → dừng, chưa thực hiện, chờ người xem"
NO_RULE_NOTE = (
    "Chưa thực thi: không có luật nào cho yêu cầu này, bước xác minh rủi ro chưa bật. Chưa ai duyệt và chưa có gì được ghi ra hệ thống đích; xem "
    "lại yêu cầu trước khi làm tay."
)
_POINT4 = ("decided_by", "policy_decision", "matched_rule_id", "risk_level", "reason", "route", "raw_prob", "p_method")


def _point4(decision: RiskDecision, all_matched: list[str]) -> dict[str, Any]:
    """Điểm log 4 (phase3 3.6) — định danh luật, enum, câu mô tả luật từ `policy.json`; không chữ người dùng."""
    data = decision.model_dump(mode="json")
    return {
        **{k: data[k] for k in _POINT4}, "all_matched": all_matched, "policy_version_id": None,
        "policy_sha256": policy_sha256(),
    }  # fmt: skip


def kb_gap(evidence: list[ChunkRef], est: RiskEstimate) -> bool:
    """6C P9 (N4, Q-6C-4): không còn khối bằng chứng nào THỰC tới LLM — estimator gửi tối đa `MAX_EVIDENCE` khối, gateway có thể
    cắt (`evidence_trimmed`). Rỗng → True. Q-6C-8: `evidence_trimmed` không phải `int` thật (kể cả `bool`) hoặc âm → coi là thiếu
    bằng chứng (estimator khác `LlmRiskEstimator` không được mở đường AUTO bằng số đếm sai)."""
    trimmed = est.evidence_trimmed
    if type(trimmed) is not int or trimmed < 0:  # `type(...) is int` loại cả bool (lớp con của int)
        return True
    return min(len(evidence), MAX_EVIDENCE) - trimmed <= 0


async def ticket_strategy(deps: NodeDeps, ticket_id: str) -> Strategy:
    """D-67: chiến lược đã chụp trên ticket. NULL (ticket cũ) → `hybrid`. Ngoài tập cho phép của chế độ hiện tại (ticket đang mở chụp
    `hybrid_guarded` trước R3B; ngoài ra không được xảy ra: route PUT chỉ nhận `RUNTIME_SELECTABLE`, ticket chỉ nhận chiến lược EVAL từ
    env đã qua `check_strategy`) → KHÔNG chạy chiến lược đó: `hybrid` + log cảnh báo (id ticket, không chữ người dùng)."""
    raw = await deps.tickets.strategy_of(ticket_id)
    if raw is None:
        return DEFAULT_STRATEGY
    allowed: frozenset[str] = STRATEGIES if deps.eval_mode else frozenset(RUNTIME_SELECTABLE)
    if raw not in allowed:
        log.warning("ticket %s: chiến lược %r ngoài tập cho phép của chế độ hiện tại — chạy %s", ticket_id, raw, DEFAULT_STRATEGY)
        return DEFAULT_STRATEGY
    return cast(Strategy, raw)


def make(deps: NodeDeps) -> NodeFn:
    async def b12_assess(state: Any) -> dict[str, Any]:
        if state.get("intent") in ANSWER_ONLY_INTENTS:  # D-76: intent chỉ-trả-lời không bao giờ tới M5 — tới đây là bug → E9
            raise ValueError(f"b12_assess nhận intent chỉ-trả-lời {state.get('intent')!r} — không bao giờ đánh giá hành động")
        action = Action.model_validate(state["intended_action"])  # thiếu = bug B11 → E9
        strategy = await ticket_strategy(deps, state["ticket_id"])

        demo_rule = False
        demo = deps.risk_evidence if isinstance(deps.risk_evidence, ScriptedReviewSource) else None

        async def read_rule() -> Reading:
            hours_mode = await deps.hours_mode.mode()  # D-97: chế độ giả lập giờ hành chính lúc đánh giá (`real` = giờ thật)
            ctx = build_ctx(state, current_run().clock.now(), deps.business_hours, hours_mode=hours_mode)
            return (evaluate(action, ctx) if needs_rules(strategy) else None), ctx, hours_mode

        verdict, ctx, hours_mode = await read_rule()
        strict = strict_active(state, enabled=deps.strict_requester_transactions)
        matches_consent = strict_consent_matches if strict else consent_matches
        if (state.get("action_consent") is not None and not matches_consent(state, action, ctx, verdict)
                and (verdict is None or verdict.decision != "deny")):
            # The target, facts, current rule, policy, time window or receipt changed. No automatic or substitute approval.
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B12", event="requester_confirmation_stale",
                exit_code=ExitCode.E5.value, escalation_reason_detail="recheck_failed", escalation_note=CONSENT_STOP_NOTE,
                audit_detail={"consent": "stale", "write_calls": 0},
            )  # fmt: skip
        review: dict[str, Any] | None = None  # R4b: vì sao không (còn) chờ L1; None = cờ tắt hoặc luật đã quyết
        if not deps.eval_mode and deps.risk_reviews is not None:
            opened = await effects.peek(state, "risk_review_create", step="B14")
            if opened is not None:  # chết sau khi mở hồ sơ ở chính lượt này → chờ hồ sơ đó, không gọi model lần nữa
                return await _wait_for_l1(state, opened, None, {"recovered": True})
            if demo is not None and not state.get("risk_review_id") and (verdict is None or not verdict.matched):
                direct = demo.rule(state["ticket_id"], action, ctx, ())
                if direct and direct.matched and direct.decision in ("approval_required", "technical_l2"):
                    verdict, demo_rule = direct, True
            if verdict is None or not verdict.matched:
                source = TicketReviewSource(ticket_id=state["ticket_id"], action=action, read_rule=read_rule,
                                            evidence=deps.risk_evidence, privacy=deps.privacy)  # fmt: skip
                waiting, review, verified = await _review(state, action, strategy, source, use_model=needs_llm(strategy, verdict))
                if waiting is not None:
                    return waiting
                verdict, ctx, hours_mode = await read_rule()  # các lần gọi model có thể kéo dài tới 50 s: quyết định theo luật lúc này
                if verified and demo is not None and (verdict is None or not verdict.matched):
                    candidate = demo.rule(state["ticket_id"], action, ctx, verified)
                    if candidate and candidate.matched and candidate.decision in ("approval_required", "technical_l2"):
                        verdict, demo_rule = candidate, True
                    elif review.get("reason") == "POLICY_GAP" and demo.has_policy:
                        # Không suy ra thiếu luật khi chính liên kết dữ kiện chưa được backend xác nhận.
                        review["reason"] = "MISSING_CONTEXT" if demo.missing_link else "INVALID_DATA"
        all_matched = list(verdict.all_matched) if verdict is not None else []
        lineage: dict[str, Any] = {"policy_version_id": None, "kb_version": state.get("kb_version"), "commit_sha": deps.commit_sha}
        mode: dict[str, Any] = {"strategy": strategy}  # D-67: ở MỌI đường điểm 4, cả lúc vận hành (trước: chỉ khi EVAL_MODE — Q-6C-3)
        if hours_mode != "real":  # D-97: ca chạy với giờ giả lập — truy được ở điểm 4 (giờ thật: không thêm khoá, detail như cũ)
            mode["hours_mode"] = hours_mode
        if not deps.eval_mode and not (verdict is not None and verdict.matched):  # R3B: vận hành chỉ đi tiếp khi có LUẬT quyết
            if review is not None:
                return await _manual(state, action, review)
            closed = RiskDecision(
                decided_by="rule", policy_decision=None, matched_rule_id=None, raw_prob=None, calibrated_prob=None,
                p_method=None, risk_level="high", route="ESCALATE_L2", reason=NO_RULE_REASON, thresholds=None,
            )  # fmt: skip
            gate: dict[str, Any] = {"runtime_gate": NO_RULE_GATE, **mode}
            note = NO_RULE_NOTE
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B13/B14", event="llm_layer_disabled",
                audit_detail={**_point4(closed, all_matched), **gate}, lineage=lineage, risk=closed,
                exit_code=ExitCode.E5.value, escalation_reason_detail="llm_layer_disabled", escalation_note=note,
            )  # fmt: skip
        est: RiskEstimate | None = None
        gap = False
        if needs_llm(strategy, verdict):
            # Q-6C-9: kiểm lại đầu vào B14 (danh sách trắng N1 dựa vào `type` + `facts` tập đóng) — lệch = bug → E9 qua boundary,
            # NGOÀI nhánh bắt lỗi estimator (không thành E5 `llm_layer_disabled`); estimator không được gọi.
            check_facts(action.facts)
            if action.type not in PARAMS_BY_ACTION:
                raise ValueError("B14: action.type ngoài PARAMS_BY_ACTION")
            try:  # LỚP 2 (B14)
                evidence = evidence_for_estimator(
                    state.get("retrieved") or [], state.get("retrieval_score"), deps.constants.RETRIEVAL_THRESHOLD
                )  # S0-P9
                est = await deps.estimator.estimate(action, ctx, evidence)
            except (LLMUnavailable, LLMSchemaError, LLMBudgetExceeded) as exc:
                down = RiskDecision(
                    decided_by="llm", policy_decision=None, matched_rule_id=None, raw_prob=None, calibrated_prob=None,
                    p_method=None, risk_level="high", route="HITL", reason=LLM_DOWN_REASON, thresholds=None,
                )  # fmt: skip
                detail = {**_point4(down, all_matched), "estimator_error": type(exc).__name__, **mode}
                return await goto(  # chỉ EVAL_MODE tới đây (R3B) — D-104 R3A: lỗi model → L1, không L2, không mã thoát
                    state, S_ASSESSING, next_node="b15_prepare_approval", step="B13/B14", event="llm_layer_disabled",
                    audit_detail=detail, lineage=lineage, risk=down,
                )  # fmt: skip
            gap = kb_gap(evidence, est)
        c = deps.constants
        outcome = decide_runtime(
            strategy, verdict, est, calibrator=deps.calibrator, thresholds=(c.THRESHOLD_LOW, c.THRESHOLD_HIGH),
            kb_gap=gap,
        )  # fmt: skip
        if isinstance(outcome, FullAutoBypass):  # 6C P4 (Q-6-8 = C): không `RiskDecision` → cột `decided_by` NULL; B17 kiểm lại luật
            return await goto(
                state, S_EXECUTING, next_node="b17_execute", step="B13/B14", event="risk_decided",
                audit_detail={"strategy": "full_auto", "route": "AUTO", "policy_sha256": policy_sha256()}, lineage=lineage,
                risk=None,
            )  # fmt: skip
        decision = outcome
        detail = {**_point4(decision, all_matched), **mode}
        if demo_rule:
            detail.update(demo=True, review_id=state.get("risk_review_id"), demo_policy="P1/P2-v1")
        if est is not None:  # 6C P5 — điểm 4 + lineage ca có gọi LLM (không `rationale`, D-40)
            cal_version = deps.calibrator.params.version if deps.calibrator is not None else None
            detail |= {"factors": [f.value for f in est.factors], "kb_gap": gap, "calibrator_version": cal_version}
            if decision.decided_by == "llm":
                data = decision.model_dump(mode="json")
                detail |= {"calibrated_prob": data["calibrated_prob"], "thresholds": data["thresholds"]}
            else:  # `hybrid_guarded`: luật cho phép, LLM không nâng mức — quyết định của luật, giữ vết lần kiểm
                detail |= {"guard_raw_prob": est.raw_prob}
            lineage |= {
                "prompt_id": est.prompt_id, "prompt_version": est.prompt_version, "model": est.model,
                "calibrator_version": cal_version, "p_method": est.p_method,
            }  # fmt: skip
        if strict and decision.route in {"AUTO", "HITL"} and consent_required(state, action, enabled=True):
            expected = "AUTO" if verdict is not None and verdict.decision == "allow" else "HITL"
            if (decision.route != expected or verdict is None or not verdict.matched
                    or verdict.decision not in {"allow", "approval_required"}):
                return await goto(
                    state, S_ESCALATED, next_node="b20_audit", step="B12", event="requester_confirmation_invalid",
                    exit_code=ExitCode.E5.value, escalation_reason_detail="recheck_failed",
                    escalation_note=CONSENT_STOP_NOTE, consent_stop="invalid",
                    audit_detail={"strict_transaction": True, "consent": "route_changed", "write_calls": 0},
                )  # fmt: skip
            if not strict_consent_matches(state, action, ctx, verdict):
                return await _ask_requester(state, action, ctx, decision, detail, strict=True, verdict=verdict)
        elif (decision.route == "AUTO" and consent_required(state, action, enabled=deps.enable_requester_choice)
                and not consent_matches(state, action, ctx, verdict)):
            return await _ask_requester(state, action, ctx, decision, detail)
        if decision.route == "AUTO":  # `decide_runtime` bảo đảm: chỉ luật `allow`; cấm F1 (`domain/states.py`) là lớp sau
            return await goto(
                state, S_EXECUTING, next_node="b17_execute", step="B13/B14", event="risk_decided",
                audit_detail=detail, lineage=lineage, risk=decision,
            )  # fmt: skip
        if decision.route == "DENY":
            return await _denied(state, action, decision, detail, lineage)
        if decision.route == "HITL":
            return await goto(
                state, S_ASSESSING, next_node="b15_prepare_approval", step="B13/B14", event="risk_decided",
                audit_detail=detail, lineage=lineage, risk=decision,
            )  # fmt: skip
        if decision.decided_by == "llm":  # 6C P3: LLM chuyển L2 — mã riêng, khác lỗi estimator (`llm_layer_disabled`)
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B13/B14", event="risk_decided",
                audit_detail=detail, lineage=lineage, risk=decision, exit_code=ExitCode.E5.value,
                escalation_reason_detail="llm_high_risk",
                risk_factors=[f.value for f in est.factors] if est is not None else None,  # D-98: chỉ B20 đọc (vế lý do)
            )  # fmt: skip
        return await goto(  # luật `technical_l2` (D-104 D04): lý do riêng, không phải ca cấm
            state, S_ESCALATED, next_node="b20_audit", step="B13/B14", event="risk_decided",
            audit_detail=detail, lineage=lineage, risk=decision, exit_code=ExitCode.E5.value,
            escalation_reason_detail="technical_l2",
        )  # fmt: skip

    async def _ask_requester(
        state: Any, action: Action, ctx: RiskContext, decision: RiskDecision, detail: dict[str, Any],
        *, strict: bool = False, verdict: RuleVerdict | None = None,
    ) -> dict[str, Any]:
        preview = action_preview(action, strict=strict)
        allowed_decisions = {"allow", "approval_required"} if strict else {"allow"}
        run = current_run()
        operation = strict_operation(state, action, ctx, verdict, revision=run.turn_id) if strict else None
        if (preview is None or decision.decided_by != "rule" or decision.policy_decision not in allowed_decisions
                or not decision.matched_rule_id or (strict and operation is None)):
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B12", event="requester_confirmation_invalid",
                exit_code=ExitCode.E5.value, escalation_reason_detail="recheck_failed",
                escalation_note=CONSENT_STOP_NOTE, audit_detail={"consent": "invalid_preview", "write_calls": 0},
            )  # fmt: skip
        deadline = run.clock.now() + timedelta(hours=deps.constants.CLARIFY_TIMEOUT_HOURS)
        receipt = (StrictActionConsent.for_operation(
            operation=operation, expires_at=deadline,
            within_business_hours=ctx.within_business_hours, target_is_other=ctx.target_is_other,
        ) if operation is not None else ActionConsent.open(
            ticket_id=state["ticket_id"], requester_id=ctx.requester.user_id, turn_id=run.turn_id,
            expires_at=deadline, action_hash=hash_action(action), policy_hash=policy_sha256(),
            rule_id=decision.matched_rule_id, within_business_hours=ctx.within_business_hours,
            target_is_other=ctx.target_is_other,
        ))  # fmt: skip
        text = receipt.prompt(preview)
        if deps.output_guard.violation(text) is not None:
            return await goto(
                state, S_ESCALATED, next_node="b20_audit", step="B12", event="requester_confirmation_invalid",
                exit_code=ExitCode.E5.value, escalation_reason_detail="recheck_failed",
                escalation_note=CONSENT_STOP_NOTE, audit_detail={"consent": "guard", "write_calls": 0},
            )  # fmt: skip
        ref = await effects.once(
            state, "notify_user", deps.notifier.notify_user, state["ticket_id"], text, "answer",
            step="B12", sub="requester_confirmation",
        )  # fmt: skip
        await effects.once(
            state, "deadline_set", deps.deadlines.set, state["ticket_id"], "clarify", deadline, run.turn_id,
            step="B12", sub="requester_confirmation",
        )  # fmt: skip
        strict_fields: dict[str, Any] = {"strict_transaction_required": True} if strict else {}
        return await goto(
            state, S_CLARIFYING, next_node="clarify_wait", step="B12", event="requester_confirmation_asked",
            risk=decision, action_consent=receipt.model_dump(mode="json"), requester_confirm_required=True,
            **strict_fields,
            audit_detail={**detail, "consent": "awaiting", "action_hash": receipt.action_hash,
                          **({"strict_transaction": True} if strict else {})},
            conversation=[{**question_msg(text, ref), "origin": "action_consent"}],
        )  # fmt: skip

    async def _wait_for_l1(state: Any, review_id: str | None, version: str | None, detail: dict[str, Any]) -> dict[str, Any]:
        """`version` None = không biết hồ sơ lúc mở → sau khi L1 xác minh, B12 coi là cũ. `risk` xoá: chưa có quyết định nào. `step="B14"`,
        KHÔNG phải `B13/B14`: dashboard, trace và bộ đo coi mọi dòng `B13/B14` là một quyết định (điểm log 4)."""
        return await goto(
            state, S_ASSESSING, next_node="risk_review_wait", step="B14", event="review_requested",
            risk_review_id=review_id, risk_review_version=version, risk=None, audit_detail={"review_id": review_id, **detail},
        )  # fmt: skip

    async def _manual(state: Any, action: Action, review: dict[str, Any]) -> dict[str, Any]:
        """Đề xuất R5A. Không có hợp đồng cập nhật nguồn hay chủ policy. Mục unknown không thể xác minh."""
        assert deps.risk_reviews is not None
        pending_id = None
        previous = state.get("risk_review_id")
        prior = await deps.risk_reviews.get(int(previous)) if previous else None
        within_limit = previous is None or (prior is not None and prior.dossier_version < MAX_DOSSIERS)
        if within_limit and case_block(action, deps.privacy) is None and review.get("standing") != "invalid":
            at = current_run().clock.now()
            reason: ReviewReason = "POLICY_GAP" if review.get("reason") == "POLICY_GAP" else "INVALID_DATA"
            if review.get("reason") == "MISSING_CONTEXT":
                reason = "MISSING_CONTEXT"
            item = ReviewItem(id=reason, kind="fact", source="backend", known=False)
            new = NewReview(
                ticket_id=state["ticket_id"], requested_for=action.requested_for, reason=reason,
                case=ReviewCase(targets=("unknown",), items=(item,)), deadline=at + deps.risk_review_window,
                policy_version=policy_version(),
            )
            pending_id = await effects.once(state, "risk_review_create", deps.risk_reviews.create, new, at=at, step="B14")
        return await _wait_for_l1(state, pending_id, None, {"manual": review})

    async def _review(
        state: Any, action: Action, strategy: Strategy, source: TicketReviewSource, *, use_model: bool
    ) -> tuple[dict[str, Any] | None, dict[str, Any], tuple[ReviewBinding, ...]]:
        """Chỉ trả binding của hồ sơ đã xác minh còn hiệu lực. Bên gọi xét lại luật hiện hành trước khi chờ thủ công."""
        assert deps.risk_reviews is not None
        check_facts(action.facts)  # dữ kiện ngoài tập đóng = bug → E9, không đưa cho L1
        ticket_id, review_id = state["ticket_id"], state.get("risk_review_id")
        if review_id is None:
            draft = await source.prepare(deps.risk_sampler if use_model else None)
        else:  # đã có hồ sơ: đọc lại từ bảng, không gọi model nữa
            row = await deps.risk_reviews.get(int(review_id))
            now = await source.current()
            opened_version = state.get("risk_review_version")
            standing = review_standing(row, now, ticket_id=ticket_id, opened_version=opened_version, at=current_run().clock.now())
            seen = {"review_id": review_id, "standing": standing}
            if standing == "waiting":
                return await _wait_for_l1(state, review_id, opened_version, {"standing": standing}), seen, ()
            if standing == "current" and row is not None:  # dữ kiện đủ và còn mới mà vẫn không có luật: thiếu quy định
                reason = row.reason if row.reason in ("MISSING_CONTEXT", "INVALID_DATA") else "POLICY_GAP"
                return None, {**seen, "reason": reason}, row.bindings or ()
            if row is None or standing == "invalid" or row.dossier_version >= MAX_DOSSIERS:
                return None, seen, ()
            draft = ReviewDraft("STALE", now)
        if await source.rule_decided():  # ngay trước khi lưu: luật vừa khớp (vd tới giờ hành chính) thì không mở hồ sơ
            return None, {"reason": "RULE_DECIDED"}, ()
        if draft.snapshot.case is None:
            return None, {**draft.audit(), "blocked": draft.snapshot.blocked}, ()
        at = current_run().clock.now()
        votes = draft.votes
        new = NewReview(
            ticket_id=ticket_id, requested_for=action.requested_for, reason=draft.reason, case=draft.snapshot.case,
            deadline=at + deps.risk_review_window, policy_version=policy_version(), calls=draft.calls,
            votes_approval=None if votes is None else votes.approval, votes_escalate_l2=None if votes is None else votes.escalate_l2,
            suggested_route=None if votes is None else votes.leader,
        )  # fmt: skip
        created = await effects.once(state, "risk_review_create", deps.risk_reviews.create, new, at=at, step="B14")
        if created is None:
            raise RuntimeError("b12: mở hồ sơ xác minh không trả mã")  # bug → E9
        return await _wait_for_l1(state, created, draft.snapshot.version, {**draft.audit(), "strategy": strategy}), {}, ()

    async def _denied(
        state: Any, action: Action, decision: RiskDecision, detail: dict[str, Any], lineage: dict[str, Any]
    ) -> dict[str, Any]:
        """Luật cấm: một tin theo mẫu (B20 không gửi vì không có `exit_code` — khuôn nhánh từ chối của B16) → `S_REJECTED`."""
        requester = RequesterContext.model_validate(state["requester_context"]).user_id
        reason = deps.templates.user_reason_rules.get(decision.matched_rule_id or "")
        text = policy_denied_text(action.type, target_phrase(action, requester), reason)
        if deps.output_guard.violation(text) is not None:  # mẫu cũng là chữ gửi người dùng → câu chung, không định danh
            text = policy_denied_text("", "", None)
        ref = await effects.once(
            state, "notify_user", deps.notifier.notify_user, state["ticket_id"], text, "none", step="B12",
        )  # fmt: skip
        return await goto(
            state, S_REJECTED, next_node="b20_audit", step="B13/B14", event="risk_decided",
            audit_detail=detail, lineage=lineage, risk=decision, close_reason=CloseReason.REJECTED_BY_POLICY.value,
            conversation=[rejection_msg(text, ref)],
        )  # fmt: skip

    return b12_assess
