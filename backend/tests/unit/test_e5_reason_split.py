"""M2 (ĐP 08/11): tách lý do E5 — luật cấm (`policy_deny`) khỏi lớp AI lỗi (`llm_layer_disabled`).

- D-104 R3A (sửa có chủ ý): luật `deny` → `S_REJECTED`, không còn sinh `policy_deny`; lỗi estimator → B15 (L1; từ R3B chỉ còn ở EVAL_MODE).
  E5 mới của luật là `technical_l2`. R3B (TẠM tới R4): vận hành không luật nào khớp dùng lại `llm_layer_disabled`.
- Ghi chú bàn giao L2: luật cấm → câu E5 như cũ; chưa đánh giá được rủi ro → câu riêng trung tính (cả ca không gọi model); cảnh báo deny
  nối vào mọi E5 trừ `technical_l2`; L2 không "hoàn tất" được cả hai (B20 5.1), chỉ `technical_l2` thật đóng `completed` được.
  Không sửa ghi chú lịch sử đã lưu.
- `eval/predictions` không đổi hình dạng: `eval/test_predictions_e5_reason.py` (cần `EVAL_MODE` của conftest thư mục eval).
"""

from typing import Any

import pytest
from app.audit.handoff import build_handoff, is_deny_case
from app.audit.labels import REASON_LABELS
from app.core.errors import LLMBudgetExceeded, LLMSchemaError, LLMUnavailable
from app.domain.escalation_close import cannot_complete
from app.domain.exit_codes import REASON_DETAILS, ExitCode
from app.domain.states import S_ESCALATED, S_REJECTED
from app.domain.ticket_state import RiskDecision
from app.graph.nodes import b12_assess
from app.risk.models import RuleVerdict
from app.settings import EscalationTemplates, get_escalation_templates
from pydantic import ValidationError
from tests.unit.test_b12_assess import (
    POINT4,
    SpyEstimator,
    _action,
    _node,
    _state,
    assert_llm_down_to_l1,
    assert_runtime_gate,
)

TEMPLATES = get_escalation_templates()
ASSESSMENT_NOTE = "Chưa đánh giá được rủi ro. Kiểm tra quy định, dữ kiện và khả năng sử dụng lớp AI trước khi đánh giá thủ công."
DENY = RuleVerdict(matched=True, decision="deny", rule_id="R12", all_matched=["R12", "R20"], description="Cấm")
TECHNICAL = RuleVerdict(matched=True, decision="technical_l2", rule_id="RX1", all_matched=["RX1", "R20"], description="Kỹ thuật")


# ---- B12 ---------------------------------------------------------------------------------------------------------------------


def test_policy_deny_is_a_known_reason_with_label() -> None:
    assert "policy_deny" in REASON_DETAILS and "llm_layer_disabled" in REASON_DETAILS
    assert REASON_LABELS["policy_deny"] == "Không được phép theo chính sách"
    assert REASON_LABELS["llm_layer_disabled"] == "Chưa đánh giá được rủi ro"
    assert REASON_LABELS["llm_unavailable"] == "Lớp AI không phản hồi"
    assert REASON_LABELS["technical_l2"] == "Cần kỹ thuật viên điều tra nguyên nhân"


