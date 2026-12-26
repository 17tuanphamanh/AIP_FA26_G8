"""Requester confirmation before an AUTO write: B12 preview, clarify_wait, B11 reread, B17 recheck, multi-child reply.

Real nodes on the seed registry; `CountingExecutor` counts writes per ticket, so "0 writes" is measured at the receiver.
"""

import functools
import re
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from app.audit.check import required
from app.core.hashing import sha256_key
from app.domain.requester_choice import (
    CONSENT_CANCELLED_TEXT,
    CONSENT_EXPIRED_TEXT,
    ActionConsent,
    NeedChoice,
    choice_label,
)
from app.domain.states import (
    S_ASSESSING,
    S_CLARIFYING,
    S_CONFIRMING,
    S_ESCALATED,
    S_EXECUTING,
    S_REJECTED,
    S_RESOLVED,
)
from app.graph.builder import wrap_node
from app.graph.context import RunContext, bind_run
from app.graph.late_event import LateEvent
from app.graph.nodes import b11_slots, b12_assess, b17_execute, clarify_wait
from app.graph.nodes.parent_reply_wait import shown_item
from app.guard.privacy import RegexPrivacyGuard
from app.llm.providers.scripted import Reply
from app.settings import Settings
from tests.fakes.executor import MemoryTxLog
from tests.fakes.graph import GraphHarness, MemoryAudit, MemoryEffects, MemorySpans
from tests.fakes.llm import make_gateway
from tests.fakes.rag import FakeRag
from tests.unit import test_chain_t20a as chain_module
from tests.unit._t20a import Env, rc
from tests.unit._t20b import (
    EXTEND,
    RESET,
    Flow,
    classify,
    item,
    make_flow,
    reset_item,
)

RESET_CASE = ("nv001", "Mình quên mật khẩu, đặt lại mật khẩu tài khoản AD giúp mình", "account", "reset_password",
              {"account_type": "ad"})  # fmt: skip
WRITES = [
    pytest.param(*RESET_CASE, "R01", id="reset_password"),
    pytest.param("nv007", "Tài khoản email của mình bị khoá, mở khoá giúp mình", "account", "unlock_account",
                 {"account_type": "email"}, "R02", id="unlock_account"),
    pytest.param("nv001", "Gia hạn quyền thư mục finance/public-reports thêm 30 ngày", "access", "extend_permission",
                 {"resource_path": "finance/public-reports", "duration": "30"}, "R10", id="extend_permission"),
    pytest.param("nv001", "Cài Zoom giúp em với", "software", "install_software", {"software_name": "Zoom"}, "R11",
                 id="install_software"),
    pytest.param("nv001", "Gia hạn chứng chỉ VPN máy LAP-0342 giúp mình", "vpn", "renew_vpn_cert",
                 {"device_id": "LAP-0342"}, "R20", id="renew_vpn_cert"),
    pytest.param("nv001", "Cấp lại quyền VPN máy LAP-0342 giúp mình", "vpn", "reissue_vpn_access",
                 {"device_id": "LAP-0342"}, "R20", id="reissue_vpn_access"),
]  # fmt: skip
READS = [
    pytest.param("nv001", "Kiểm tra tình trạng VPN máy LAP-0342 giúp mình", "vpn", "check_vpn_status",
                 {"device_id": "LAP-0342"}, "R16", id="check_vpn_status"),
    pytest.param("nv001", "Cho mình xem quyền đang có", "access", "view_permissions", {}, "R06", id="view_permissions"),
]  # fmt: skip


def _enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chain_module, "GraphHarness", functools.partial(GraphHarness, enable_requester_choice=True))


