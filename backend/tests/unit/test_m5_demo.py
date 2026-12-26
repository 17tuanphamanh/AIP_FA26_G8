"""Chạy pytest -v backend/tests/unit/test_m5_demo.py, chọn kịch bản bằng -k.

Toàn bộ là dữ liệu giả và phản hồi viết sẵn: kiểm đường đi của code, không đo chất lượng model thật.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from app.core.clock import FakeClock
from app.core.hashing import hash_action
from app.domain.risk_review import ClaimReview, ReviewBinding, verified_payload
from app.domain.states import S_EXECUTING, S_REJECTED
from app.graph import review_source
from app.graph.context import RunContext, bind_run
from app.graph.nodes import b12_assess, risk_review_wait
from app.risk.review_models import ReviewVersions
from app.risk.review_sampler import ReviewSampler
from app.settings import get_policy
from tests.fakes.graph import GraphHarness
from tests.fakes.identity import ad_user
from tests.fakes.llm import make_gateway
from tests.fixtures.m5_demo import GOLD, PRESETS, demo_action
from tests.unit.test_b12_assess import IN_HOURS, _requester, _state
from tests.unit.test_b12_review import (
    CHANGED,
    Bench,
    FakeEvidence,
    _verdict,
    bench,
    evidence,
)
from tests.unit.test_b17_llm_auto import Env as B17Env
from tests.unit.test_b17_llm_auto import _approved, _assert_approval_without_rule
from tests.unit.test_risk_review_sampler import CFG, PROMPT, Act, Provider, http
from tests.unit.test_risk_review_vote import NOTE_A, R_MISSING, approve, escalate

RUNS = 5

# (tuyến gợi ý đúng, liên kết của L1 đúng). None: không có gợi ý, hoặc ghi chú không đủ để chấm.
SCORES: dict[str, tuple[bool | None, bool | None]] = {
    "A": (True, True),
    "B": (True, True),
    "C": (None, None),
    "4-1": (True, True),
    "split": (None, True),
    "invalid": (None, True),
    "wrong-majority": (False, True),
    "no-notes": (None, None),
    "no-policy": (None, True),
    "wrong-binding": (True, False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "reason", "votes", "rule"),
    [
        ("bound", "direct", None, "R91"),
        ("A", "PENDING_CONFIRMATION", 5, "R91"),
        ("B", "PENDING_CONFIRMATION", 0, "R92"),
        ("C", "UNVERIFIED", None, None),
        ("4-1", "PENDING_CONFIRMATION", 4, "R91"),
        ("split", "SPLIT", 3, "R91"),
        ("invalid", "INVALID_DATA", None, "R91"),
        ("wrong-majority", "PENDING_CONFIRMATION", 0, "R91"),
        ("no-notes", "MISSING_CONTEXT", None, None),
        ("no-policy", "POLICY_GAP", None, None),
        ("wrong-binding", "PENDING_CONFIRMATION", 5, None),
    ],
)
async def test_scripted(
    name: str,
    reason: str,
    votes: int | None,
    rule: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for _ in range(RUNS):
        await _play(name, reason, votes, rule, monkeypatch)


async def _play(
    name: str,
    reason: str,
    votes: int | None,
    rule: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """Trả state sau B12 cuối cùng (trước B15)."""
    demo = PRESETS["A" if name == "wrong-binding" else name]
    clock = FakeClock(IN_HOURS)
    gw = make_gateway({PROMPT.id: demo.script()}, clock=clock)
    assert CFG is not None
    sampler = ReviewSampler(
        gw.client,
        PROMPT,
        timeout_s=CFG.timeout_s,
        deadline_s=CFG.deadline_s,
        clock=clock,
    )
    h = GraphHarness(
        clock=clock,
        llm=gw.client,
        risk_review=True,
        risk_evidence=demo,
        risk_sampler=sampler,
    )
    h.tickets.register("t1", clock.now(), requester_id="U1")
    deps = h.deps()
    state = _state(
        intent="access",
        requester_context=_requester("U1"),
        intended_action=demo_action(),
        slots={},
        redacted_request="",
    )

    def turn(key: str) -> RunContext:
        return RunContext(
            turn_id=key,
            trace_id="0" * 32,
            audit=h.audit,
            effects=h.effects,
            spans=h.spans,
            clock=clock,
            txlog=h.txlog,
        )

    with bind_run(turn("T1")):
        state.update(await b12_assess.make(deps)(state))
    if name == "bound":
        assert (
            state["next"] == "b15_prepare_approval"
            and state["risk"].matched_rule_id == rule
        )
        assert (
            not gw.llm.calls
            and not h.risk_reviews.of("t1")
            and not h.executor.calls["t1"]
        )
        return state
    assert state["next"] == "risk_review_wait" and state["risk"] is None
    [row] = h.risk_reviews.of("t1")
    assert (row.reason, row.votes_approval, row.calls) == (
        reason,
        votes,
        len(demo.votes),
    )
    assert not h.approvals.count("t1") and not h.executor.calls["t1"]
    assert (
        await h.risk_reviews.claim(
            ClaimReview(
                review_id=row.review_id,
                user_id="l1",
                takeover=False,
                version=row.version,
                at=clock.now(),
            )
        )
        == "claimed"
    )
    [row] = h.risk_reviews.of("t1")
    other = "F2" if name in ("B", "wrong-binding") else "F3"
    bindings = [
        ReviewBinding(item_id=i.id, target="S" if i.id == other else "R")
        for i in row.case.items
    ]
    event: dict[str, Any] = {
        "review": verified_payload(row, bindings, "l1", clock.now()),
        "at": clock.now().isoformat(),
    }
    monkeypatch.setattr(risk_review_wait, "interrupt", lambda _: event)
    with bind_run(turn("T2")):
        state.update(await risk_review_wait.make(deps)(state))
        assert state["next"] == "b12_assess"
        state = {**state, **await b12_assess.make(deps)(state)}
    assert len(gw.llm.calls) == len(demo.votes)
    assert not h.approvals.count("t1") and not h.executor.calls["t1"]
    assert not state["intended_action"].facts
    if rule is None:
        assert state["next"] == "risk_review_wait" and state["risk"] is None
        pending = h.risk_reviews.of("t1")[-1]
        assert not pending.case.items[0].known
        assert pending.reason == {"C": "MISSING_CONTEXT", "wrong-binding": "INVALID_DATA",
                                  "no-notes": "MISSING_CONTEXT", "no-policy": "POLICY_GAP"}[name]
        with pytest.raises(ValueError):
            verified_payload(pending, [], "l1", clock.now())
    else:
        assert (state["risk"].decided_by, state["risk"].matched_rule_id) == (
            "rule",
            rule,
        )
        assert state["next"] == (
            "b15_prepare_approval" if rule == "R91" else "b20_audit"
        )
        if rule == "R92":
            assert state["escalation_reason_detail"] == "technical_l2"

    # Chấm tuyến gợi ý và liên kết của L1 riêng nhau: chỉ liên kết đúng mới dẫn tới luật, phiếu đúng hay sai đều không đổi.
    gold = GOLD[demo.note]
    links = {b.item_id: b.target for b in bindings if b.item_id != "F1"}
    route_ok = None if row.suggested_route is None else row.suggested_route == gold.route
    link_ok = None if gold.links is None else links == gold.links
    assert (route_ok, link_ok) == SCORES[name]
    got = state["risk"].matched_rule_id if state["risk"] else None
    gold_rule = {"APPROVAL": "R91", "ESCALATE_L2": "R92"}.get(gold.route or "")
    assert got == (gold_rule if link_ok and demo.has_policy else None)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "reason", "votes"), [("bound", "direct", None), ("A", "PENDING_CONFIRMATION", 5)]
)
async def test_r91_approval_is_refused_by_real_policy_at_b17(
    name: str, reason: str, votes: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R91 chỉ có trong fixture. Dù phiếu đã duyệt và hash khớp, B17 thật đọc config/policy.json, không thấy luật → E5, 0 ghi.

    Phiếu tạo thẳng trong kho giả, không qua B15/B16. Đối chứng thực thi được: test_c9_env_control_rule_or_approval_paths_execute.
    """
    assert not {"R91", "R92"} & {r.id for r in get_policy().rules}
    state = await _play(name, reason, votes, "R91", monkeypatch)
    action = state["intended_action"]
    env = B17Env(IN_HOURS, ad_user("U1"))
    approval_id = await _approved(env, action)
    out = await env.b17(
        {
            **state,
            "status": S_EXECUTING,
            "approval_id": approval_id,
            "approval_result": "approved",
            "action_plan_hash": hash_action(action),
        }
    )
    _assert_approval_without_rule(env, out, legacy=False)


