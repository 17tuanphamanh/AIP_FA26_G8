"""Strict transaction authorization: the graph, not LLM, owns consent and write gates."""
from datetime import timedelta

import pytest
from app.domain.requester_choice import (
    StrictActionConsent,
    read_action_consent,
    read_direct_action_mode,
)
from app.domain.states import S_CLARIFYING, S_CONFIRMING, S_PENDING_APPROVAL, S_REJECTED
from app.executor.plans import READ_ONLY_ACTIONS
from app.graph.late_event import LateEvent
from tests.unit._t20b import Flow, classify, item, make_flow
from tests.unit.test_requester_consent import READS, WRITES
from tests.unit.test_t20b_api import api

FULL = "Xin cấp toàn quyền thư mục finance/public-reports trong 30 ngày"
# Seed Zoom is already installed; preserve the existing R11 fresh-install case.
STRICT_WRITES = [
    pytest.param("nv001", "Cài 7-Zip giúp em", "software", "install_software", {"software_name": "7-Zip"}, "R11",
                 id="install_software")
    if case.id == "install_software" else case
    for case in WRITES
]  # fmt: skip
HITL = [
    (FULL, "access", "grant_permission", {"resource_path":"finance/public-reports","permission_level":"full","duration":"30"}, "R08"),
    ("Đặt lại mật khẩu AD cho svc_backup", "account", "reset_password", {"account_type":"ad","target_user":"svc_backup"}, "R03"),
    ("Cài ứng dụng Acme Notes trên LAP-0342", "software", "install_software", {"software_name":"Acme Notes","device_id":"LAP-0342"}, "R13"),
]


async def _reply(f: Flow, text: str, actor: str = "nv001"):
    return await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": actor, "text": text})


async def _draft(f: Flow, text: str, actor: str = "nv001"):
    r = await f.submit(text, actor)
    assert r.status == S_CLARIFYING
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0
    direct = read_direct_action_mode(r.values.get("strict_mode_receipt"))
    # Intentionally changed paths are fixed explicitly; preserve true chooser coverage.
    expected_direct = text in {
        FULL, "Gia hạn quyền thư mục finance/public-reports thêm 30 ngày", "Cài 7-Zip giúp em",
        "Gia hạn chứng chỉ VPN máy LAP-0342 giúp mình", "Cấp lại quyền VPN máy LAP-0342 giúp mình",
        "Cài ứng dụng Acme Notes trên LAP-0342",
    }
    assert bool(direct) == expected_direct, text
    if direct:
        assert not r.values.get("need_choice") and direct.requester_id == actor
        nonce = direct.nonce
        if r.values.get("missing_slots") == ["device_id"]:
            # Direct proof does not silently choose a device inferred by B6.
            r = await _reply(f, "Mã máy: LAP-0342", actor)
    else:
        nonce = r.values["need_choice"]["nonce"]
        r = await _reply(f, f"THỰC HIỆN {nonce}", actor)
    assert r.status == S_CLARIFYING, f.h.audit.events(f.parent)
    receipt = read_action_consent(r.values.get("action_consent"))
    assert isinstance(receipt, StrictActionConsent)
    assert receipt.selected is None and receipt.operation.mode_nonce == nonce
    assert receipt.operation.requester_id == actor and receipt.operation.intent_mode == "action"
    assert receipt.operation.beneficiary_id == r.values["intended_action"].requested_for
    assert receipt.operation.resource == r.values["intended_action"].target
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0
    assert r.values["conversation"][-1]["origin"] == "action_consent"
    return receipt


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "text", "intent", "action", "slots", "rule"), STRICT_WRITES)
async def test_strict_all_auto_writes_require_exact_mode_and_scope(user, text, intent, action, slots, rule):
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), strict_requester_transactions=True)
    receipt = await _draft(f, text, user)
    if text == "Cài 7-Zip giúp em":
        [requested] = f.h.audit.of(f.parent, "strict_fact_read_requested")
        [deferred] = f.h.audit.of(f.parent, "strict_fact_read_deferred")
        assert requested["step"] == "B10" and deferred["step"] == "B11"
    assert receipt.operation.rule_id == rule and receipt.operation.policy_decision == "allow"
    r = await _reply(f, f"XÁC NHẬN {receipt.nonce}", user)
    assert r.status == S_CONFIRMING, f.h.audit.events(f.parent)
    assert dict(f.h.executor.calls) == {f.parent: 1} and f.h.approvals.count(f.parent) == 0
    with pytest.raises(LateEvent):
        await _reply(f, f"XÁC NHẬN {receipt.nonce}", user)
    assert dict(f.h.executor.calls) == {f.parent: 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "intent", "action", "slots", "rule"), HITL)
