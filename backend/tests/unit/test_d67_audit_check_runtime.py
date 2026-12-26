"""D-67 P1.4 — bất biến `audit/check.py` (`_point4_need`) ĐÚNG với dòng audit điểm 4 do chính node B12 sinh, chiến lược chụp trên ticket —
không báo thiếu sai (dòng đủ → []), không bỏ lọt (bỏ một trường bắt buộc → đúng trường đó).

D-104 R3B (sửa có chủ ý): `hybrid_guarded` và nhánh "không luật nào khớp" có dòng `risk_decided` CHỈ ở EVAL_MODE (cột `eval_mode` của CASES);
lúc vận hành không luật nào khớp → dòng `llm_layer_disabled` mang `runtime_gate` (`test_runtime_no_rule_row_passes_audit_check`).
"""

import copy
from typing import Any

import pytest
from app.audit.check import Missing, required
from app.graph.nodes.b12_assess import NO_RULE_GATE
from tests.fakes.risk_estimator import FakeRiskEstimator
from tests.unit.test_b12_llm import CAL, _est, _no_match, _node, _rule_match

T = "t1"
RULE_FIELDS = ("decided_by", "policy_decision", "risk_level", "reason", "detail.route", "detail.policy_sha256")
LLM_FIELDS = ("risk_level", "reason", "detail.route", "detail.policy_sha256", "raw_prob", "p_method", "detail.thresholds")


async def _row(state: dict[str, Any], strategy: str, *, eval_mode: bool, event: str = "risk_decided") -> dict[str, Any]:
    _, h, _ = await _node(state, estimator=FakeRiskEstimator(_est(0.05, 0)), calibrator=CAL, strategy=strategy,  # type: ignore[arg-type]
                          eval_mode=eval_mode)  # fmt: skip
    [row] = h.audit.of(T, event)
    return {"log_id": 11, **copy.deepcopy(row)}


def _drop(row: dict[str, Any], field: str) -> dict[str, Any]:
    out = copy.deepcopy(row)
    if field.startswith("detail."):
        del out["detail"][field.removeprefix("detail.")]
    else:
        out[field] = None
    return out


CASES = [
    pytest.param("rule_only", "khong-khop", True, ("rule", None, "HITL"), RULE_FIELDS[:1] + RULE_FIELDS[2:], id="eval-rule_only-khong-khop"),
    pytest.param("rule_only", "luat", False, ("rule", "allow", "AUTO"), RULE_FIELDS, id="rule_only-luat-allow"),
    pytest.param("hybrid", "luat", False, ("rule", "allow", "AUTO"), RULE_FIELDS, id="hybrid-luat-allow"),
    # D-104 D05 (sửa có chủ ý): p thấp + luật allow → quyết định của LUẬT (trước: llm/allow/AUTO); không luật nào → HITL (trước: AUTO)
    pytest.param("hybrid_guarded", "luat", True, ("rule", "allow", "AUTO"), RULE_FIELDS, id="eval-hybrid_guarded-allow-luat"),
    pytest.param("hybrid_guarded", "khong-khop", True, ("llm", None, "HITL"), LLM_FIELDS, id="eval-hybrid_guarded-khong-khop-llm"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("strategy", "path", "eval_mode", "shape", "required_fields"), CASES)
async def test_runtime_point4_row_passes_audit_check(
    strategy: str, path: str, eval_mode: bool, shape: tuple[str, str | None, str], required_fields: tuple[str, ...]
) -> None:
    """Dòng điểm 4 đủ trường → `required` không báo thiếu (không báo sai); `detail.strategy` = chiến lược của ticket."""
    row = await _row(_rule_match() if path == "luat" else _no_match(), strategy, eval_mode=eval_mode)
    assert (row["decided_by"], row.get("policy_decision"), row["detail"]["route"]) == shape
    assert row["detail"]["strategy"] == strategy
    assert required(T, [row], final_state=None) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("strategy", "path", "eval_mode", "shape", "required_fields"), CASES)
async def test_runtime_point4_row_missing_field_is_reported(
    strategy: str, path: str, eval_mode: bool, shape: tuple[str, str | None, str], required_fields: tuple[str, ...]
) -> None:
    """Không bỏ lọt: bỏ ĐÚNG một trường bắt buộc → `Missing` nêu đúng trường đó (trừ `decided_by` của dòng LLM: bỏ nó thì dòng rơi về
    danh sách luật — đã có test ở `test_audit_check_m5`)."""
    row = await _row(_rule_match() if path == "luat" else _no_match(), strategy, eval_mode=eval_mode)
    for field in required_fields:
        # rule_only không khớp mất `decided_by` hoặc `detail.route` → ra khỏi nhánh `rule_only ∧ HITL` → danh sách luật cũ → thiếu
        # thêm `policy_decision` (thứ tự hợp đồng `RULE_FIELDS`) — vẫn bị bắt, chặt hơn chứ không lỏng hơn
        extra = row["decided_by"] == "rule" and row.get("policy_decision") is None and field in ("decided_by", "detail.route")
        want = tuple(f for f in RULE_FIELDS if f in (field, "policy_decision")) if extra else (field,)
        assert required(T, [_drop(row, field)], final_state=None) == [Missing(T, 4, 11, want)], field


@pytest.mark.asyncio
@pytest.mark.parametrize(("strategy", "recorded"), [("rule_only", "rule_only"), ("hybrid", "hybrid"), ("hybrid_guarded", "hybrid")])
async def test_runtime_no_rule_row_passes_audit_check(strategy: str, recorded: str) -> None:
    """R3B: vận hành, không luật nào khớp → dòng cổng dừng đủ trường ở mọi chiến lược; ticket cũ `hybrid_guarded` ghi `hybrid`."""
    row = await _row(_no_match(), strategy, eval_mode=False, event="llm_layer_disabled")
    assert (row["detail"]["runtime_gate"], row["detail"]["strategy"]) == (NO_RULE_GATE, recorded)
    assert required(T, [row], final_state=None) == []


@pytest.mark.asyncio
async def test_rule_only_without_strategy_annotation_still_flagged() -> None:
    """Đối chứng (không nới bất biến): dòng `rule_only` mất `detail.strategy` → `policy_decision` NULL bị báo thiếu như trước."""
    row = await _row(_no_match(), "rule_only", eval_mode=True)
    del row["detail"]["strategy"]
    assert required(T, [row], final_state=None) == [Missing(T, 4, 11, ("policy_decision",))]