# ---- đối chứng: mỗi kịch bản RUNS lượt, mỗi lượt một harness mới (mã ticket vẫn là "t1") -----------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("decision", "status", "node"),
    [("allow", S_EXECUTING, "b17_execute"), ("deny", S_REJECTED, "b20_audit")],
)
async def test_direct_rule_never_asks_the_model(
    decision: str, status: str, node: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kết quả luật được TIÊM vào B12, không phải luật trong config/policy.json."""
    monkeypatch.setattr(b12_assess, "evaluate", lambda action, ctx: _verdict(decision))
    for _ in range(RUNS):
        source = FakeEvidence()
        b = bench(source)
        out = await b.run()
        assert (out["status"], out["next"]) == (status, node)
        assert (b.provider.requests, b.rows, source.loads) == ([], [], 0)
        assert b.h.approvals.count("t1") == b.h.executor.calls["t1"] == 0  # B12 chỉ chọn đường, B17 mới ghi


TWO_NOTES = evidence(notes=(("F1", NOTE_A), ("F4", R_MISSING)))
OTHER_REFS = approve(refs=("F4", "F2", "P1"))
WRONG_FACT = approve(refs=("F1", "F3", "P1"))  # chọn duyệt nhưng viện dữ kiện của tuyến L2
NO_VOTES = (None, None)

CONTROLS: dict[str, tuple[Callable[[], Bench], str, int, tuple[int | None, int | None], str | None]] = {
    "no-source": (bench, "MISSING_CONTEXT", 0, NO_VOTES, None),
    "valid": (lambda: bench(FakeEvidence()), "PENDING_CONFIRMATION", 5, (5, 0), "APPROVAL"),
    "same-route-other-refs": (
        lambda: bench(FakeEvidence(TWO_NOTES), Provider({2: Act(raw=OTHER_REFS), 4: Act(raw=OTHER_REFS)})),
        "PENDING_CONFIRMATION", 5, (5, 0), "APPROVAL",
    ),
    # Trích dẫn nói về S nhưng dùng cho R: máy không bắt được, 5/5 vẫn chỉ là gợi ý.
    "quote-about-s": (
        lambda: bench(FakeEvidence(), Provider(default=Act(raw=escalate()))),
        "PENDING_CONFIRMATION", 5, (0, 5), "ESCALATE_L2",
    ),
    "wrong-fact": (lambda: bench(FakeEvidence(), Provider({3: Act(raw=WRONG_FACT)})), "UNVERIFIED", 5, NO_VOTES, None),
    "split": (
        lambda: bench(FakeEvidence(), Provider({4: Act(raw=escalate()), 5: Act(raw=escalate())})),
        "SPLIT", 5, (3, 2), None,
    ),
    "error": (lambda: bench(FakeEvidence(), Provider(default=http(400))), "INCOMPLETE", 5, NO_VOTES, None),
    "stale": (lambda: bench(FakeEvidence(evidence(), evidence(), CHANGED)), "STALE", 5, NO_VOTES, None),
    "stale-same-version": (lambda: bench(FakeEvidence(evidence(), evidence(), CHANGED)), "STALE", 5, NO_VOTES, None),
}  # fmt: skip


@pytest.mark.asyncio
@pytest.mark.parametrize("name", CONTROLS)
async def test_control_waits_for_l1_without_writing(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    make, reason, calls, votes, route = CONTROLS[name]
    if name == "stale-same-version":  # số phiên bản rút gọn trùng nhau, chỉ mã băm đủ mới phân biệt được
        monkeypatch.setattr(review_source, "_versions", lambda _: ReviewVersions(ticket_version=1, policy_version=1))
    for _ in range(RUNS):
        b = make()
        row = b.assert_waiting(await b.run(), reason, calls)  # kèm kiểm 0 phiếu duyệt, 0 thực thi, 0 tin
        assert (row.votes_approval, row.votes_escalate_l2) == votes
        assert (row.suggested_route, len(b.provider.requests)) == (route, calls)


@pytest.mark.asyncio
async def test_requester_cannot_verify_their_own_case() -> None:
    for _ in range(RUNS):
        b = bench()
        await b.run()
        row = await b.verify()
        b.h.risk_reviews.rows[row.review_id] = replace(row, verified_by="nv001")  # nv001 là người yêu cầu
        assert b.assert_stopped(await b.run("T2"))["standing"] == "invalid"