async def test_strict_approval_needs_requester_then_distinct_it_decision(text, intent, action, slots, rule):
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), strict_requester_transactions=True)
    receipt = await _draft(f, text)
    assert receipt.operation.rule_id == rule and receipt.operation.policy_decision == "approval_required"
    r = await _reply(f, f"XÁC NHẬN {receipt.nonce}")
    assert r.status == S_PENDING_APPROVAL, f.h.audit.events(f.parent)
    assert f.h.approvals.count(f.parent) == 1 and not f.h.executor.calls
    # The independent IT approver has not decided yet. Replaying consent does not create a second approval.
    with pytest.raises(LateEvent):
        await _reply(f, f"XÁC NHẬN {receipt.nonce}")
    assert f.h.approvals.count(f.parent) == 1
    r = await f.deliver(f.parent, S_PENDING_APPROVAL, f.decision(f.parent))
    assert r.status == S_CONFIRMING, f.h.audit.events(f.parent)
    assert f.h.executor.calls[f.parent] == 1 and f.h.approvals.count(f.parent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["HỦY {nonce}", "AD, à thôi", "XÁC NHẬN {nonce} nhé", "XÁC NHẬN 000000000000"])
async def test_strict_invalid_or_cancelled_scope_never_creates_approval(command):
    text, intent, action, slots, _ = HITL[0]
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), strict_requester_transactions=True)
    receipt = await _draft(f, text)
    r = await _reply(f, command.format(nonce=receipt.nonce))
    assert r.status in {"S_REJECTED", "S_ESCALATED"}
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0
    assert r.values.get("strict_mode_receipt") is None and r.values.get("intended_action") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "text", "intent", "action", "slots", "rule"), READS)
async def test_strict_explicit_read_has_no_consent_or_approval(user, text, intent, action, slots, rule):
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), strict_requester_transactions=True)
    r = await f.submit(text, user)
    assert r.status == S_CONFIRMING and not r.values.get("action_consent") and not r.values.get("need_choice")
    assert f.h.approvals.count(f.parent) == 0
    assert r.values["intended_action"].type in READ_ONLY_ACTIONS
    [done] = f.h.audit.of(f.parent, "executed_ok")
    assert done["detail"]["matched_rule_id"] == rule
    # CountingExecutor registers read actions as one call too; plan tests verify the actual read-only executor paths.


@pytest.mark.asyncio
async def test_strict_after_approval_withdrawal_cannot_execute_even_if_it_replays():
    text, intent, action, slots, _ = HITL[0]
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), strict_requester_transactions=True)
    receipt = await _draft(f, text)
    await _reply(f, f"XÁC NHẬN {receipt.nonce}")
    it = f.decision(f.parent)
    r = await f.deliver(f.parent, S_PENDING_APPROVAL, {"kind": "requester_abort", "actor_id": "nv001"})
    assert r.status == S_REJECTED and r.values["consent_stop"] == "cancelled"
    row = f.h.approvals._table[f.approval_of(f.parent)]
    assert row["status"] == "rejected" and row["decided_by"] is None and not f.h.executor.calls
    with pytest.raises(LateEvent):
        await f.deliver(f.parent, S_PENDING_APPROVAL, it)
    assert not f.h.executor.calls


@pytest.mark.asyncio
async def test_strict_approval_facts_changed_no_write():
    text, intent, action, slots, _ = HITL[0]
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), strict_requester_transactions=True)
    receipt = await _draft(f, text)
    await _reply(f, f"XÁC NHẬN {receipt.nonce}")
    f.env.ad.set_status("nv001", "disabled")
    r = await f.deliver(f.parent, S_PENDING_APPROVAL, f.decision(f.parent))
    assert r.status == "S_ESCALATED" and not f.h.executor.calls


