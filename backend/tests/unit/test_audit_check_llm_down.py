"""`audit_check` soát dòng `B13/B14 llm_layer_disabled` (đường fail-closed khi estimator lỗi) như điểm 4 — nợ ca (b) của gói tuần 8 (D-67).

Dòng mẫu sinh từ code THẬT (`test_d67_hybrid_guarded_graph._graph`: hybrid_guarded, EVAL_MODE, luật R20 allow khớp, LLM mất kết nối; dòng
R3B từ node B12 vận hành) — không dựng tay. Ba hình dạng hợp lệ:
- VẬN HÀNH (D-104 R3B): `detail.runtime_gate=no_rule_fail_closed`, `decided_by=rule`, E5, `detail.route=ESCALATE_L2`, không `estimator_error`;
- R3A: `detail.route=HITL`, KHÔNG `exit_code` — L1 xem;
- CŨ (trước R3A, còn trong DB): `exit_code=E5`, `detail.route=ESCALATE_L2` — dựng từ dòng mới bằng đúng hai trường đó (`_old`).
Đủ → []; thiếu từng trường bắt buộc / khoá `detail.all_matched` → báo đúng trường đó; sai giá trị → báo đúng trường đó; NULL
`policy_decision`/`matched_rule_id`/`raw_prob`/`p_method` và vắng `detail.strategy` hợp lệ CHỈ ở dòng này; dòng `risk_decided` không bị
nới (đối chứng).
"""

import copy
from typing import Any

import pytest
import pytest_asyncio
from app.audit.check import (
    LLM_DOWN_KEY,
    NO_RULE_GATE,
    POINT4_KEY,
    Missing,
    required,
)
from app.graph.nodes import b12_assess
from app.llm.providers.scripted import Unavailable
from tests.unit.test_audit_check import P4, _with
from tests.unit.test_audit_check import T as T_OLD
from tests.unit.test_b12_assess import _action, _node, _state
from tests.unit.test_d67_hybrid_guarded_graph import TRONG_GIO, _always, _graph

T = "t1"
REQUIRED = ("decided_by", "risk_level", "reason", "exit_code", "detail.route", "detail.policy_sha256", "detail.estimator_error")
VALUES = {"decided_by": "rule", "exit_code": "E9", "detail.route": "AUTO"}  # sai giá trị → báo đúng trường
NEW_REQUIRED = ("decided_by", "risk_level", "reason", "detail.policy_sha256", "detail.estimator_error")  # `detail.route`: ca riêng


@pytest_asyncio.fixture
async def rows() -> list[dict[str, Any]]:
    h, _, _ = await _graph(TRONG_GIO, _always(Unavailable()))
    return [{"log_id": i + 1, **copy.deepcopy(r)} for i, r in enumerate(r for r in h.audit.rows if r["ticket_id"] == T)]


def _down(rows: list[dict[str, Any]]) -> dict[str, Any]:
    [row] = [r for r in rows if (r["step"], r["event"]) == LLM_DOWN_KEY]
    return row


def _set(row: dict[str, Any], field: str, value: Any) -> dict[str, Any]:
    out = copy.deepcopy(row)
    if field.startswith("detail."):
        if value is _DROP:
            del out["detail"][field.removeprefix("detail.")]
        else:
            out["detail"][field.removeprefix("detail.")] = value
    else:
        out[field] = None if value is _DROP else value
    return out


_DROP = object()


