"""B17 [3c] sau khi chờ L1 xác minh (B2, 26/12): trước khi thực thi phải đọc lại dữ kiện luật dùng, kể cả ca luật `allow`.

Dấu "đã chờ L1" = khoá `risk_review_id` hoặc `risk_review_version` CÓ MẶT trong state. Không thể xác minh nếu thiếu ID hợp lệ. Không đổi → chạy theo luật; đổi hoặc không
xác nhận được → E5 `recheck_failed`; tool lỗi → E2. Ca AUTO thường không đọc lại.

Khuôn: `test_b17_execute.Env`. Đọc lại đi qua registry đọc THẬT tới `SeedVpn`; số lần đọc và ghi đếm ở nơi nhận. Trước bản sửa, các ca
đổi / lỗi / thiếu dưới đây vẫn ghi 1 lần (`fact_recheck_calls` chỉ chạy khi qua duyệt).
"""

from collections.abc import Callable
from typing import Any

import pytest
from app.domain.action import build_action
from app.domain.risk_review import ClaimReview, ReviewBinding, verified_payload
from app.domain.states import S_CONFIRMING, S_ESCALATED
from app.domain.ticket_state import TicketState
from app.graph.nodes import b12_assess, b17_execute, risk_review_wait
from app.risk.models import RuleVerdict
from app.settings import get_action_metadata
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from tests.fakes.vpn import SeedVpn
from tests.unit.test_b12_review import FakeEvidence, bench
from tests.unit.test_b17_execute import (
    AFTER_HOURS,
    IN_HOURS,
    Env,
    _action,
    _approved_state,
    _requester,
    _state,
)

pytestmark = pytest.mark.asyncio

DEVICE = "LAP-0342"
READ_ONCE = {"check_device_registered": 1, "check_vpn_cert_expiry": 1}


def _vpn(env: Env) -> SeedVpn:
    assert env.h.vpn is not None
    return env.h.vpn


def _reviewed(marker: str | None = "7", **over: Any) -> dict[str, Any]:
    """State như sau `b12_assess._wait_for_l1` rồi luật `allow` (R20). Kho hồ sơ của harness trống: B17 không cần dòng nào."""
    return _state(**{"risk_review_id": marker, "risk_review_version": None, **over})


def _assert_executed(env: Env, out: dict[str, Any]) -> None:
    assert (out["status"], out["next"]) == (S_CONFIRMING, "confirm_wait"), env.h.audit.events("t1")
    assert env.writes.calls == {"renew_vpn_cert": 1}


def _assert_stopped(env: Env, out: dict[str, Any], code: str = "E5", reason: str = "recheck_failed") -> dict[str, Any]:
    assert (out["status"], out["exit_code"], out["escalation_reason_detail"]) == (S_ESCALATED, code, reason)
    assert env.writes_total() == 0 and env.txlog.rows == []
    detail = env.detail(reason)
    assert detail["write_calls"] == 0
    return detail


# ---- đọc lại: không đổi / đổi ------------------------------------------------------------------------------------------


async def test_unchanged_facts_are_reread_then_executed() -> None:
    env = Env(IN_HOURS)
    _assert_executed(env, await env.node(_reviewed()))
    assert dict(_vpn(env).calls) == READ_ONCE


def _unregister(vpn: SeedVpn) -> None:
    vpn.devices[DEVICE]["registered"] = False


def _reassign(vpn: SeedVpn) -> None:
    vpn.devices[DEVICE]["owner_id"] = "nv002"


def _remove(vpn: SeedVpn) -> None:
    del vpn.devices[DEVICE]


def _revoke(vpn: SeedVpn) -> None:
    for cert in vpn.certs:
        if cert["device_id"] == DEVICE:
            cert["revoked"] = True


@pytest.mark.parametrize(("change", "fields"), [
    pytest.param(_unregister, ["device_registered"], id="go-dang-ky"),
    pytest.param(_reassign, ["device_owner_is_requester"], id="doi-chu"),
    pytest.param(_remove, ["device_owner_is_requester", "device_registered"], id="may-khong-con"),
    pytest.param(_revoke, ["cert_status"], id="thu-hoi-chung-chi"),
])  # fmt: skip
async def test_changed_fact_stops_before_any_write(change: Callable[[SeedVpn], None], fields: list[str]) -> None:
    env = Env(IN_HOURS)
    change(_vpn(env))
    detail = _assert_stopped(env, await env.node(_reviewed()))
    assert (detail["recheck"], detail["fields"], detail["post_review"]) == ("facts_changed", fields, True)


