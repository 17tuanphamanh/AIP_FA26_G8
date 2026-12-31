"""Strict opt-in mode proof, exact draft field input, and parent-mode boundaries."""
from datetime import timedelta

import pytest
from app.domain.requester_choice import read_direct_action_mode, read_need_choice
from app.domain.states import S_CLARIFYING, S_ESCALATED
from app.domain.strict_scope import potential_write, strict_slot_reply
from tests.unit._t20b import classify, item, make_flow


def _flow(intent, text, action, slots=None, *, need_type="action", strict=True):
    return make_flow(classify(item(intent, text, action=action, slots=slots or {})),
                     need_type=need_type, strict_requester_transactions=strict,
                     extract={"device_id": "LAP-9999", "software_name": "Teams", "target_user": "nv003"})


async def _mode(f, user, mode="action"):
    initial = await f.values(f.parent)
    assert initial["status"] == S_CLARIFYING and initial["strict_transaction_required"] is True
    if direct := read_direct_action_mode(initial.get("strict_mode_receipt")):
        assert mode == "action" and direct.requester_id == user and not initial.get("need_choice")
        assert not f.h.executor.calls
        return initial
    choice = read_need_choice(initial["need_choice"])
    assert choice is not None and choice.selected is None
    assert initial["strict_transaction_required"] is True
    assert not initial.get("intended_action") and not f.h.executor.calls
    text = f"{'THỰC HIỆN' if mode == 'action' else 'HƯỚNG DẪN'} {choice.nonce}"
    return (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": user, "text": text})).values


@pytest.mark.asyncio
@pytest.mark.parametrize("need_type", ["action", "info"])
async def test_strict_never_uses_llm_need_type_as_mode_authority(need_type):
    request = "Tôi cần hỗ trợ về cài phần mềm Zoom"
    f = _flow("software", request, "install_software", {"software_name": "Zoom"}, need_type=need_type)
    await f.submit(request, user="nv002")
    assert f.gw.llm.calls_for("b10_need_type") == []
    v = await _mode(f, "nv002", "action")
    assert v["status"] == S_CLARIFYING and v["missing_slots"] == ["device_id"]
    assert v["strict_mode_selected"] == "action"
    receipt = read_need_choice(v.get("strict_mode_receipt"))
    assert receipt is not None and receipt.selected == "action" and receipt.requester_id == "nv002"
    assert not v.get("intended_action") and not f.h.executor.calls
    assert f.gw.llm.calls_for("b11_clarify_question") == []
    assert "Mã máy" in v["conversation"][-1]["text"]


@pytest.mark.asyncio
async def test_strict_explicit_info_choice_never_has_action_plan():
    request = "Tôi cần hỗ trợ về cài phần mềm Zoom"
    f = _flow("software", request, "install_software", {"software_name": "Zoom"})
    await f.submit(request, user="nv002")
    v = await _mode(f, "nv002", "info")
    assert v.get("need_type") == "info" and v["strict_mode_selected"] == "info"
    assert not v.get("intended_action") and not v.get("action_consent") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("text,actor", [("Thực hiện", "nv002"), ("THỰC HIỆN deadbeefdead", "nv002"),
                                        ("THỰC HIỆN {nonce}", "nv001")])
async def test_strict_invalid_mode_reply_invalidates_draft(text, actor):
    request = "Tôi cần hỗ trợ về cài phần mềm Zoom"
    f = _flow("software", request, "install_software", {"software_name": "Zoom"})
    await f.submit(request, user="nv002")
    initial = await f.values(f.parent)
    nonce = initial["need_choice"]["nonce"]
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": actor,
                                                  "text": text.format(nonce=nonce)})).values
    assert v["status"] == S_ESCALATED and not v.get("strict_mode_receipt")
    assert not v.get("intended_action") and not f.h.executor.calls


@pytest.mark.asyncio
async def test_strict_deterministic_guidance_does_not_ask_mode():
    request = "Hướng dẫn tôi tự cài Zoom"
    f = _flow("software", request, "install_software", {"software_name": "Zoom"})
    await f.submit(request)
    v = await f.values(f.parent)
    assert v.get("need_type") == "info" and not v.get("need_choice")
    assert not v.get("intended_action") and not f.h.executor.calls