# ---- B12 gate: 6 writes ask, 2 reads do not ----------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "text", "intent", "action", "slots", "rule"), WRITES)
async def test_every_auto_write_waits_for_the_requester(
    monkeypatch: pytest.MonkeyPatch, user: str, text: str, intent: str, action: str, slots: dict[str, str], rule: str,
) -> None:  # fmt: skip
    _enable(monkeypatch)
    state, audit, _ = await chain_module.chain(user, text, intent, action, slots)
    assert (state["status"], state["next"]) == (S_CLARIFYING, "clarify_wait")
    receipt = ActionConsent.model_validate(state["action_consent"])
    assert (receipt.requester_id, receipt.rule_id, receipt.selected) == (user, rule, None)
    assert state["intended_action"].type == action
    asked = state["conversation"][-1]
    assert (asked["kind"], asked["origin"], asked["needs"]) == ("question", "action_consent", "answer")
    assert asked["text"].endswith(f"XÁC NHẬN {receipt.nonce} | HỦY {receipt.nonce}")
    assert (audit.rows[-1]["step"], audit.rows[-1]["event"]) == ("B12", "requester_confirmation_asked")
    assert not [r for r in audit.rows if r["step"] == "B13/B14"]  # nothing decided to run yet


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "text", "intent", "action", "slots", "rule"), READS)
async def test_reads_never_ask(
    monkeypatch: pytest.MonkeyPatch, user: str, text: str, intent: str, action: str, slots: dict[str, str], rule: str,
) -> None:  # fmt: skip
    _enable(monkeypatch)
    state, _, _ = await chain_module.chain(user, text, intent, action, slots)
    assert (state["status"], state["next"]) == (S_EXECUTING, "b17_execute")
    assert (state["intended_action"].type, state["risk"].matched_rule_id) == (action, rule)
    assert state.get("action_consent") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "text", "intent", "action", "slots", "rule"), WRITES)
async def test_flag_off_keeps_the_previous_route(
    user: str, text: str, intent: str, action: str, slots: dict[str, str], rule: str,
) -> None:  # fmt: skip
    state, _, _ = await chain_module.chain(user, text, intent, action, slots)
    assert (state["status"], state["next"]) == (S_EXECUTING, "b17_execute")
    assert state["risk"].matched_rule_id == rule and state.get("action_consent") is None


# ---- whole graph: one ticket -------------------------------------------------------------------------------------------------


async def _asked() -> tuple[Flow, str]:
    f = make_flow(classify(reset_item()), enable_requester_choice=True)
    await f.submit(RESET)
    assert await f.waiting("T1") == "clarify_wait" and not f.h.executor.calls
    return f, ActionConsent.model_validate((await f.values("T1"))["action_consent"]).nonce


def _reply(text: str, actor: str | None = "nv001") -> dict[str, Any]:
    event: dict[str, Any] = {"kind": "user_reply", "text": text}
    return event if actor is None else {**event, "actor_id": actor}


async def _assert_stopped(f: Flow, ticket_id: str = "T1") -> None:
    """E5 for a technician, nothing written and no approval opened in the requester's place."""
    v = await f.values(ticket_id)
    assert (v["status"], v["exit_code"], v["escalation_reason_detail"]) == (S_ESCALATED, "E5", "recheck_failed")
    assert not f.h.executor.calls and f.h.approvals.count(ticket_id) == 0
    assert len(f.h.escalations.of(ticket_id)) == 1


def _assert_stop_detail(detail: dict[str, Any], consent: str) -> None:
    """The audit row says why it stopped and tells the technician that nothing was written."""
    assert (detail["consent"], detail["write_calls"]) == (consent, 0)
    assert detail["escalation_reason_detail"] == "recheck_failed"
    assert detail["escalation_note"].startswith("Chưa thực hiện thao tác nào.")
    assert "KHÔNG làm thay" in detail["escalation_note"]


