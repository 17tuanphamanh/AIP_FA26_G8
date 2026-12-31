"""Independent static review counterexamples, reproduced through real nodes with scripted providers."""
import unicodedata

import pytest
from app.domain.access_reply import bounded_access_reply
from app.domain.states import S_CLARIFYING, S_ESCALATED
from app.graph.nodes.b10_route import (
    access_current_permissions_question,
    vpn_status_needs_device,
)
from tests.unit._t20b import classify, item, make_flow
from tests.unit.test_access_sidequery import FOLDER


@pytest.mark.parametrize("old,clean,text", [
    ({"action": "grant_permission", "resource_path": FOLDER, "permission_level": "write"},
     {"duration": "30"}, "30 ngày, đừng ghi"),
    ({"action": "grant_permission", "resource_path": FOLDER, "permission_level": "write"},
     {"duration": "30"}, "30 ngày để đọc tài liệu thôi"),
    ({"action": "grant_permission", "resource_path": FOLDER, "permission_level": "read"},
     {"duration": "30"}, f"30 ngày, đừng dùng thư mục {FOLDER}"),
    ({"action": "grant_permission", "resource_path": FOLDER, "duration": "30"},
     {"permission_level": "read"}, "đọc, đừng 30 ngày"),
    ({"action": "grant_permission", "resource_path": FOLDER, "duration": "30"},
     {"permission_level": "write"}, "đừng ghi"),
    ({"resource_path": FOLDER, "permission_level": "write"},
     {"duration": "30"}, "30 ngày, không phải ghi mà đọc"),
    ({"action": "grant_permission", "resource_path": FOLDER, "permission_level": "write"},
     {"duration": "30"}, "30 ngay, dung ghi"),
])
def test_review_exact_and_nfd_no_stale_scope(old, clean, text):
    state = {"intent": "access", "slots": old, "missing_slots": list(clean)}
    assert not bounded_access_reply(state, clean, text)
    assert not bounded_access_reply(state, clean, unicodedata.normalize("NFD", text))


@pytest.mark.parametrize("text", [
    f"Đúng thư mục {FOLDER}", f"Đúng là thư mục {FOLDER}", f"Dùng thư mục {FOLDER}",
    f"Đội tôi dùng {FOLDER}",
    f"{FOLDER}, dùng 90 ngày như đã nói",
    f"{FOLDER}, cần dùng 90 ngày ạ",
])
def test_accented_affirmative_neutral_keeps_ordinary_path_reply(text):
    state = {"intent": "access", "slots": {"action": "extend_permission", "duration": "90"}}
    assert bounded_access_reply(state, {"resource_path": FOLDER}, text)


@pytest.mark.parametrize("old,clean,text,utterance,action", [
    ({"resource_path": FOLDER, "permission_level": "write"}, {"duration": "30"},
     "30 ngày, đừng ghi", f"Cấp quyền ghi thư mục {FOLDER}", "grant_permission"),
    ({"resource_path": FOLDER, "permission_level": "write"}, {"duration": "30"},
     "30 ngày để đọc tài liệu thôi", f"Cấp quyền ghi thư mục {FOLDER}", "grant_permission"),
    ({"resource_path": FOLDER, "permission_level": "read"}, {"duration": "30"},
     f"30 ngày, đừng dùng thư mục {FOLDER}", f"Cấp quyền đọc thư mục {FOLDER}", "grant_permission"),
    ({"resource_path": FOLDER, "duration": "30"}, {"permission_level": "read"},
     "đọc, đừng 30 ngày", f"Cấp quyền thư mục {FOLDER} trong 30 ngày", "grant_permission"),
    ({"resource_path": FOLDER, "duration": "30"}, {"permission_level": "write"},
     "đừng ghi", f"Cấp quyền thư mục {FOLDER} trong 30 ngày", "grant_permission"),
    ({"resource_path": FOLDER, "permission_level": "write"}, {"duration": "30"},
     "30 ngày, không phải ghi mà đọc", f"Quyền ghi thư mục {FOLDER}", None),
])
@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_review_negated_scope_through_graph(old, clean, text, utterance, action, choice):
    f = make_flow(classify(item("access", utterance, action=action, slots=old)), extract=clean,
                  enable_requester_choice=choice)
    await f.submit(utterance)
    initial = await f.values(f.parent)
    assert initial["status"] == S_CLARIFYING
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": text})).values
    assert v["status"] == S_ESCALATED
    assert not v.get("action_consent") and not v.get("approval_id") and not f.h.executor.calls


@pytest.mark.parametrize("text,want", [
    ("Em đang có quyền gì", True),
    ("Tôi đang có quyền truy cập vào thư mục nào", True),
    ("Cho mình xem quyền đang có", True),
    ("Bạn kiểm tra giúp tôi còn quyền đọc finance/Q3 không", True),
    ("Tra danh sách quyền đang có của tôi", True),
    ("Tôi muốn hệ thống tra xem quyền đọc finance/Q3 còn hiệu lực hay không", True),
    ("Cho tôi đọc chính sách quyền truy cập ở thư mục shared/templates", False),
    ("Hướng dẫn tôi tự xem quyền truy cập thư mục", False),
    ("Quy định ai được đọc finance/Q3 là gì?", False),
    ("Cách kiểm tra quyền thư mục của mình như thế nào?", False),
])
def test_explicit_current_acl_not_policy(text, want):
    assert access_current_permissions_question(text) is want