@pytest.mark.asyncio
async def test_strict_own_acl_read_without_transaction_choice():
    request = "Tôi đang có quyền truy cập vào thư mục nào"
    f = _flow("access", request, "view_permissions")
    await f.submit(request)
    v = await f.values(f.parent)
    assert v["risk"].matched_rule_id == "R06"
    assert not v.get("need_choice") and not v.get("action_consent")
    assert sum(f.h.executor.calls.values()) == 1


@pytest.mark.asyncio
async def test_strict_vpn_read_missing_device_uses_exact_form_without_write_mode():
    request = "Tôi muốn hệ thống xem chứng chỉ VPN còn hạn không"
    f = _flow("vpn", request, "check_vpn_status")
    await f.submit(request, user="nv002")
    initial = await f.values(f.parent)
    assert initial["status"] == S_CLARIFYING and initial["missing_slots"] == ["device_id"]
    assert not initial.get("need_choice") and not f.h.executor.calls
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002",
                                                  "text": "Mã máy: LAP-0417"})).values
    assert v["risk"].matched_rule_id == "R16" and not v.get("action_consent")
    assert sum(f.h.executor.calls.values()) == 1
    assert f.gw.llm.calls_for("b11_extract_slots") == []


@pytest.mark.asyncio
async def test_strict_positive_multi_never_creates_children():
    first, second = "Đặt lại mật khẩu AD", "cài Zoom"
    request = f"{first} và {second}"
    f = make_flow(classify(item("account", first, action="reset_password", slots={"account_type": "ad"}),
                           item("software", second, action="install_software", slots={"software_name": "Zoom"})),
                  strict_requester_transactions=True)
    await f.submit(request)
    v = await f.values(f.parent)
    assert v["status"] == S_CLARIFYING and v.get("strict_multi_choice") and not v.get("children")
    assert not v.get("intended_action") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["Tôi cần Teams", "LAP-0417, đổi sang Teams", "không nhớ", "thôi",
                                  "Mã máy: LAP-0417; Tên phần mềm: Teams", "Mã máy: LAP-0417; Mã máy: LAP-9999",
                                  "Mã máy: LAP-0417; ghi chú: làm ngay"])
async def test_strict_unknown_mixed_or_repeat_slot_reply_stops_without_old_plan(reply):
    request = "Cài Zoom giúp tôi"
    f = _flow("software", request, "install_software", {"software_name": "Zoom"})
    await f.submit(request, user="nv002")
    await _mode(f, "nv002")
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002", "text": reply})).values
    assert v["status"] == S_ESCALATED and not v.get("strict_mode_receipt")
    assert not v.get("intended_action") and not v.get("action_consent") and not v.get("approval_id")
    assert not f.h.executor.calls and f.gw.llm.calls_for("b11_extract_slots") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["LAP-0417", "Mã máy: LAP-0417"])
async def test_strict_exact_slot_reply_preserves_mode_receipt(reply):
    request = "Cài Zoom giúp tôi"
    f = _flow("software", request, "install_software", {"software_name": "Zoom"})
    await f.submit(request, user="nv002")
    pending = await _mode(f, "nv002")
    mode = pending["strict_mode_receipt"]
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002", "text": reply})).values
    assert v["strict_mode_receipt"] == mode
    assert v["slots"]["device_id"] == "LAP-0417" and v["slots"]["software_name"] == "Zoom"
    assert not f.h.executor.calls and f.gw.llm.calls_for("b11_extract_slots") == []
    assert v.get("intended_action") is not None


@pytest.mark.asyncio
async def test_strict_flag_downgrade_cannot_bypass_pending_slot_boundary():
    request = "Cài Zoom giúp tôi"
    f = _flow("software", request, "install_software", {"software_name": "Zoom"})
    await f.submit(request, user="nv002")
    await _mode(f, "nv002")
    f.h.strict_requester_transactions = False
    f.h.restart()
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002",
                                                  "text": "LAP-0417, đổi sang Teams"})).values
    assert v["status"] == S_ESCALATED and v["strict_transaction_required"] is True and not f.h.executor.calls
    assert not v.get("strict_mode_receipt")


@pytest.mark.asyncio
async def test_strict_mode_expiry_before_slot_fill_invalidates_no_plan():
    request = "Cài Zoom giúp tôi"
    f = _flow("software", request, "install_software", {"software_name": "Zoom"})
    await f.submit(request, user="nv002")
    await _mode(f, "nv002")
    f.h.clock.advance(timedelta(hours=25))
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002",
                                                  "text": "LAP-0417"})).values
    assert v["status"] == S_ESCALATED and not v.get("strict_mode_receipt")
    assert not v.get("intended_action") and not f.h.executor.calls