async def _assert_closed_by_requester(f: Flow, outcome: str, text: str, ticket_id: str = "T1") -> None:
    v = await f.values(ticket_id)
    assert (v["status"], v.get("exit_code"), v.get("close_reason")) == (S_REJECTED, None, None)
    final = f.h.tickets.final(ticket_id)
    assert final is not None
    assert (final.final_state, final.exit_code, final.close_reason) == (S_REJECTED, None, None)
    last = (await f.assistant_msgs(ticket_id))[-1]
    assert (last["kind"], last["origin"], last["text"]) == ("rejection", f"requester_{outcome}", text)
    assert not f.h.executor.calls[ticket_id]
    assert f.h.escalations.of(ticket_id) == [] and f.h.approvals.count(ticket_id) == 0  # no queue entry
    rows = [r for r in f.h.audit.rows if r["ticket_id"] == ticket_id]
    assert [m for m in required(ticket_id, rows, final_state=S_REJECTED) if m.point == 8] == []


# ---- whole graph: every action type, submit -> click -> execution -> closed --------------------------------------------------

# A read tool of each intent that B11 and B17 both call again after the click (counted at the receiver).
REREAD_TOOL = {"account": "check_account_status", "access": "check_account_status", "software": "check_catalog_entry",
               "vpn": "check_vpn_cert_expiry"}  # fmt: skip


def _reads(f: Flow, intent: str) -> int:
    return (f.env.tools.calls + f.env.vpn.calls)[REREAD_TOOL[intent]]


async def _ask_full(user: str, text: str, intent: str, hint: str | None, slots: dict[str, str]) -> tuple[Flow, ActionConsent]:
    """Submit through the real graph and stop at the consent question: one bot message, nothing written."""
    f = make_flow(classify(item(intent, text, action=hint, slots=slots)), enable_requester_choice=True)
    r = await f.submit(text, user)
    assert (r.status, r.waiting_at) == (S_CLARIFYING, "clarify_wait"), f.h.audit.events("T1")
    assert not f.h.executor.calls and f.h.audit.of("T1", "executed_ok") == []
    [asked] = await f.assistant_msgs()
    assert asked["origin"] == "action_consent"
    receipt = ActionConsent.model_validate((await f.values("T1"))["action_consent"])
    assert (receipt.requester_id, receipt.selected) == (user, None)
    return f, receipt


async def _assert_executed_once(f: Flow, action: str, rule: str) -> dict[str, Any]:
    assert await f.waiting("T1") == "confirm_wait", f.h.audit.events("T1")
    assert dict(f.h.executor.calls) == {"T1": 1}
    [done] = f.h.audit.of("T1", "executed_ok")
    detail: dict[str, Any] = done["detail"]
    assert (detail["steps_done"], detail["write_calls"], detail["matched_rule_id"]) == ([action], 1, rule)
    return detail


async def _assert_resolved(f: Flow) -> None:
    """B19: the user says it works; the ticket closes without another call or any queue entry."""
    await f.deliver("T1", S_CONFIRMING, {"kind": "confirmed"})
    final = f.h.tickets.final("T1")
    assert final is not None
    assert (final.final_state, final.close_reason, final.exit_code) == (S_RESOLVED, "resolved_user_confirmed", None)
    assert dict(f.h.executor.calls) == {"T1": 1}
    assert f.h.escalations.of("T1") == [] and f.h.approvals.count("T1") == 0


async def _click_and_finish(f: Flow, receipt: ActionConsent, intent: str, action: str, rule: str) -> None:
    before = _reads(f, intent)
    r = await f.deliver("T1", S_CLARIFYING, _reply(f"XÁC NHẬN {receipt.nonce}", receipt.requester_id))
    assert r.status == S_CONFIRMING, f.h.audit.events("T1")
    assert _reads(f, intent) - before == 2  # B11 rebuilds the action, B17 checks the facts again
    events = f.h.audit.events("T1")
    clicked = events.index(("B11", "requester_confirmed"))
    after = [e for e in events[clicked:] if e in {("B11", "action_built"), ("B13/B14", "risk_decided"), ("B18", "executed_ok")}]
    assert after == [("B11", "action_built"), ("B13/B14", "risk_decided"), ("B18", "executed_ok")]
    detail = await _assert_executed_once(f, action, rule)
    assert detail["action_plan_hash"] == receipt.action_hash  # what ran is what the requester saw
    await _assert_resolved(f)


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "text", "intent", "action", "slots", "rule"), WRITES)
async def test_full_graph_confirm_executes_each_write_once(
    user: str, text: str, intent: str, action: str, slots: dict[str, str], rule: str,
) -> None:  # fmt: skip
    f, receipt = await _ask_full(user, text, intent, action, slots)
    assert receipt.rule_id == rule
    await _click_and_finish(f, receipt, intent, action, rule)