async def test_snapshot_without_a_watched_fact_stops() -> None:
    """Thiếu cert_status trong bản chụp phải chặn; R20 mới chặn ngay tại kiểm lại luật."""
    env = Env(IN_HOURS)
    action = _action()
    partial = action.model_copy(update={"facts": {k: v for k, v in action.facts.items() if k != "cert_status"}})
    detail = _assert_stopped(env, await env.node(_reviewed(intended_action=partial)))
    assert detail["recheck"] == "not_approved"  # Fail-closed trước khi có thể cập nhật/thực thi.


# ---- không đọc được / không xác nhận được --------------------------------------------------------------------------------


@pytest.mark.parametrize("tool", sorted(READ_ONCE))
async def test_read_error_is_e2_without_write(tool: str) -> None:
    env = Env(IN_HOURS)
    _vpn(env).fail(tool)
    detail = _assert_stopped(env, await env.node(_reviewed()), "E2", "tool_system_error")
    assert (detail["stage"], detail["tools"]) == ("recheck_facts", [tool])


@pytest.mark.parametrize("over", [
    pytest.param({"slots": {"action": "renew_vpn_cert"}}, id="thieu-ma-may"),
    pytest.param({"intent": "khong-co-bo-chan-doan"}, id="intent-khong-doc-lai-duoc"),
])  # fmt: skip
async def test_no_reread_path_stops(over: dict[str, Any]) -> None:
    env = Env(IN_HOURS)
    detail = _assert_stopped(env, await env.node(_reviewed(**over)))
    assert (detail["recheck"], detail["post_review"]) == ("facts_unverified", True)
    assert dict(_vpn(env).calls) == {}


async def test_ctx_only_rule_runs_when_reread_confirms_and_stops_when_it_cannot(monkeypatch: pytest.MonkeyPatch) -> None:
    """R16 chỉ xét `ctx`: đọc lại xác nhận được thì chạy; đọc lại không ra fact nào luật dùng → chặn, không suy từ việc luật khớp."""
    action = _action("check_vpn_status")
    env = Env(IN_HOURS)
    assert (await env.node(_reviewed(intended_action=action, slots={"action": "check_vpn_status", "device_id": DEVICE})))["status"] == S_CONFIRMING
    assert dict(_vpn(env).calls) == READ_ONCE

    monkeypatch.setattr(b17_execute, "fresh_facts", lambda state, results, rid: {})
    env = Env(IN_HOURS)
    detail = _assert_stopped(env, await env.node(_reviewed(intended_action=action, slots={"action": "check_vpn_status", "device_id": DEVICE})))
    assert detail["recheck"] == "facts_unverified"


async def test_watched_fact_outside_the_reread_set_stops_only_after_review(monkeypatch: pytest.MonkeyPatch) -> None:
    """VPN không đọc lại fact theo NGƯỜI. Nếu policy dùng một fact như vậy: sau khi chờ L1 → chặn; ca chỉ qua duyệt giữ hành vi cũ."""
    real = b17_execute.watched_action_facts()
    monkeypatch.setattr(b17_execute, "watched_action_facts", lambda: real | {"last_connection_ok"})
    env = Env(IN_HOURS)
    detail = _assert_stopped(env, await env.node(_reviewed()))
    assert detail["fields"] == ["last_connection_ok"]

    env, action = Env(AFTER_HOURS), _action()
    _assert_executed(env, await env.node(_approved_state(action, await env.approval(action, decide="approved"))))


# ---- ranh giới: ca thường, checkpoint cũ, duyệt, luật cấm, chạy lại -----------------------------------------------------------


async def test_fresh_auto_and_old_checkpoint_do_not_reread() -> None:
    """Không có khoá (ca AUTO thường, checkpoint trước R2) → không đọc lại, dù hệ thống đích vừa đổi: giữ nguyên hành vi N1."""
    env = Env(IN_HOURS)
    _unregister(_vpn(env))
    state = _state()
    assert "risk_review_id" not in state
    _assert_executed(env, await env.node(state))
    assert dict(_vpn(env).calls) == {}


@pytest.mark.parametrize(("update", "seen"), [
    pytest.param({}, False, id="chua-tung-cho"),
    pytest.param({"risk_review_id": None}, True, id="cho-thu-cong"),
    pytest.param({"risk_review_id": "7"}, True, id="co-ho-so"),
    pytest.param({"risk_review_version": None}, True, id="thieu-id"),
])  # fmt: skip
async def test_marker_survives_a_checkpoint(update: dict[str, Any], seen: bool) -> None:
    """Quy ước "khoá có mặt" phải đúng với state LangGraph đọc lại từ checkpoint, không chỉ với dict dựng tay."""
    got: list[bool] = []

    async def before(state: TicketState) -> dict[str, Any]:
        return {"turn_id": "T1", **update}

    async def after(state: TicketState) -> dict[str, Any]:
        got.append(b17_execute.waited_for_review(state))
        return {"turn_id": "T2"}

    graph: Any = StateGraph(TicketState)
    graph.add_node("before", before)
    graph.add_node("after", after)
    graph.add_edge(START, "before")
    graph.add_edge("before", "after")
    graph.add_edge("after", END)
    app = graph.compile(checkpointer=InMemorySaver(), interrupt_before=["after"])
    cfg = {"configurable": {"thread_id": "t1"}}
    await app.ainvoke({"ticket_id": "t1"}, cfg)
    assert got == []
    await app.ainvoke(None, cfg)
    assert got == [seen]