@pytest.mark.asyncio
async def test_b12_deny_rule_no_longer_writes_policy_deny(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(b12_assess, "evaluate", lambda action, ctx: DENY)
    out, h, _ = await _node(_state())
    assert (out["status"], out["next"], out["close_reason"]) == (S_REJECTED, "b20_audit", "rejected_by_policy")
    [row] = h.audit.of("t1", "risk_decided")
    assert row.get("exit_code") is None and row["step"] == "B13/B14" and row["close_reason"] == "rejected_by_policy"
    assert set(row["detail"]) == POINT4  # điểm log 4 không đổi hình dạng, không có `escalation_reason_detail`


@pytest.mark.asyncio
async def test_b12_technical_l2_rule_has_its_own_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(b12_assess, "evaluate", lambda action, ctx: TECHNICAL)
    out, h, _ = await _node(_state())
    assert (out["status"], out["next"], out["exit_code"]) == (S_ESCALATED, "b20_audit", "E5")
    assert out["escalation_reason_detail"] == "technical_l2"
    [row] = h.audit.of("t1", "risk_decided")
    assert row["exit_code"] == "E5" and row["detail"]["escalation_reason_detail"] == "technical_l2"
    assert set(row["detail"]) - {"escalation_reason_detail"} == POINT4


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [LLMUnavailable("x"), LLMSchemaError("x"), LLMBudgetExceeded("x")])
async def test_b12_estimator_error_is_not_an_l2_case(exc: Exception) -> None:
    """Đường estimator bản cũ — từ R3B chỉ còn ở EVAL_MODE."""
    out, h, _ = await _node(_state(intended_action=_action(owner=False)), estimator=SpyEstimator(exc=exc), eval_mode=True)
    assert_llm_down_to_l1(out)
    [row] = h.audit.of("t1", "llm_layer_disabled")
    assert row["detail"]["estimator_error"] == type(exc).__name__
    assert row.get("exit_code") is None and "escalation_reason_detail" not in row["detail"]


@pytest.mark.asyncio
async def test_b12_runtime_no_rule_reuses_llm_layer_disabled_and_l2_cannot_complete_it() -> None:
    """R3B (TẠM tới R4): vận hành không luật nào khớp → lý do có sẵn `llm_layer_disabled`, L2 không đóng `completed` được."""
    spy = SpyEstimator(result=(0.0, "self_report"))
    out, h, _ = await _node(_state(intended_action=_action(owner=False)), estimator=spy)
    row = assert_runtime_gate(out, h)
    assert spy.calls == 0 and "estimator_error" not in row["detail"]
    assert row["detail"]["escalation_reason_detail"] == "llm_layer_disabled"
    assert cannot_complete("completed", exit_code=out["exit_code"], is_deny_case=False, reason_detail=out["escalation_reason_detail"])


@pytest.mark.asyncio
async def test_b12_allow_and_hitl_have_no_reason_detail() -> None:
    out, _, _ = await _node(_state())
    assert "escalation_reason_detail" not in out and "exit_code" not in out


# ---- ghi chú bàn giao L2 -----------------------------------------------------------------------------------------------------


def _note(code: str, reason: str | None, **state: Any) -> Any:
    st: dict[str, Any] = {"exit_code": code, "redacted_request": "gia hạn VPN", **state}
    if reason is not None:
        st["escalation_reason_detail"] = reason
    return build_handoff(st, TEMPLATES, retrieval_threshold=0.5)


def test_handoff_policy_deny_same_as_before() -> None:
    risk = RiskDecision(decided_by="rule", policy_decision="deny", matched_rule_id="R12", raw_prob=None, calibrated_prob=None,
                        p_method=None, risk_level="high", route="ESCALATE_L2", reason="Cấm", thresholds=None)  # fmt: skip
    note = _note("E5", "policy_deny", risk=risk)
    assert note.next_for_l2 == f"{TEMPLATES.of('E5').next_for_l2} {TEMPLATES.deny_warning}"
    assert "Chi tiết: Không được phép theo chính sách · policy_deny." in note.why_escalated
    assert ASSESSMENT_NOTE not in note.next_for_l2


def test_handoff_llm_layer_disabled_own_sentence_keeps_deny_warning() -> None:
    note = _note("E5", "llm_layer_disabled")
    assert note.next_for_l2 == f"{ASSESSMENT_NOTE} {TEMPLATES.deny_warning}"
    assert TEMPLATES.of("E5").next_for_l2 not in note.next_for_l2
    assert "Chi tiết: Chưa đánh giá được rủi ro · llm_layer_disabled." in note.why_escalated
    assert "do lớp AI lỗi" not in note.next_for_l2