@pytest.mark.asyncio
async def test_full_graph_tc06_implicit_renew_still_needs_the_click() -> None:
    """B3 gives no action and no device; B6 infers both from the seed (one laptop, expired certificate)."""
    f, receipt = await _ask_full("nv001", "vpn không vào được", "vpn", None, {})
    [b6] = f.h.audit.of("T1", "diagnosed")
    assert b6["detail"]["slots_inferred"] == ["action", "device_id"]
    action = (await f.values("T1"))["intended_action"]
    assert (action.type, action.target) == ("renew_vpn_cert", "device:LAP-0342")
    await _click_and_finish(f, receipt, "vpn", "renew_vpn_cert", "R20")


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "text", "intent", "action", "slots", "rule"), WRITES)
async def test_full_graph_cancel_never_executes_or_queues(
    user: str, text: str, intent: str, action: str, slots: dict[str, str], rule: str,
) -> None:  # fmt: skip
    f, receipt = await _ask_full(user, text, intent, action, slots)
    await f.deliver("T1", S_CLARIFYING, _reply(f"HỦY {receipt.nonce}", user))
    await _assert_closed_by_requester(f, "cancelled", CONSENT_CANCELLED_TEXT)


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "text", "intent", "action", "slots", "rule"), READS)
async def test_full_graph_reads_run_without_a_click(
    user: str, text: str, intent: str, action: str, slots: dict[str, str], rule: str,
) -> None:  # fmt: skip
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), enable_requester_choice=True)
    r = await f.submit(text, user)
    assert r.status == S_CONFIRMING, f.h.audit.events("T1")
    assert (await f.values("T1")).get("action_consent") is None
    assert f.h.audit.of("T1", "requester_confirmation_asked") == []
    await _assert_executed_once(f, action, rule)
    await _assert_resolved(f)


@pytest.mark.asyncio
async def test_confirm_writes_once_and_replay_is_late() -> None:
    f, nonce = await _asked()
    r = await f.deliver("T1", S_CLARIFYING, _reply(f"XÁC NHẬN {nonce}"))
    assert r.status == S_CONFIRMING and f.h.executor.calls["T1"] == 1
    assert [m["text"] for m in await f.user_msgs()] == ["Xác nhận thực hiện"]  # the nonce is not shown back
    with pytest.raises(LateEvent):
        await f.deliver("T1", S_CLARIFYING, _reply(f"XÁC NHẬN {nonce}"))
    assert f.h.executor.calls["T1"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [True, False])
async def test_receipt_survives_restart_and_stays_mandatory_when_the_flag_goes_off(confirm: bool) -> None:
    f, nonce = await _asked()
    f.h.enable_requester_choice = False
    f.h.restart()
    await f.deliver("T1", S_CLARIFYING, _reply(f"XÁC NHẬN {nonce}" if confirm else "ừ"))
    if confirm:
        assert f.h.executor.calls["T1"] == 1
    else:
        await _assert_stopped(f)


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "actor"), [
    ("XÁC NHẬN {nonce}", "nv002"), ("XÁC NHẬN {nonce}", None), ("HỦY {nonce}", "nv002"),
    ("XÁC NHẬN 000000000000", "nv001"), ("XÁC NHẬN", "nv001"), ("ừ", "nv001"), ("XÁC NHẬN {nonce} nhé", "nv001"),
])  # fmt: skip
async def test_wrong_owner_nonce_or_text_never_writes(text: str, actor: str | None) -> None:
    f, nonce = await _asked()
    await f.deliver("T1", S_CLARIFYING, _reply(text.format(nonce=nonce), actor))
    await _assert_stopped(f)
    [row] = f.h.audit.of("T1", "requester_confirmation_stopped")
    _assert_stop_detail(row["detail"], "invalid")


