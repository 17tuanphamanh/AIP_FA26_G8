"""B10 low confidence never authorizes action: exact owner-bound mode selection."""

from datetime import timedelta

import pytest
from app.core.clock import FakeClock
from app.domain.requester_choice import NeedChoice
from app.domain.states import S_CLARIFYING, S_CONFIRMING, S_ESCALATED, S_RETRIEVING
from app.graph.late_event import LateEvent, deliver_event
from app.llm.providers.scripted import Reply
from tests.fakes.graph import GraphHarness
from tests.fakes.identity import REQUESTER, SESSION
from tests.fakes.kb_index import fixture_rag
from tests.fakes.llm import make_gateway
from tests.fixtures.llm.vpn import vpn_scripts
from tests.unit.test_b10_symptom import _env, _node, _state
from tests.unit.test_kiem_thu_1711 import STATUS_Q

pytestmark = pytest.mark.asyncio
TEXT = "VPN công ty dùng cổng nào?"


async def setup(
    *, confidence: float = 0.01, enabled: bool = True, need: str = "action"
):
    clock = FakeClock()
    scripts = vpn_scripts(need="action")
    scripts["b10_need_type"] = [Reply({"type": need, "confidence": confidence})]
    gw = make_gateway(scripts, clock=clock)
    h = GraphHarness(
        clock=clock,
        nodes="real",
        llm=gw.client,
        rag=await fixture_rag(["KB-VPN-001#v1#1"], clock),  # type: ignore[arg-type]
        enable_requester_choice=enabled,
    )
    v = (await h.submit_as("t1", SESSION, text=TEXT)).values
    return h, gw, v


async def test_low_confidence_action_can_be_explicitly_corrected_to_info() -> None:
    h, gw, v = await setup()
    assert v["status"] == S_CLARIFYING
    assert v.get("intended_action") is None and not h.executor.calls
    pending = NeedChoice.model_validate(v["need_choice"])
    assert "Bạn muốn được hướng dẫn hay thực hiện?" in v["conversation"][-1]["text"]
    h.restart()  # durable choice/checkpoint, not a transient Python variable
    r = await deliver_event(
        h.runner,
        "t1",
        S_CLARIFYING,
        {
            "kind": "user_reply",
            "text": f"HƯỚNG DẪN {pending.nonce}",
            "actor_id": REQUESTER,
        },
    )
    assert r.values["status"] == S_CONFIRMING and r.values["need_type"] == "info"
    assert r.values["redacted_request"] == TEXT
    assert r.values.get("need_choice") is None and not h.executor.calls
    assert len(gw.llm.calls_for("b10_need_type")) == 1
    assert len(gw.llm.calls_for("b10_answer")) == 1


@pytest.mark.parametrize(
    "reply", ["ừ", "THỰC HIỆN", "THỰC HIỆN 000000000000", "HƯỚNG DẪN và THỰC HIỆN"]
)
async def test_unbound_or_ambiguous_reply_fails_closed(reply: str) -> None:
    h, gw, v = await setup()
    assert v["status"] == S_CLARIFYING
    r = await deliver_event(
        h.runner,
        "t1",
        S_CLARIFYING,
        {
            "kind": "user_reply",
            "text": reply,
            "actor_id": REQUESTER,
        },
    )
    assert (r.values["status"], r.values["exit_code"]) == (S_ESCALATED, "E4")
    assert not h.executor.calls and gw.llm.calls_for("b11_extract_slots") == []


@pytest.mark.parametrize("bad", ["actor", "expiry", "timeout"])
async def test_owner_expiry_and_timeout(bad: str) -> None:
    h, _, v = await setup()
    pending = NeedChoice.model_validate(v["need_choice"])
    if bad in {"expiry", "timeout"}:  # a timeout before the receipt expires is a late event, not an outcome
        h.clock.advance(timedelta(hours=25))
    event = {
        "kind": "user_reply",
        "text": f"THỰC HIỆN {pending.nonce}",
        "actor_id": "somebody_else" if bad == "actor" else REQUESTER,
    }
    if bad == "timeout":
        event = {"kind": "timeout"}
    r = await deliver_event(h.runner, "t1", S_CLARIFYING, event)
    assert (r.values["status"], r.values["exit_code"]) == (S_ESCALATED, "E4")
    assert not h.executor.calls


async def test_early_timeout_is_a_late_event_and_keeps_the_question_open() -> None:
    h, _, _ = await setup()
    with pytest.raises(LateEvent):
        await deliver_event(h.runner, "t1", S_CLARIFYING, {"kind": "timeout"}, source="worker")
    snap = await h.runner.snapshot("t1")
    assert snap.values["status"] == S_CLARIFYING and snap.next == ("clarify_wait",)


@pytest.mark.parametrize("selected", ["action", "info"])
@pytest.mark.parametrize("action", [None, "check_vpn_status", "renew_vpn_cert"])
async def test_selected_action_keeps_a_status_question_read_only(selected: str, action: str | None) -> None:
    """Choosing ACTION for "còn hạn không" runs the read-only check, never a guessed renewal."""
    h, gw = _env()
    receipt = NeedChoice.open("t1", "nv003", "T0", h.clock.now() + timedelta(hours=24))
    slots = {"device_id": "LAP-0501"} | ({"action": action} if action else {})
    out = await _node(h, _state(
        redacted_request=STATUS_Q, slots=slots,
        need_choice=receipt.model_copy(update={"selected": selected}).model_dump(mode="json"),
    ), enable_requester_choice=True)
    assert gw.llm.calls_for("b10_need_type") == [] and out["need_choice"] is None
    if selected == "info":
        assert (out["status"], out["need_type"]) == (S_CONFIRMING, "info")
        assert out["requester_confirm_required"] is False
        return
    assert (out["status"], out["next"]) == (S_RETRIEVING, "b11_slots")
    assert out["slots"] == {"device_id": "LAP-0501", "action": "check_vpn_status"}
    assert gw.llm.calls_for("b10_answer") == [] and h.notifier.sent == []


@pytest.mark.parametrize(("confidence", "enabled"), [(0.6, True), (0.01, False)])
async def test_threshold_and_default_unchanged(
    confidence: float, enabled: bool
) -> None:
    h, _, v = await setup(confidence=confidence, enabled=enabled, need="info")
    assert v["status"] == S_CONFIRMING and v["need_type"] == "info"
    assert not h.executor.calls