@pytest.mark.parametrize("user,utterance,action,slots,route", [
    ("nv001", "Cho tôi đọc chính sách quyền truy cập ở thư mục shared/templates", "view_permissions",
     {"resource_path": "shared/templates"}, "info"),
    ("nv001", "Tôi đang có quyền truy cập vào thư mục nào", "view_permissions", {}, "R06"),
    ("nv002", "Tôi muốn hệ thống xem chứng chỉ VPN còn hạn không", "check_vpn_status", {}, "ask"),
    ("nv001", "Tôi muốn hệ thống xem chứng chỉ VPN còn hạn không", "check_vpn_status", {}, "R16"),
    ("nv002", "Tra thực tế trạng thái VPN LAP-0417 hiện giờ", "check_vpn_status", {"device_id": "LAP-0417"}, "R16"),
    ("nv002", "Hướng dẫn tôi tự xem trạng thái VPN", "check_vpn_status", {}, "info"),
    ("nv001", "Tra thực tế trạng thái VPN LAP-0417 hiện giờ", "check_vpn_status", {"device_id": "LAP-0417"}, "other"),
])
@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_current_read_mode_through_graph(user, utterance, action, slots, route, choice):
    domain = "access" if action == "view_permissions" else "vpn"
    f = make_flow(classify(item(domain, utterance, action=action, slots=slots)), need_type="info",
                  enable_requester_choice=choice)
    await f.submit(utterance, user=user)
    v = await f.values(f.parent)
    if route in {"R06", "R16"}:
        assert v["risk"].matched_rule_id == route
        assert sum(f.h.executor.calls.values()) == 1
    elif route == "ask":
        assert v["status"] == S_CLARIFYING and "device_id" in v["missing_slots"]
        assert v["slots"]["action"] == "check_vpn_status"
        assert not f.h.executor.calls
    else:
        assert not f.h.executor.calls
        if route == "info":
            assert v.get("need_type") == "info"


def test_vpn_missing_device_only_when_explicit_own_status():
    state = {"intent": "vpn", "slots": {"action": "check_vpn_status"},
             "redacted_request": "Kiểm tra trạng thái VPN của tôi"}
    assert vpn_status_needs_device(state)
    assert not vpn_status_needs_device({**state, "ctx_flags": {"target_is_other": True}})
    assert not vpn_status_needs_device({**state, "followup_round": 1})
    assert not vpn_status_needs_device({**state, "redacted_request": "Cách xem trạng thái VPN"})
    assert not vpn_status_needs_device({**state, "redacted_request": "Gia hạn VPN và kiểm tra trạng thái VPN"})


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapper", ["ứng dụng", "phần mềm", "chương trình"])
@pytest.mark.parametrize("choice", [False, True])
async def test_software_literal_wrapper_through_graph(wrapper, choice):
    utterance = "Cài phần mềm cho máy LAP-0342"
    value = f"{wrapper} Zoom"
    f = make_flow(classify(item("software", utterance, action="install_software", slots={"device_id": "LAP-0342"})),
                  extract={"software_name": value}, enable_requester_choice=choice)
    await f.submit(utterance)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": value})).values
    assert v["slots"]["software_name"] == "Zoom"
    assert v["intended_action"].params["software_name"] == "zoom"
    assert v["risk"].matched_rule_id == "R11"
    if choice:
        assert not f.h.executor.calls and v.get("action_consent")
    else:
        assert sum(f.h.executor.calls.values()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("value,text", [
    ("ứng dụng Zoom", "ứng dụng ZoomX"),
    ("ứng dụng Zoom", "phần mềm khác"),
    ("ứng dụng Zoom và Teams", "ứng dụng Zoom và Teams"),
])
async def test_software_wrapper_never_guesses_partial_or_ungrounded_name(value, text):
    req = "Cài phần mềm cho máy LAP-0342"
    f = make_flow(classify(item("software", req, action="install_software", slots={"device_id": "LAP-0342"})),
                  extract={"software_name": value})
    await f.submit(req)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": text})).values
    assert "software_name" not in v["slots"]
    assert not f.h.executor.calls and not v.get("approval_id")

@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_literal_cap_nhat_purpose_not_new_grant_action(choice):
    utterance = "Cấp toàn quyền thư mục phòng trong 30 ngày"
    f = make_flow(classify(item("access", utterance, action="grant_permission",
                               slots={"permission_level": "full", "duration": "30"})),
                  extract={"resource_path": FOLDER}, enable_requester_choice=choice)
    await f.submit(utterance)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001",
                         "text": f"{FOLDER} trong 30 ngày nhằm cập nhật tài liệu"})).values
    assert v["intended_action"].params["permission_level"] == "full"
    assert v["risk"].matched_rule_id == "R08"
    assert not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("device,owned", [("LAP-0417", True), ("LAP-0342", False)])
async def test_vpn_missing_device_reply_rechecks_owner(device, owned, choice):
    utterance = "Tôi muốn hệ thống xem chứng chỉ VPN còn hạn không"
    f = make_flow(classify(item("vpn", utterance, action="check_vpn_status")), need_type="info",
                  extract={"device_id": device}, enable_requester_choice=choice)
    await f.submit(utterance, user="nv002")
    initial = await f.values(f.parent)
    assert initial["status"] == S_CLARIFYING and "device_id" in initial["missing_slots"]
    assert not f.h.executor.calls
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002",
                         "text": f"Máy {device}"})).values
    if owned:
        assert v["intended_action"].type == "check_vpn_status"
        assert v["risk"].matched_rule_id == "R16"
        assert sum(f.h.executor.calls.values()) == 1
    else:
        assert not f.h.executor.calls and not v.get("action_consent")