@pytest.mark.asyncio
async def test_cancel_closes_without_any_queue_entry() -> None:
    f, nonce = await _asked()
    await f.deliver("T1", S_CLARIFYING, _reply(f"HỦY {nonce}"))
    await _assert_closed_by_requester(f, "cancelled", CONSENT_CANCELLED_TEXT)
    assert [m["text"] for m in await f.user_msgs()] == ["Hủy thao tác"]


@pytest.mark.asyncio
@pytest.mark.parametrize("late_confirm", [True, False])
async def test_expiry_closes_without_writing(late_confirm: bool) -> None:
    f, nonce = await _asked()
    f.h.clock.advance(timedelta(hours=25))
    if late_confirm:
        await f.deliver("T1", S_CLARIFYING, _reply(f"XÁC NHẬN {nonce}"))
    else:
        await f.deliver("T1", S_CLARIFYING, {"kind": "timeout"}, source="worker")
    await _assert_closed_by_requester(f, "expired", CONSENT_EXPIRED_TEXT)


@pytest.mark.asyncio
async def test_early_timeout_keeps_the_question_open() -> None:
    f, nonce = await _asked()
    with pytest.raises(LateEvent):
        await f.deliver("T1", S_CLARIFYING, {"kind": "timeout"}, source="worker")
    await f.deliver("T1", S_CLARIFYING, _reply(f"XÁC NHẬN {nonce}"))
    assert f.h.executor.calls["T1"] == 1


def _policy_changed(f: Flow, mp: pytest.MonkeyPatch) -> None:
    mp.setattr("app.graph.requester_consent.policy_sha256", lambda: "f" * 64)


def _left_business_hours(f: Flow, mp: pytest.MonkeyPatch) -> None:
    f.h.clock.advance(timedelta(hours=10))  # Tuesday 10:00 -> 20:00


def _account_became_admin(f: Flow, mp: pytest.MonkeyPatch) -> None:
    f.env.tools.users["nv001"]["accounts"]["ad"]["privilege"] = "admin"  # R04 would now ask for an approval


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_policy_changed, _left_business_hours, _account_became_admin])
async def test_confirm_after_a_change_is_stale(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[Flow, pytest.MonkeyPatch], None]
) -> None:
    f, nonce = await _asked()
    change(f, monkeypatch)
    await f.deliver("T1", S_CLARIFYING, _reply(f"XÁC NHẬN {nonce}"))
    await _assert_stopped(f)
    [row] = f.h.audit.of("T1", "requester_confirmation_stale")
    assert row["step"] == "B12"
    _assert_stop_detail(row["detail"], "stale")


@pytest.mark.asyncio
async def test_unlock_no_longer_needed_after_the_click_stops_instead_of_asking_again() -> None:
    f, receipt = await _ask_full("nv007", "Tài khoản email của mình bị khoá, mở khoá giúp mình", "account", "unlock_account",
                                 {"account_type": "email"})  # fmt: skip
    f.env.tools.set_lock("nv007", "email", locked=False, lock_reason=None)  # unlocked elsewhere while the question was open
    await f.deliver("T1", S_CLARIFYING, _reply(f"XÁC NHẬN {receipt.nonce}", "nv007"))
    await _assert_stopped(f)
    [row] = f.h.audit.of("T1", "requester_confirmation_stale")
    assert row["step"] == "B11" and row["detail"]["unlock_not_locked"] is True
    _assert_stop_detail(row["detail"], "slots_changed")
    assert f.h.audit.of("T1", "asked") == []  # B11 never reopened an ordinary question
    asked, stopped = await f.assistant_msgs()
    assert (asked["origin"], stopped["kind"]) == ("action_consent", "escalation")
    assert stopped["text"].startswith("Chưa thực hiện thao tác nào") and "hãy tạo yêu cầu mới" in stopped["text"]


