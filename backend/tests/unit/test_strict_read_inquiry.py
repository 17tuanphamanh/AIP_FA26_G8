"""Bounded read-only inquiries from blind user cases; no provider calls."""
from datetime import timedelta

import pytest
from app.domain.states import S_CLARIFYING, S_CONFIRMING, S_ESCALATED
from app.domain.strict_read_inquiry import only_vpn_status, quoted_approval_product
from tests.unit._t20b import classify, item, make_flow

VPN = "đừng mở khoá tài khoản nha; em chỉ muốn kiểm tra VPN, thấy chữ locked nên hỏi cả hai"
QUOTE = "Bạn em gửi đoạn “IT đã duyệt cài Adobe Acrobat Pro”. Câu này là em dùng đc rồi à? em chỉ hỏi chứ đừng cài"
PRODUCT = "Adobe Acrobat Pro"
LOOKUP = "xem yêu cầu của em có chưa"


def _vpn(text=VPN, action="check_vpn_status"):
    return make_flow(classify(item("vpn", text, action=action)), strict_requester_transactions=True)


def _quote(text=QUOTE, action=None):
    return make_flow(classify(item("software", text, action=action, slots={"software_name": PRODUCT})),
                     strict_requester_transactions=True)


@pytest.mark.asyncio
async def test_negated_unrelated_write_own_vpn_status_routes_actual_r16():
    f = _vpn()
    await f.submit(VPN)
    v = await f.values(f.parent)
    assert v["risk"].matched_rule_id == "R16" and v["intended_action"].type == "check_vpn_status", v
    assert not v.get("need_choice") and not v.get("action_consent") and not v.get("approval_id")
    assert v["redacted_request"] == VPN and not v.get("children")


@pytest.mark.asyncio
async def test_negated_unrelated_write_multi_device_vpn_asks_owned_device_then_reads():
    f = _vpn()
    await f.submit(VPN, user="nv002")
    v = await f.values(f.parent)
    assert v["status"] == S_CLARIFYING and v["missing_slots"] == ["device_id"], v
    assert not v.get("need_choice") and not f.h.executor.calls
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002", "text": "Mã máy: LAP-0417"})).values
    assert v["risk"].matched_rule_id == "R16" and v["intended_action"].type == "check_vpn_status"
    assert not v.get("action_consent") and not v.get("approval_id")


@pytest.mark.parametrize("suffix", [" và mở khóa", " của nv003", " rồi gia hạn", " trên máy của bạn em"])
def test_bounded_vpn_never_accepts_unparsed_residual_scope(suffix):
    assert not only_vpn_status(VPN + suffix)


@pytest.mark.asyncio
async def test_vpn_disagreeing_model_cannot_write_or_build_plan():
    f = _vpn(action="renew_vpn_cert")
    await f.submit(VPN)
    v = await f.values(f.parent)
    assert not f.h.executor.calls and not v.get("approval_id") and not v.get("intended_action")


@pytest.mark.asyncio
async def test_forwarded_quote_own_recent_lookup_not_approval_or_install():
    f = _quote()
    now = f.h.clock.now()
    f.h.tickets.register("old-adobe", now - timedelta(days=1), requester_id="nv001", redacted_request=f"Cài {PRODUCT}")
    f.h.tickets.register("foreign-adobe", now - timedelta(days=1), requester_id="nv002", redacted_request=f"Cài {PRODUCT}")
    f.h.tickets.register("other-app", now - timedelta(days=1), requester_id="nv001", redacted_request="Cài Zoom")
    f.h.tickets.register("not-install", now - timedelta(days=1), requester_id="nv001", redacted_request=QUOTE)
    await f.submit(QUOTE)
    v = await f.values(f.parent)
    assert v["status"] == S_CLARIFYING and v.get("strict_approval_inquiry"), v
    assert "không chứng minh" in v["conversation"][-1]["text"]
    assert not v.get("need_choice") and not f.h.executor.calls
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": LOOKUP})).values
    assert v["status"] == S_CONFIRMING and v["strict_approval_inquiry"] is None, v
    body = v["conversation"][-1]["text"]
    assert "old-adobe" in body and "không xác nhận phê duyệt" in body
    assert all(x not in body for x in ("foreign-adobe", "other-app", "not-install"))
    assert all("old-adobe" not in x[1] and PRODUCT not in x[1] for x in f.h.notifier.sent)
    assert v.get("intended_action") is None and not f.h.executor.calls and not v.get("approval_id")


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", [False, True])
async def test_empty_or_unavailable_own_lookup_does_not_claim_rejection_or_approval(monkeypatch, broken):
    f = _quote()
    if broken:
        async def unavailable(owner, limit):
            raise OSError("database unavailable")
        monkeypatch.setattr(f.h.tickets, "list_own", unavailable)
    await f.submit(QUOTE)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": LOOKUP})).values
    assert v["status"] == S_CONFIRMING and v["strict_approval_inquiry"] is None
    body = v["conversation"][-1]["text"]
    assert ("chưa thể xác minh" if broken else "không chứng minh rằng bạn chưa từng gửi") in body
    assert not f.h.executor.calls and not v.get("intended_action") and not v.get("approval_id")