def _old(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Dòng lịch sử (trước R3A): cùng dòng, `exit_code=E5` và `detail.route=ESCALATE_L2`."""
    return _set(_set(_down(rows), "exit_code", "E5"), "detail.route", "ESCALATE_L2")


def test_keys() -> None:
    assert LLM_DOWN_KEY == ("B13/B14", "llm_layer_disabled")
    assert POINT4_KEY == ("B13/B14", "risk_decided")  # không đổi


# ---- dòng VẬN HÀNH (D-104 R3B): không luật nào khớp → B12 dừng, không gọi estimator ------------------------------------------------

GATE_REQUIRED = tuple(f for f in REQUIRED if f != "detail.estimator_error")


async def _gate() -> dict[str, Any]:
    _, h, _ = await _node(_state(intended_action=_action(owner=False)))
    [row] = h.audit.of(T, LLM_DOWN_KEY[1])
    return {"log_id": 21, **copy.deepcopy(row)}


def test_runtime_gate_constant_matches_node() -> None:
    assert NO_RULE_GATE == b12_assess.NO_RULE_GATE


@pytest.mark.asyncio
async def test_runtime_gate_row_is_complete() -> None:
    row = await _gate()
    assert (row["step"], row["event"]) == LLM_DOWN_KEY and "estimator_error" not in row["detail"]
    assert required(T, [row], final_state=None) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("field", [*GATE_REQUIRED, "detail.all_matched"])
async def test_runtime_gate_row_missing_field_is_reported(field: str) -> None:
    assert required(T, [_set(await _gate(), field, _DROP)], final_state=None) == [Missing(T, 4, 21, (field,))]


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value"), [("decided_by", "llm"), ("exit_code", "E9"), ("detail.route", "HITL"), ("detail.route", "AUTO")])
async def test_runtime_gate_row_wrong_value_is_reported(field: str, value: str) -> None:
    assert required(T, [_set(await _gate(), field, value)], final_state=None) == [Missing(T, 4, 21, (field,))]


@pytest.mark.asyncio
async def test_unknown_gate_does_not_excuse_missing_estimator_error() -> None:
    """Chỉ đúng nhãn cổng mới được miễn `estimator_error` — nhãn lạ rơi về dòng cũ (đòi `decided_by=llm` + `estimator_error`)."""
    row = _set(await _gate(), "detail.runtime_gate", "la")
    assert required(T, [row], final_state=None) == [Missing(T, 4, 21, ("decided_by", "detail.estimator_error"))]


# ---- dòng R3A (EVAL_MODE) --------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_real_row_complete_and_whole_ticket_ok(rows: list[dict[str, Any]]) -> None:
    row = _down(rows)
    assert (row["decided_by"], row.get("exit_code"), row["detail"]["route"]) == ("llm", None, "HITL")
    assert (row.get("policy_decision"), row.get("matched_rule_id"), row.get("raw_prob"), row.get("p_method")) == (None,) * 4
    assert required(T, [row], final_state=None) == []
    assert required(T, rows, final_state=None) == []  # cả ticket — đang chờ duyệt, chưa có điểm 8


@pytest.mark.asyncio
@pytest.mark.parametrize("field", NEW_REQUIRED)
async def test_new_row_missing_field_is_reported(rows: list[dict[str, Any]], field: str) -> None:
    row = _down(rows)
    assert required(T, [_set(row, field, _DROP)], final_state=None) == [Missing(T, 4, row["log_id"], (field,))]


@pytest.mark.asyncio
async def test_new_row_wrong_values_are_reported(rows: list[dict[str, Any]]) -> None:
    """Có mã thoát (= đã chuyển L2) hoặc không do LLM → sai; mất `detail.route` → rơi về hình dạng cũ nên thiếu cả `exit_code`."""
    row = _down(rows)
    log_id = row["log_id"]
    assert required(T, [_set(row, "exit_code", "E5")], final_state=None) == [Missing(T, 4, log_id, ("exit_code",))]
    assert required(T, [_set(row, "decided_by", "rule")], final_state=None) == [Missing(T, 4, log_id, ("decided_by",))]
    assert required(T, [_set(row, "detail.route", _DROP)], final_state=None) == [
        Missing(T, 4, log_id, ("exit_code", "detail.route"))]
    assert required(T, [_set(row, "detail.all_matched", _DROP)], final_state=None) == [
        Missing(T, 4, log_id, ("detail.all_matched",))]


# ---- dòng CŨ (lịch sử) — soát y như trước ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_old_row_still_complete(rows: list[dict[str, Any]]) -> None:
    assert required(T, [_old(rows)], final_state=None) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("field", REQUIRED)
async def test_each_required_field_missing_is_reported(rows: list[dict[str, Any]], field: str) -> None:
    row = _old(rows)
    assert required(T, [_set(row, field, _DROP)], final_state=None) == [Missing(T, 4, row["log_id"], (field,))]


@pytest.mark.asyncio
async def test_all_matched_key_required(rows: list[dict[str, Any]]) -> None:
    row = _old(rows)
    assert required(T, [_set(row, "detail.all_matched", _DROP)], final_state=None) == [
        Missing(T, 4, row["log_id"], ("detail.all_matched",))]
    assert required(T, [_set(row, "detail.all_matched", [])], final_state=None) == []  # rỗng vẫn hợp lệ (khoá có)


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value"), list(VALUES.items()))
async def test_wrong_value_on_fail_closed_fields_is_reported(rows: list[dict[str, Any]], field: str, value: str) -> None:
    row = _old(rows)
    assert required(T, [_set(row, field, value)], final_state=None) == [Missing(T, 4, row["log_id"], (field,))]


@pytest.mark.asyncio
async def test_all_missing_in_contract_order(rows: list[dict[str, Any]]) -> None:
    row = _old(rows)
    for field in (*REQUIRED, "detail.all_matched"):
        row = _set(row, field, _DROP)
    assert required(T, [row], final_state=None) == [Missing(T, 4, row["log_id"], (*REQUIRED, "detail.all_matched"))]


@pytest.mark.asyncio
async def test_strategy_not_required_and_nullables_ok(rows: list[dict[str, Any]]) -> None:
    """Dòng vận hành trước D-67 không có `detail.strategy` → vẫn đạt; NULL rule/xác suất hợp lệ chỉ ở dòng này."""
    row = _set(_old(rows), "detail.strategy", _DROP)
    assert required(T, [row], final_state=None) == []


def test_risk_decided_not_loosened() -> None:
    """Đối chứng: dòng `risk_decided` luật mà `policy_decision` NULL vẫn bị báo thiếu như trước (nhánh mới không chạm `_point4_need`)."""
    row = _with(P4, "policy_decision", None)
    assert required(T_OLD, [row], final_state=None) == [Missing(T_OLD, 4, row["log_id"], ("policy_decision",))]