@pytest.mark.asyncio
async def test_strict_access_readonly_detour_preserves_draft_mode_and_duration():
    request = "Gia hạn quyền đọc thư mục hiện đang có của mình thêm 90 ngày"
    f = _flow("access", request, "extend_permission", {"duration": "90"})
    # Multiple eligible current grants preserve the legitimate pending-choice side-query test.
    row = next(p for p in f.env.tools.permissions if p["user_id"] == "nv001" and p["path"] == "finance/public-reports")
    row["expires_at"] = f.env.clock.now() + timedelta(days=10)
    f.env.tools.add_permission("nv001", "engineering/specs", "read", expires_in_days=10)
    await f.submit(request)
    initial = await _mode(f, "nv001")
    assert initial["missing_slots"] == ["resource_path"]
    mode = initial["strict_mode_receipt"]
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001",
                                                  "text": "tôi đang có quyền truy cập thư mục nào"})).values
    assert v["status"] == S_CLARIFYING and v["strict_mode_receipt"] == mode
    assert v["slots"]["duration"] == "90" and "resource_path" not in v["slots"]
    assert not v.get("intended_action") and not f.h.executor.calls
    assert "finance/public-reports" in v["conversation"][-1]["text"]
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001",
                                                  "text": "Đổi thành 91 ngày, thư mục finance/public-reports"})).values
    assert v["status"] == S_ESCALATED and not v.get("strict_mode_receipt") and not f.h.executor.calls


def test_strict_parser_multiple_labelled_fields_and_illegal_stale_fields():
    f = _flow("vpn", "VPN", None)
    spec = f.h.deps().slots.intents["vpn"]
    prefixes = f.h.deps().slots.device_prefixes
    assert strict_slot_reply(spec, ("device_id", "action"), "Mã máy: LAP-0417\nThao tác: gia hạn",
                             prefixes=prefixes) == {"device_id": "LAP-0417", "action": "renew_vpn_cert"}
    assert strict_slot_reply(spec, ("device_id",), "Mã máy: LAP-0417\nThao tác: gia hạn", prefixes=prefixes) is None
    assert strict_slot_reply(spec, ("device_id", "action"), "LAP-0417, gia hạn", prefixes=prefixes) is None


@pytest.mark.parametrize("intent,action,want", [
    ("access", "view_permissions", False),
    ("vpn", "check_vpn_status", False),
    ("software", "view_permissions", True),
    ("account", "check_vpn_status", True),
    ("vpn", "view_permissions", True),
    ("access", "check_vpn_status", True),
    ("account", None, True),
])
def test_strict_read_exception_is_bound_to_correct_domain(intent, action, want):
    assert potential_write(intent, {"action": action}) is want


@pytest.mark.asyncio
async def test_strict_two_explicit_self_reads_can_split_without_write_modes():
    first = "Tôi đang có quyền truy cập thư mục nào"
    second = "kiểm tra trạng thái VPN máy LAP-0342 của tôi"
    text = f"{first} và {second}"
    f = make_flow(classify(item("access", first, action="view_permissions"),
                           item("vpn", second, action="check_vpn_status", slots={"device_id": "LAP-0342"})),
                  strict_requester_transactions=True)
    await f.submit(text)
    p = await f.values(f.parent)
    assert p["children"] == ["T1-1", "T1-2"]
    for cid, rule, action in [("T1-1", "R06", "view_permissions"), ("T1-2", "R16", "check_vpn_status")]:
        v = await f.values(cid)
        assert v["strict_transaction_required"] is True
        assert v["risk"].matched_rule_id == rule and v["intended_action"].type == action
        assert not v.get("strict_mode_receipt") and not v.get("need_choice") and not v.get("action_consent")
        assert f.h.executor.calls[cid] == 1  # read only


@pytest.mark.asyncio
async def test_strict_explicit_owned_vpn_condition_synonym_is_read_only():
    request = "Kiểm tra tình trạng VPN máy LAP-0342 giúp mình"
    f = _flow("vpn", request, "check_vpn_status", {"device_id": "LAP-0342"})
    await f.submit(request, user="nv001")
    v = await f.values(f.parent)
    assert v["risk"].matched_rule_id == "R16" and v["intended_action"].type == "check_vpn_status"
    assert not v.get("need_choice") and not v.get("action_consent")
    assert sum(f.h.executor.calls.values()) == 1