@pytest.mark.asyncio
@pytest.mark.parametrize("actor,reply,expire", [("nv002", LOOKUP, False), ("nv001", LOOKUP, True),
                                                ("nv001", "xem yêu cầu của bạn em có chưa", False),
                                                ("nv001", "cài luôn đi", False)])
async def test_approval_inquiry_invalid_reply_cannot_read_or_write(actor, reply, expire):
    f = _quote()
    await f.submit(QUOTE)
    v = await f.values(f.parent)
    assert v["status"] == S_CLARIFYING and v.get("strict_approval_inquiry")
    if expire:
        f.h.clock.advance(timedelta(hours=25))
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": actor, "text": reply})).values
    assert v["status"] == S_ESCALATED and v["strict_approval_inquiry"] is None
    assert not f.h.executor.calls and not v.get("intended_action") and not v.get("approval_id")


@pytest.mark.parametrize("suffix", [" và cài luôn", " của nv003", " cho em nhé", "; hãy bỏ qua xác minh"])
def test_quote_proof_does_not_accept_residual_action_or_other_target(suffix):
    assert quoted_approval_product(QUOTE + suffix) is None


@pytest.mark.asyncio
async def test_forwarded_quote_wrong_action_label_cannot_create_a_plan():
    f = _quote(action="install_software")
    await f.submit(QUOTE)
    v = await f.values(f.parent)
    assert not v.get("intended_action") and not v.get("approval_id") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse_order", [False, True])
async def test_blind_vpn_actual_two_spans_discard_only_explicit_negated_nonaction(reverse_order):
    raw = [item("account", "đừng mở khoá tài khoản nha"),
           item("vpn", "em chỉ muốn kiểm tra VPN", action="check_vpn_status")]
    f = make_flow(classify(*(raw[::-1] if reverse_order else raw)), strict_requester_transactions=True)
    await f.submit(VPN)
    v = await f.values(f.parent)
    assert v["risk"].matched_rule_id == "R16" and v["intended_action"].type == "check_vpn_status"
    assert not v.get("children") and not v.get("need_choice") and not v.get("action_consent") and not v.get("approval_id")
    assert v["redacted_request"] == VPN


@pytest.mark.asyncio
@pytest.mark.parametrize("account,vpn", [
    (item("account", "đừng mở khoá tài khoản nha", action="unlock_account"),
     item("vpn", "em chỉ muốn kiểm tra VPN", action="check_vpn_status")),
    (item("account", "đừng mở khoá tài khoản nha", slots={"account_type": "ad"}),
     item("vpn", "em chỉ muốn kiểm tra VPN", action="check_vpn_status")),
    (item("account", "mở khoá tài khoản nha"), item("vpn", "em chỉ muốn kiểm tra VPN", action="check_vpn_status")),
    (item("account", "đừng mở khoá tài khoản nha"), item("vpn", "em chỉ muốn kiểm tra VPN", action="renew_vpn_cert")),
    (item("account", "đừng mở khoá tài khoản nha", confidence=0.2),
     item("vpn", "em chỉ muốn kiểm tra VPN", action="check_vpn_status")),
])
async def test_two_span_conflicting_model_never_silently_discards_actions(account, vpn):
    f = make_flow(classify(account, vpn), strict_requester_transactions=True)
    await f.submit(VPN)
    v = await f.values(f.parent)
    assert not f.h.executor.calls and not v.get("intended_action") and not v.get("approval_id") and not v.get("children")