@pytest.mark.parametrize("marker", [
    pytest.param({"risk_review_id": None}, id="cho-thu-cong"),
    pytest.param({"risk_review_version": "x"}, id="chi-co-version"),
    pytest.param({"risk_review_id": ""}, id="id-rong"),
    pytest.param({"risk_review_id": "bad"}, id="id-hong"),
    pytest.param({"risk_review_id": "0"}, id="id-khong-duong"),
    pytest.param({"risk_review_id": 7}, id="id-sai-kieu"),
])  # fmt: skip
async def test_review_marker_without_valid_id_stops_even_with_unchanged_facts(marker: dict[str, Any]) -> None:
    """No-row không thể resume từ risk_review_wait; checkpoint hỏng tuyệt đối không thực thi ngay cả khi dữ kiện đích còn giống."""
    env = Env(IN_HOURS)
    detail = _assert_stopped(env, await env.node(_state(**marker)))
    assert (detail["recheck"], detail["post_review"]) == ("facts_unverified", True)
    assert dict(_vpn(env).calls) == {}


async def test_approval_after_review_rereads_and_still_needs_a_reread_path() -> None:
    action = _action()
    env = Env(AFTER_HOURS)
    a_id = await env.approval(action, decide="approved")
    _assert_executed(env, await env.node(_approved_state(action, a_id, risk_review_id="7")))
    assert dict(_vpn(env).calls) == READ_ONCE

    env = Env(AFTER_HOURS)
    a_id = await env.approval(action, decide="approved")
    no_device = {"action": "renew_vpn_cert"}
    detail = _assert_stopped(env, await env.node(_approved_state(action, a_id, risk_review_id="7", slots=no_device)))
    assert detail["recheck"] == "facts_unverified"

    env = Env(AFTER_HOURS)  # đối chứng: chỉ qua duyệt, không chờ L1 → như trước
    a_id = await env.approval(action, decide="approved")
    _assert_executed(env, await env.node(_approved_state(action, a_id, slots=no_device)))


async def test_review_marker_is_not_an_approval() -> None:
    """Đã chờ L1 mà luật hiện hành đòi duyệt (R18, ngoài giờ) → vẫn `not_approved`, dừng trước khi đọc lại."""
    env = Env(AFTER_HOURS)
    detail = _assert_stopped(env, await env.node(_reviewed()))
    assert (detail["recheck"], detail["matched_rule_id"]) == ("not_approved", "R18")
    assert dict(_vpn(env).calls) == {}


async def test_deny_wins_before_the_reread(monkeypatch: pytest.MonkeyPatch) -> None:
    verdict = RuleVerdict(matched=True, decision="deny", rule_id="R12", all_matched=["R12"], description="Cấm")
    monkeypatch.setattr(b17_execute, "evaluate", lambda action, ctx: verdict)
    env = Env(IN_HOURS)
    _unregister(_vpn(env))
    assert _assert_stopped(env, await env.node(_reviewed()))["recheck"] == "deny"
    assert dict(_vpn(env).calls) == {}


async def test_replay_after_write_is_e7_and_writes_once() -> None:
    """Chạy lại sau khi đã ghi, dữ kiện vừa đổi → vẫn E7 (có thể đã ghi), không thành E5 "chưa làm", không ghi lần 2, không đọc lại."""
    env = Env(IN_HOURS)
    _assert_executed(env, await env.node(_reviewed()))
    _unregister(_vpn(env))
    out = await env.node(_reviewed())
    assert (out["exit_code"], out["escalation_reason_detail"]) == ("E7", "exec_interrupted")
    assert env.writes.calls == {"renew_vpn_cert": 1} and dict(_vpn(env).calls) == READ_ONCE


async def test_replay_of_a_stopped_case_stays_stopped() -> None:
    env = Env(IN_HOURS)
    _unregister(_vpn(env))
    await env.node(_reviewed())
    detail = _assert_stopped(env, await env.node(_reviewed()))  # `Env.detail` đòi đúng một dòng audit
    assert detail["recheck"] == "facts_changed"


