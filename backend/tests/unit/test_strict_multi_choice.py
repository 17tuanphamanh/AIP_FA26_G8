"""Strict: authenticated selection of exactly one of two proven self-actions."""
from datetime import timedelta

import pytest
from app.api import events
from app.api.events import FeedRow
from app.domain.requester_choice import read_action_consent
from app.domain.states import S_CLARIFYING, S_ESCALATED
from app.domain.strict_multi import read_strict_multi_choice
from tests.unit._t20b import classify, item, make_flow
from tests.unit.test_sse_events import _epoch

RESET = "Đặt lại mật khẩu AD"
ZOOM = "cài Zoom trên máy LAP-0342"
TEXT = f"{RESET} và {ZOOM}"


def _reset(span=RESET, **extra):
    return item("account", span, action="reset_password", slots={"account_type": "ad"}, **extra)


def _zoom(span=ZOOM, **extra):
    return item("software", span, action="install_software", slots={"software_name": "Zoom", "device_id": "LAP-0342"}, **extra)


def _flow(second=None, *, strict=True):
    scripts = [classify(_reset(), _zoom())]
    if second is not None:
        scripts.append(second)
    return make_flow(scripts, strict_requester_transactions=strict)


async def _choose(f, number, *, actor="nv001", text=None, original=TEXT):
    initial = await f.values(f.parent)
    record = read_strict_multi_choice(initial["strict_multi_choice"])
    assert record is not None and record.original_request == original and record.selected is None
    assert initial["status"] == S_CLARIFYING and not initial.get("children") and not f.h.executor.calls
    reply = text if text is not None else f"CHỌN {number} {record.nonce}"
    return (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": actor, "text": reply})).values


@pytest.mark.asyncio
async def test_selection_literals_and_nonce_stay_inside_ticket_not_external_notification():
    f = _flow()
    await f.submit(TEXT)
    v = await f.values(f.parent)
    record = read_strict_multi_choice(v["strict_multi_choice"])
    assert record is not None
    assert v["conversation"][-1]["text"] == record.prompt()
    sent = f.h.notifier.sent
    assert sent == [(f.parent, "Bạn có hai việc. Mở yêu cầu để chọn một việc.", "answer")]
    assert all(value not in sent[0][1] for value in (RESET, ZOOM, "LAP-0342", record.nonce))


@pytest.mark.asyncio
@pytest.mark.parametrize("number", [1, 2])
async def test_selected_exact_segment_rescreens_and_requires_separate_transaction_confirmation(number):
    # Seed Zoom is already installed; use the existing uninstalled R11 product.
    install = "cài 7-Zip trên máy LAP-0342"
    text = f"{RESET} và {install}"
    software = item("software", install, action="install_software",
                    slots={"software_name": "7-Zip", "device_id": "LAP-0342"})
    wanted = _reset() if number == 1 else software
    f = make_flow([classify(_reset(), software), classify(wanted)], strict_requester_transactions=True)
    await f.submit(text)
    v = await _choose(f, number, original=text)
    selected = read_strict_multi_choice(v["strict_multi_choice"])
    assert selected is not None and selected.selected == number and selected.original_request == text
    assert v["redacted_request"] == (RESET if number == 1 else install)
    assert not v.get("children") and not f.h.executor.calls
    assert len(f.gw.llm.calls_for("b02_injection_judge")) == 2
    assert len(f.gw.llm.calls_for("b03_classify")) == 2
    assert v["intended_action"].type == wanted["action_hint"]
    assert v["status"] == S_CLARIFYING and v.get("action_consent")
    # The choice is never the separate canonical operation confirmation.
    receipt = read_action_consent(v["action_consent"])
    assert receipt is not None and receipt.selected is None
    assert receipt.nonce != selected.nonce
    confirmed = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001",
                                                           "text": f"XÁC NHẬN {receipt.nonce}"})).values
    assert sum(f.h.executor.calls.values()) == 1
    assert confirmed["intended_action"].type == wanted["action_hint"]
    assert not confirmed.get("children")


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,actor", [("Làm cả hai", "nv001"), ("CHỌN 1", "nv001"),
                                        ("CHỌN 1 deadbeefdead", "nv001"), ("{valid}", "nv002")])
async def test_invalid_choice_never_builds_or_approves_old_scope(reply, actor):
    f = _flow()
    await f.submit(TEXT)
    nonce = (await f.values(f.parent))["strict_multi_choice"]["nonce"]
    reply = reply.replace("{valid}", f"CHỌN 1 {nonce}")
    v = await _choose(f, 1, actor=actor, text=reply)
    assert v["status"] == S_ESCALATED and not v.get("strict_multi_choice")
    assert not v.get("children") and not v.get("intended_action")
    assert not v.get("approval_id") and not f.h.executor.calls
    assert len(f.gw.llm.calls_for("b03_classify")) == 1