@pytest.mark.asyncio
async def test_missing_slot_after_the_click_stops_instead_of_asking_again(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    state, audit, env = await chain_module.chain(*RESET_CASE)
    confirmed = {**state["action_consent"], "selected": "confirmed"}
    slots = {k: v for k, v in state["slots"].items() if k != "account_type"}
    h = GraphHarness(clock=env.clock, directory=env.directory(), enable_requester_choice=True)
    out = await _run(h, audit, "b11_slots", b11_slots, {**state, "slots": slots, "action_consent": confirmed})
    assert (out["status"], out["next"], out["exit_code"]) == (S_ESCALATED, "b20_audit", "E5")
    assert (out["consent_stop"], out["risk"], out["missing_slots"]) == ("invalid", None, ["account_type"])
    [row] = audit.of("t1", "requester_confirmation_stale")
    _assert_stop_detail(row["detail"], "slots_changed")
    assert not h.executor.calls


# ---- B17: last check before the write ----------------------------------------------------------------------------------------


async def _run(h: GraphHarness, audit: MemoryAudit, name: str, module: Any, state: dict[str, Any]) -> dict[str, Any]:
    run = RunContext(turn_id="T1", trace_id="0" * 32, audit=audit, effects=MemoryEffects(), spans=MemorySpans(),
                     clock=h.clock, txlog=MemoryTxLog())  # fmt: skip
    with bind_run(run):
        return {**state, **await wrap_node(name, module.make(h.deps()))(dict(state))}


async def _at_b17(monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], MemoryAudit, Env]:
    """The state B12 hands to B17 after a valid confirmation."""
    _enable(monkeypatch)
    state, audit, env = await chain_module.chain(*RESET_CASE)
    confirmed = {**state["action_consent"], "selected": "confirmed"}
    h = GraphHarness(clock=env.clock, directory=env.directory(), enable_requester_choice=True)
    state = await _run(h, audit, "b12_assess", b12_assess, {**state, "status": S_ASSESSING, "action_consent": confirmed})
    assert (state["status"], state["next"]) == (S_EXECUTING, "b17_execute")
    return state, audit, env


async def _b17(state: dict[str, Any], audit: MemoryAudit, env: Env) -> tuple[dict[str, Any], GraphHarness]:
    h = GraphHarness(clock=env.clock, directory=env.directory())  # flag off: the receipt alone keeps the check on
    return await _run(h, audit, "b17_execute", b17_execute, state), h


@pytest.mark.asyncio
async def test_b17_writes_when_nothing_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    out, h = await _b17(*await _at_b17(monkeypatch))
    assert out["status"] == S_CONFIRMING and h.executor.calls["t1"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("change", "recheck"), [
    ("expired", "requester_confirmation"), ("unconfirmed", "requester_confirmation"), ("policy", "requester_confirmation"),
    ("facts", "facts_changed"), ("requester", "requester_changed"),
])  # fmt: skip
async def test_b17_refuses_what_changed_after_b12(monkeypatch: pytest.MonkeyPatch, change: str, recheck: str) -> None:
    state, audit, env = await _at_b17(monkeypatch)
    if change == "expired":
        env.clock.advance(timedelta(hours=25))
    elif change == "unconfirmed":
        state = {**state, "action_consent": {**state["action_consent"], "selected": None}}
    elif change == "policy":
        monkeypatch.setattr("app.graph.requester_consent.policy_sha256", lambda: "f" * 64)
    elif change == "facts":  # R01 still allows it, but it is no longer what the requester confirmed
        env.tools.set_lock("nv001", "ad", locked=True, lock_reason="bad_password")
    else:
        env.ad.set_status("nv001", "probation")
    out, h = await _b17(state, audit, env)
    assert (out["status"], out["exit_code"]) == (S_ESCALATED, "E5") and not h.executor.calls
    [row] = audit.of("t1", "recheck_failed")
    assert (row["detail"]["recheck"], row["detail"]["write_calls"]) == (recheck, 0)