@pytest.mark.parametrize("changed", [False, True], ids=["fact-khong-doi", "fact-doi"])
async def test_review_resume_then_real_rule_and_b17(changed: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Chuỗi node thật, policy thay đổi GIẢ LẬP: đầu tiên không khớp, sau xác minh trả lại evaluate thật (R20).
    Nguồn review và sự kiện interrupt là fixture; không giả rằng kho nguồn runtime đã được nối.
    """
    b = bench(FakeEvidence())
    b.state["intended_action"] = _action()
    missing = RuleVerdict(matched=False, decision=None, rule_id=None, all_matched=[], description=None)
    with monkeypatch.context() as patch:
        patch.setattr(b12_assess, "evaluate", lambda a, c: missing)
        b.assert_waiting(await b.run(), "PENDING_CONFIRMATION", 5)
    row = b.rows[-1]
    store, now = b.h.risk_reviews, b.h.clock.now()
    assert await store.claim(ClaimReview(review_id=row.review_id, user_id="l1_01", takeover=False,
                                         version=row.version, at=now)) == "claimed"  # fmt: skip
    row = b.rows[-1]
    bindings = [ReviewBinding(item_id=i.id, target=row.case.targets[0]) for i in row.case.items]
    event = {"kind": "review_verified", "review": verified_payload(row, bindings, "l1_01", now), "at": now.isoformat()}
    monkeypatch.setattr(risk_review_wait, "interrupt", lambda _: event)
    with b._turn("T2"):
        b.state.update(await risk_review_wait.make(b.deps)(b.state))
    assert b.state["next"] == "b12_assess"
    out = await b.run("T3")
    assert (out["next"], out["risk"].matched_rule_id, out["risk"].decided_by) == ("b17_execute", "R20", "rule")
    assert len(b.provider.requests) == 5 and b.h.approvals.count("t1") == 0
    # B17 được kiểm bằng adapter SeedVpn + PlanExecutor thật của Env, mock ghi tại nơi nhận.
    env = Env(IN_HOURS)
    if changed:
        _unregister(_vpn(env))
        detail = _assert_stopped(env, await env.node(b.state))
        assert detail["fields"] == ["device_registered"]
    else:
        _assert_executed(env, await env.node(b.state))
    assert dict(_vpn(env).calls) == READ_ONCE


async def test_slot_target_mismatch_cannot_validate_the_wrong_vpn_device() -> None:
    """Tái hiện Astra: LAP-9999 còn đăng ký, có cert giống LAP-0342 đã bỏ đăng ký; slots trỏ máy khác."""
    env = Env(IN_HOURS)
    vpn = _vpn(env)
    fake = "LAP-9999"
    vpn.devices[fake] = {**vpn.devices[DEVICE], "device_id": fake}
    vpn.certs += [{**cert, "device_id": fake} for cert in vpn.certs if cert["device_id"] == DEVICE]
    _unregister(vpn)
    detail = _assert_stopped(env, await env.node(_reviewed(slots={"action": "renew_vpn_cert", "device_id": fake})))
    assert detail["recheck"] == "facts_unverified"
    assert dict(vpn.calls) == {}


@pytest.mark.parametrize(("intent", "slots", "change"), [
    pytest.param("access", {"action": "grant_permission", "resource_path": "/finance/public-reports/",
                            "permission_level": "full", "duration": "30"}, {"resource_path": "engineering/specs"}, id="thu-muc"),
    pytest.param("access", {"action": "grant_permission", "resource_path": "finance/public-reports",
                            "permission_level": "full", "duration": "30"}, {"target_user": "nv002"}, id="nguoi-huong-loi"),
    pytest.param("access", {"action": "extend_permission", "resource_path": "finance/public-reports",
                            "duration": "30"}, {"duration": "60"}, id="thoi-han"),
    pytest.param("account", {"action": "reset_password", "account_type": "ad"}, {"account_type": "email"}, id="loai-tai-khoan"),
    pytest.param("account", {"action": "reset_password", "account_type": "ad"}, {"target_user": "nv002"}, id="tai-khoan-khac"),
    pytest.param("software", {"device_id": DEVICE, "software_name": "Adobe Acrobat Pro"}, {"software_name": "7-Zip"}, id="phan-mem"),
    pytest.param("software", {"device_id": DEVICE, "software_name": "Adobe Acrobat Pro"}, {"device_id": "LAP-9999"}, id="may-cai"),
])  # fmt: skip
async def test_recheck_identity_matches_b11_normalization(intent: str, slots: dict[str, str], change: dict[str, str]) -> None:
    requester = _requester()
    action = build_action(intent, slots, {}, requester, get_action_metadata().root[intent])
    assert b17_execute.same_recheck_target({"intent": intent, "slots": slots}, action, requester)
    assert not b17_execute.same_recheck_target({"intent": intent, "slots": {**slots, **change}}, action, requester)