@pytest.mark.asyncio
async def test_expiry_never_rescreens_or_creates_plan():
    f = _flow()
    await f.submit(TEXT)
    f.h.clock.advance(timedelta(hours=25))
    v = await _choose(f, 1)
    assert v["status"] == S_ESCALATED and not v.get("strict_multi_choice") and not f.h.executor.calls


@pytest.mark.asyncio
async def test_reclassification_disagreement_stops_before_mode_or_plan():
    f = _flow(classify(_zoom()))
    await f.submit(TEXT)
    v = await _choose(f, 1)
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "scope_revision_ambiguous"
    assert not v.get("need_choice") and not v.get("intended_action") and not f.h.executor.calls


@pytest.mark.asyncio
async def test_sticky_choice_survives_process_flag_downgrade_without_bypassing_consent():
    f = _flow(classify(_reset()))
    await f.submit(TEXT)
    f.h.strict_requester_transactions = False
    f.h.restart()
    v = await _choose(f, 1)
    assert v["strict_transaction_required"] is True and v.get("action_consent")
    assert not f.h.executor.calls and not v.get("children")


@pytest.mark.asyncio
async def test_old_selection_nonce_cannot_confirm_operation():
    f = _flow(classify(_reset()))
    await f.submit(TEXT)
    v = await _choose(f, 1)
    chosen = read_strict_multi_choice(v["strict_multi_choice"])
    assert chosen is not None
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001",
                                                  "text": f"CHỌN 1 {chosen.nonce}"})).values
    assert not f.h.executor.calls and not v.get("approval_id")


@pytest.mark.asyncio
@pytest.mark.parametrize("text,first,second", [
    (TEXT, _reset("Đặt lại mật khẩu"), _zoom()),
    (TEXT, _reset(), item("software", ZOOM, action="install_software",
                         slots={"software_name": "Teams", "device_id": "LAP-0342"})),
    (f"{RESET} và {ZOOM}, chỉ cần hướng dẫn", _reset(), _zoom()),
    (f"Không {RESET} và {ZOOM}", _reset(), _zoom()),
    (f"{RESET} và cài Zoom cho nv003", _reset(), item("software", "cài Zoom cho nv003",
                                                   action="install_software", slots={"software_name": "Zoom"})),
    (f"{RESET} và chơi game", _reset(), item("out_of_scope", "chơi game")),
    (TEXT, item("account", RESET, action="reset_password", slots={"account_type": "ad"}, confidence=0.2), _zoom()),
])
async def test_only_two_independently_matching_self_actions_offer_choice(text, first, second):
    f = make_flow(classify(first, second), strict_requester_transactions=True)
    await f.submit(text)
    v = await f.values(f.parent)
    assert not v.get("strict_multi_choice") and not v.get("children") and not f.h.executor.calls


@pytest.mark.asyncio
async def test_model_may_omit_polite_suffix_only_if_same_direct_proof():
    text = f"{RESET} và cài Zoom giúp tôi"
    f = make_flow(classify(_reset(), item("software", "cài Zoom", action="install_software",
                                        slots={"software_name": "Zoom"})), strict_requester_transactions=True)
    await f.submit(text)
    v = await f.values(f.parent)
    assert v["status"] == S_CLARIFYING and v.get("strict_multi_choice")
    assert "tạo yêu cầu mới" in v["conversation"][-1]["text"] and not f.h.executor.calls


def test_sse_multi_question_and_domain_specific_results_cannot_cross_ordinals():
    at = _epoch()
    convo = [
        {"role": "assistant", "kind": "question", "origin": "strict_multi_choice", "text": "choose"},
        {"role": "assistant", "kind": "question", "origin": "smart_scope_hint", "text": "device"},
        {"role": "assistant", "kind": "question", "origin": "triage", "text": "triage"},
        {"role": "assistant", "kind": "result", "origin": "strict_unlock_not_needed", "text": "unlocked"},
        {"role": "assistant", "kind": "result", "text": "executed"},
        {"role": "assistant", "kind": "rejection", "origin": "access_limit_verified", "text": "max90"},
        {"role": "assistant", "kind": "rejection", "text": "denied"},
    ]
    expected = [("B3", "strict_multi_choice_asked", "choose"), ("B11", "asked", "device"),
                ("B3", "triage_asked", "triage"), ("B11", "strict_unlock_not_needed", "unlocked"),
                ("B18", "executed_ok", "executed"), ("B11", "access_limit_verified", "max90"),
                ("B16", "rejected", "denied")]
    for step, event, text in expected:
        row = FeedRow(1, "T1", step, event, None, at, ordinal=1, total=1)
        assert events.pick_message(convo, row)["text"] == text