# ---- several requests in one ticket ------------------------------------------------------------------------------------------


async def _two_asked() -> tuple[Flow, str, str]:
    span = f"{EXTEND} thêm 30 ngày"
    extend = item("access", span, action="extend_permission", slots={"resource_path": "finance/public-reports", "duration": "30"})
    f = make_flow(classify(reset_item(), extend), enable_requester_choice=True)
    r = await f.submit(f"{RESET} và {span}")
    assert (r.status, r.waiting_at) == (S_CONFIRMING, "parent_reply_wait") and not f.h.executor.calls
    first, second = [ActionConsent.model_validate((await f.values(f.child(i)))["action_consent"]).nonce for i in (1, 2)]
    assert first != second
    return f, first, second


def _parent_reply(first: str, second: str, actor: str = "nv001") -> dict[str, Any]:
    return {"kind": "reply", "actor_id": actor, "items": {"T1-1": {"answer": first}, "T1-2": {"answer": second}}}


@pytest.mark.asyncio
async def test_children_are_confirmed_one_by_one() -> None:
    f, first, second = await _two_asked()
    await f.deliver("T1", S_CONFIRMING, _parent_reply(f"HỦY {first}", f"XÁC NHẬN {second}"))
    await _assert_closed_by_requester(f, "cancelled", CONSENT_CANCELLED_TEXT, "T1-1")
    assert dict(f.h.executor.calls) == {"T1-2": 1} and f.h.escalations.rows == []
    assert [m["text"] for m in await f.user_msgs()] == ["Ý 1: Hủy thao tác · Ý 2: Xác nhận thực hiện"]
    digest = [m for m in await f.assistant_msgs() if m["kind"] == "digest"][-1]
    assert {i["child_id"]: i.get("origin") for i in digest["items"]} == {"T1-1": "requester_cancelled", "T1-2": None}


@pytest.mark.asyncio
async def test_a_nonce_only_works_for_its_own_child() -> None:
    f, first, second = await _two_asked()
    await f.deliver("T1", S_CONFIRMING, _parent_reply(f"XÁC NHẬN {second}", f"XÁC NHẬN {first}"))
    await _assert_stopped(f, "T1-1")
    await _assert_stopped(f, "T1-2")


@pytest.mark.asyncio
async def test_children_check_the_actor_of_the_parent_reply() -> None:
    f, first, second = await _two_asked()
    await f.deliver("T1", S_CONFIRMING, _parent_reply(f"XÁC NHẬN {first}", f"XÁC NHẬN {second}", actor="nv002"))
    await _assert_stopped(f, "T1-1")
    await _assert_stopped(f, "T1-2")


# ---- B11: an off-topic reply fills nothing -----------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("off_topic", [True, False])
async def test_off_topic_reply_discards_the_extracted_slots(monkeypatch: pytest.MonkeyPatch, off_topic: bool) -> None:
    env = Env()
    gw = make_gateway({"b11_extract_slots": lambda _: Reply({"slots": {"account_type": "ad"}, "off_topic": off_topic})},
                      clock=env.clock)  # fmt: skip
    h = GraphHarness(clock=env.clock, directory=env.directory(), llm=gw.client, rag=FakeRag())
    monkeypatch.setattr(clarify_wait, "interrupt", lambda _: {"kind": "user_reply", "text": "AD nhé", "actor_id": "nv001"})
    out = await _run(h, MemoryAudit(), "clarify_wait", clarify_wait, {
        "ticket_id": "t1", "turn_id": "T1", "status": S_CLARIFYING, "intent": "account", "conversation": [],
        "redacted_request": "Đặt lại mật khẩu giúp em", "requester_context": rc("nv001"), "clarification_turns": 1,
        "slots": {"action": "reset_password"}, "missing_slots": ["account_type"],
    })  # fmt: skip
    assert (out["status"], out["next"]) == (S_CLARIFYING, "b11_slots")
    assert out["slots"] == {"action": "reset_password"} | ({} if off_topic else {"account_type": "ad"})
    assert out["off_topic_streak"] == (1 if off_topic else 0)