@pytest.mark.parametrize("reason", [None, "llm_high_risk", "recheck_failed", "approval_target_unverified"])
def test_handoff_other_e5_reasons_unchanged(reason: str | None) -> None:
    assert _note("E5", reason).next_for_l2 == f"{TEMPLATES.of('E5').next_for_l2} {TEMPLATES.deny_warning}"


@pytest.mark.parametrize("code", [c.value for c in ExitCode if c is not ExitCode.E5])
def test_handoff_ai_sentence_only_for_e5(code: str) -> None:
    """Mẫu theo lý do khai báo dưới E5 — mã khác cùng lý do (nếu có) vẫn câu của mã đó, không cảnh báo deny."""
    assert _note(code, "llm_layer_disabled").next_for_l2 == TEMPLATES.of(code).next_for_l2


@pytest.mark.parametrize("reason", ["policy_deny", "llm_layer_disabled"])
def test_both_reasons_are_deny_cases_l2_cannot_complete(reason: str) -> None:
    deny = is_deny_case("E5", reason)
    assert deny
    assert cannot_complete("completed", exit_code="E5", is_deny_case=deny, reason_detail=reason)
    assert not cannot_complete("confirmed_denial", exit_code="E5", is_deny_case=True, reason_detail=reason)


def test_technical_l2_is_not_a_deny_case_and_may_complete() -> None:
    """D-104 D04: chỉ E5 `technical_l2` thật mới đóng `completed` được; cờ cấm cũ hoặc thiếu lý do → vẫn chặn."""
    assert is_deny_case("E5", "technical_l2") is False
    assert not cannot_complete("completed", exit_code="E5", is_deny_case=False, reason_detail="technical_l2")
    assert cannot_complete("completed", exit_code="E5", is_deny_case=True, reason_detail="technical_l2")
    assert cannot_complete("completed", exit_code="E5", is_deny_case=False)
    assert cannot_complete("completed", exit_code="E5", is_deny_case=False, reason_detail="policy_deny")


def test_handoff_technical_l2_no_deny_warning() -> None:
    note = _note("E5", "technical_l2")
    assert note.next_for_l2 == TEMPLATES.of("E5").next_for_l2_by_reason["technical_l2"]
    assert TEMPLATES.deny_warning not in note.next_for_l2


def test_templates_reason_keys_validated() -> None:
    raw = TEMPLATES.model_dump(mode="json")
    raw["codes"]["E5"]["next_for_l2_by_reason"] = {"khong_co_that": "x"}
    with pytest.raises(ValidationError, match="khong_co_that"):
        EscalationTemplates.model_validate(raw)
    raw["codes"]["E5"]["next_for_l2_by_reason"] = {"llm_layer_disabled": ""}
    with pytest.raises(ValidationError):
        EscalationTemplates.model_validate(raw)


def test_templates_loaded_by_reason() -> None:
    by_reason = TEMPLATES.of("E5").next_for_l2_by_reason
    assert set(by_reason) == {"llm_layer_disabled", "technical_l2"}  # D-104 R3A thêm `technical_l2`
    assert by_reason["llm_layer_disabled"] == ASSESSMENT_NOTE
    # D-84 (12/11): E1 có MỘT câu riêng cho `reverse_action_requested`; mã khác (trừ E5) vẫn không có
    assert set(TEMPLATES.of("E1").next_for_l2_by_reason) == {"reverse_action_requested"}
    # Intentional E4 scope-revision reasons: IT must not reuse the stale plan.
    e4 = TEMPLATES.of("E4").next_for_l2_by_reason
    assert set(e4) == {"access_revision_ambiguous", "scope_revision_ambiguous"}
    assert all("không sử dụng" in message.lower() for message in e4.values())
    assert all(not TEMPLATES.of(c.value).next_for_l2_by_reason
               for c in ExitCode if c not in (ExitCode.E5, ExitCode.E1, ExitCode.E4))
