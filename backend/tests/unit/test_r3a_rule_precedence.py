"""D-104 R3A (M5 rework) — thứ tự ưu tiên luật và hai kết thúc tách nhau: luật cấm (`S_REJECTED`) và L2 điều tra kỹ thuật (E5 `technical_l2`).

- D01: `deny > approval_required > technical_l2 > allow`, không phụ thuộc thứ tự luật trong file.
- D04: `technical_l2` đi trọn graph thật (B1 → B12 → B20): một escalation, `is_deny_case=False`, ghi chú không có cảnh báo cấm; `deny` chạy lại
  không gửi tin lần 2.
Luật ở đây là GIẢ (R81–R84) — `config/policy.json` chưa có luật `technical_l2` nào (R3A chỉ mở đường, luật thật chờ nhóm soạn).
Phần khác: B12 `test_b12_assess.py`, B17 `test_b17_llm_auto.py`, `decide_runtime` `test_risk_strategy.py`, đóng ca `test_escalation_close.py`.
"""

from itertools import permutations
from typing import Any, get_args

import pytest
from app.core.clock import FakeClock
from app.domain.policy import DECISION_RANK, Decision, Rule, strictest
from app.domain.states import S_ESCALATED, S_REJECTED
from app.graph.nodes import b12_assess
from app.risk.models import RiskContext, RuleVerdict
from app.risk.policy_engine import evaluate_rules
from app.settings import get_escalation_templates, get_policy
from tests.fakes.graph import GraphHarness
from tests.fakes.llm import make_gateway
from tests.unit.test_b12_assess import IN_HOURS, _action, _requester, _run, _state
from tests.unit.test_b15_prepare_approval import _graph

ORDER = ("deny", "approval_required", "technical_l2", "allow")  # D-104 D01, chặt → lỏng
IDS = {"deny": "R81", "approval_required": "R82", "technical_l2": "R83", "allow": "R84"}


def _rule(decision: str, *, registered: bool = True) -> Rule:
    return Rule.model_validate({
        "id": IDS[decision], "type": decision, "intent": "vpn", "action": "renew_vpn_cert", "description": f"luật giả {decision}",
        "conditions": {"all": [{"fact": "action.facts.device_registered", "op": "is_true" if registered else "is_false"}]},
    })  # fmt: skip


def _evaluate(rules: list[Rule]) -> RuleVerdict:
    action = _action()
    ctx = RiskContext(requester=_requester(), facts=dict(action.facts), now=IN_HOURS, within_business_hours=True, target_is_other=False)
    return evaluate_rules(rules, action, ctx, intents={"renew_vpn_cert": "vpn"})


def test_rank_covers_every_decision_in_d104_order() -> None:
    assert set(DECISION_RANK) == set(get_args(Decision.__value__)) == set(ORDER)
    assert sorted(ORDER, key=lambda d: -DECISION_RANK[d]) == list(ORDER)
    assert len(set(DECISION_RANK.values())) == len(ORDER)  # không hoà


@pytest.mark.parametrize("size", [1, 2, 3, 4])
def test_strictest_wins_whatever_the_file_order(size: int) -> None:
    """Mọi tổ hợp 1–4 loại luật cùng khớp, mọi thứ tự trong file → loại chặt nhất thắng; `all_matched` giữ thứ tự file."""
    for chosen in permutations(ORDER, size):
        rules = [_rule(d) for d in chosen]
        want = next(d for d in ORDER if d in chosen)
        best = strictest(rules)
        assert best is not None and best.type == want, chosen
        v = _evaluate(rules)
        assert (v.matched, v.decision, v.rule_id) == (True, want, IDS[want]), chosen
        assert v.all_matched == [IDS[d] for d in chosen]


@pytest.mark.parametrize("decision", ["deny", "approval_required", "technical_l2"])
def test_unmatched_stricter_rule_does_not_win(decision: str) -> None:
    """Đối chứng: luật chặt hơn mà điều kiện SAI thì không tham gia."""
    v = _evaluate([_rule(decision, registered=False), _rule("allow")])
    assert (v.decision, v.all_matched) == ("allow", ["R84"])


def test_real_policy_has_no_technical_l2_rule_yet() -> None:
    """R3A không thêm luật vào `config/policy.json`; thêm luật đầu tiên là đổi hành vi agent → test này đỏ để người thêm chạy lại thử."""
    assert {r.type for r in get_policy().rules} == {"allow", "approval_required", "deny"}


# ---- đi trọn graph -------------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_technical_l2_whole_graph_one_escalation_not_a_deny_case(monkeypatch: pytest.MonkeyPatch) -> None:
    verdict = RuleVerdict(matched=True, decision="technical_l2", rule_id="R83", all_matched=["R83", "R19", "R20"],
                          description="Cần tìm nguyên nhân")  # fmt: skip
    monkeypatch.setattr(b12_assess, "evaluate", lambda action, ctx: verdict)
    h, v = await _graph("nv003", "gia hạn VPN cho máy LAP-0501")
    assert (v["status"], v["exit_code"], v["escalation_reason_detail"]) == (S_ESCALATED, "E5", "technical_l2"), h.audit.events("t1")
    [esc] = h.escalations.of("t1")
    assert (esc["exit_code"], esc["reason_detail"], esc["is_deny_case"]) == ("E5", "technical_l2", False)
    templates = get_escalation_templates()
    assert templates.deny_warning not in esc["handoff_note"]["next_for_l2"]
    assert [t for tid, t, _ in h.notifier.sent if tid == "t1"] == [templates.of("E5").user_message_by_reason["technical_l2"]]
    assert h.approvals.count("t1") == 0 and h.executor.calls["t1"] == 0
    assert not [e for e in h.audit.events("t1") if e[0] in ("B15", "B17")]


@pytest.mark.asyncio
async def test_deny_rerun_sends_one_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """Process chết sau khi B12 đã gửi tin, trước khi checkpoint ghi → chạy lại cùng lượt: vẫn đúng 1 tin, 1 dòng audit, cùng kết quả."""
    verdict = RuleVerdict(matched=True, decision="deny", rule_id="R12", all_matched=["R12"], description="Cấm")
    monkeypatch.setattr(b12_assess, "evaluate", lambda action, ctx: verdict)
    h = GraphHarness(clock=FakeClock(IN_HOURS), llm=make_gateway({}).client)
    node = b12_assess.make(h.deps())
    state: dict[str, Any] = _state()
    with _run(h):
        first = await node(state)
        second = await node(state)
    assert first["status"] == second["status"] == S_REJECTED
    assert first["conversation"] == second["conversation"]
    assert len(h.notifier.sent) == 1 and h.effects.count("t1", "notify_user") == 1
    assert len(h.audit.of("t1", "risk_decided")) == 1