# ---- nonce and labels (pure) -------------------------------------------------------------------------------------------------


def test_a_nonce_is_never_masked_as_a_phone_or_id_number() -> None:
    """A reply passes the privacy mask before it is compared; a digest that starts like a number must not break it."""
    guard = RegexPrivacyGuard.from_settings(Settings(_env_file=None))  # type: ignore[call-arg]
    at = Env().clock.now()
    number_like = 0
    for i in range(1000):
        if re.search(r"\d{9}", sha256_key("T1", "nv001", f"turn-{i}", "need_mode")[:12]) is None:
            continue
        number_like += 1
        nonce = NeedChoice.open("T1", "nv001", f"turn-{i}", at).nonce
        assert re.search(r"\d{9}", nonce) is None
        assert guard.redact_text(f"THỰC HIỆN {nonce}").text == f"THỰC HIỆN {nonce}"
    assert number_like > 0  # the case does occur


N1, N2 = "0123456789ab", "ba9876543210"
CONSENT = f"Xác nhận trước khi thực hiện\nĐặt lại mật khẩu.\nLựa chọn: XÁC NHẬN {N1} | HỦY {N1}"
NEED = f"Bạn muốn được hướng dẫn hay thực hiện?\nLựa chọn: HƯỚNG DẪN {N1} | THỰC HIỆN {N1}"


@pytest.mark.parametrize(("prompt", "answer", "label"), [
    (CONSENT, f"XÁC NHẬN {N1}", "Xác nhận thực hiện"), (CONSENT, f" hủy {N1} ", "Hủy thao tác"),
    (NEED, f"HƯỚNG DẪN {N1}", "Hướng dẫn"), (NEED, f"THỰC HIỆN {N1}", "Thực hiện"),
    (CONSENT, f"XÁC NHẬN {N2}", None), (CONSENT, "ừ", None), (CONSENT, f"THỰC HIỆN {N1}", None),
    (CONSENT.replace(f"HỦY {N1}", f"HỦY {N2}"), f"HỦY {N2}", None), (f"Câu khác\nLựa chọn: XÁC NHẬN {N1} | HỦY {N1}", f"HỦY {N1}", None),
    ("Bạn dùng máy nào?", f"HỦY {N1}", None),
])  # fmt: skip
def test_choice_label_only_for_an_exact_option(prompt: str, answer: str, label: str | None) -> None:
    assert choice_label(prompt, answer) == label


def _digest(text: str, *, kind: str = "question", step: str = "B12") -> dict[str, Any]:
    return {"role": "assistant", "kind": "digest", "items": [
        {"child_id": "T1-1", "kind": kind, "step": step, "needs": "answer", "text": text}]}  # fmt: skip


@pytest.mark.parametrize(("sent", "cid", "shown"), [
    ([_digest(CONSENT)], "T1-1", "Hủy thao tác"),
    ([_digest(CONSENT)], "T1-2", None),
    ([_digest(CONSENT, step="B11")], "T1-1", None),
    ([_digest(CONSENT, kind="result")], "T1-1", None),
    ([_digest(CONSENT), _digest("Bạn dùng máy nào?", step="B11")], "T1-1", None),  # only the latest question counts
    ([], "T1-1", None),
])  # fmt: skip
def test_parent_shows_a_label_only_for_the_trusted_question(sent: list[dict[str, Any]], cid: str, shown: str | None) -> None:
    answer = {"answer": f"HỦY {N1}"}
    assert shown_item(sent, cid, answer) == ({"answer": shown} if shown else answer)
    assert shown_item(sent, cid, {"confirmed": True}) == {"confirmed": True}