@pytest.mark.asyncio
async def test_strict_api_exact_commands_and_pending_withdrawal():
    text, intent, action, slots, _ = HITL[0]
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), strict_requester_transactions=True)
    async with api(f) as web:
        owner = await web.token("an.nv")
        other = await web.token("binh.tt")
        principal = await web.app.state.auth.validate_access(owner["Authorization"].split()[1])
        f.h.identity.add_session(principal.session_id, principal.user_id, expires_at=f.h.clock.now() + timedelta(days=1))
        start = await web.client.post("/api/tickets", headers=owner, json={"text": text})
        assert start.status_code == 202, start.text
        ticket = start.json()["ticket_id"]
        await web.drain()
        uri = f"/api/tickets/{ticket}/messages"
        state = await f.values(ticket)
        if direct := read_direct_action_mode(state.get("strict_mode_receipt")):
            assert direct.requester_id == "nv001" and not state.get("need_choice")
        else:
            mode = state["need_choice"]["nonce"]
            reply = await web.client.post(uri, headers=owner, json={"text": f"THỰC HIỆN {mode}"})
            assert reply.status_code == 202
            await web.drain()
        receipt = read_action_consent((await f.values(ticket))["action_consent"])
        assert isinstance(receipt, StrictActionConsent)
        view = await web.get(owner, ticket)
        assert "strict_can_withdraw" not in view and view["waiting_for"] == "clarify"
        assert f.h.approvals.count(ticket) == 0 and not f.h.executor.calls
        response = await web.client.post(uri, headers=owner, json={"text": f"XÁC NHẬN {receipt.nonce}"})
        assert response.status_code == 202
        await web.drain()
        view = await web.get(owner, ticket)
        assert view["strict_can_withdraw"] is True and view["waiting_for"] == "approval"
        assert f.h.approvals.count(ticket) == 1 and not f.h.executor.calls
        for replay in (f"XÁC NHẬN {receipt.nonce}", "Bao giờ được duyệt?"):
            repeated = await web.client.post(uri, headers=owner, json={"text": replay})
            assert repeated.status_code == 409, repeated.text
            assert (await web.get(owner, ticket))["waiting_for"] == "approval"
            assert f.h.approvals._table[f.approval_of(ticket)]["status"] == "pending"
            assert f.h.approvals.count(ticket) == 1 and not f.h.executor.calls
        refused = await web.client.post(uri, headers=other, json={"text": "HỦY YÊU CẦU"})
        assert refused.status_code in {403,404}
        withdraw = await web.client.post(uri, headers=owner, json={"text": "HỦY YÊU CẦU"})
        assert withdraw.status_code == 202, withdraw.text
        await web.drain()
        view = await web.get(owner, ticket)
        assert view["status"] == S_REJECTED and "strict_can_withdraw" not in view and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["cancelled", "expired", "invalid"])
async def test_strict_cancel_or_expire_after_older_mode_receipt(outcome):
    text = "Xin cấp toàn quyền thư mục finance/public-reports"
    f = make_flow(classify(item("access", text, action="grant_permission", slots={
        "resource_path": "finance/public-reports", "permission_level": "full",
    })), strict_requester_transactions=True)
    initial = await f.submit(text)
    if direct := read_direct_action_mode(initial.values.get("strict_mode_receipt")):
        assert direct.requester_id == "nv001" and not initial.values.get("need_choice")
    else:
        mode = initial.values["need_choice"]["nonce"]
        await _reply(f, f"THỰC HIỆN {mode}")
    f.h.clock.advance(timedelta(minutes=10))
    r = await _reply(f, "Số ngày: 30")
    receipt = read_action_consent(r.values["action_consent"])
    assert isinstance(receipt, StrictActionConsent)
    f.h.clock.advance(timedelta(hours=24) - timedelta(minutes=5))
    assert f.h.clock.now() < receipt.expires_at
    if outcome == "expired":
        f.h.clock.advance(timedelta(minutes=10))
        result = await f.deliver(f.parent, S_CLARIFYING, {"kind": "timeout"}, source="worker")
    else:
        command = "HỦY" if outcome == "cancelled" else "XÁC NHẬN"
        result = await _reply(f, f"{command} {receipt.nonce}")
    assert result.status == ("S_ESCALATED" if outcome == "invalid" else S_REJECTED)
    assert result.values["consent_stop"] == outcome
    assert f.h.approvals.count(f.parent) == 0 and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["before_preview", "after_preview", "after_level_changed"])
async def test_strict_acl_extension_requires_single_exact_level(stage):
    text = "Gia hạn quyền thư mục finance/public-reports thêm 30 ngày"
    f = make_flow(classify(item("access", text, action="extend_permission", slots={
        "resource_path": "finance/public-reports", "duration": "30",
    })), strict_requester_transactions=True)
    if stage == "before_preview":
        f.env.tools.add_permission("nv001", "finance/public-reports", "write")
        r = await f.submit(text)
        if r.values.get("need_choice"):
            mode = r.values["need_choice"]["nonce"]
            r = await _reply(f, f"THỰC HIỆN {mode}")
    else:
        receipt = await _draft(f, text)
        assert receipt.operation.observed_permission_level == "read"
        assert "Gia hạn quyền read hiện có" in (await f.assistant_msgs())[-1]["text"]
        if stage == "after_preview":
            f.env.tools.add_permission("nv001", "finance/public-reports", "read")
        else:
            for p in f.env.tools.permissions:
                if p["user_id"] == "nv001" and p["path"] == "finance/public-reports":
                    p["level"] = "write"
        r = await _reply(f, f"XÁC NHẬN {receipt.nonce}")
    assert r.status == "S_ESCALATED" and not f.h.executor.calls and f.h.approvals.count(f.parent) == 0
