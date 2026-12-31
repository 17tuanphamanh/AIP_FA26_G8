"""Strict candidate lookups: useful answers from facts, never implicit authorization."""
from datetime import timedelta

import pytest
from app.domain.requester_choice import read_action_consent
from app.domain.states import S_CLARIFYING, S_CONFIRMING, S_ESCALATED
from app.graph.smart_scope import selected_scope
from tests.unit._t20b import classify, item, make_flow

ACL91 = "Gia hạn quyền đọc thư mục hiện đang có của mình thêm 91 ngày"
ZOOM = "Cài Zoom giúp tôi"
VPN = "Gia hạn VPN cho tôi"


def flow(q, intent, action, slots, strict=True):
    return make_flow(classify(item(intent, q, action=action, slots=slots)), strict_requester_transactions=strict)


def visible(r):
    return "\n".join(m["text"] for m in r.values.get("conversation", []) if m.get("role") == "assistant")


def no_effect(f, r):
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0
    assert not r.values.get("action_consent") and not r.values.get("intended_action")


async def reply(f, r, user, text):
    return await f.deliver(f.parent, r.status, {"kind": "user_reply", "actor_id": user, "text": text})


@pytest.mark.asyncio
async def test_91_same_dept_reports_actual_rule_before_path_question():
    f = flow(ACL91, "access", "extend_permission", {"duration": "91", "permission_level": "read"})
    r = await f.submit(ACL91)
    assert r.status == S_ESCALATED and r.values["escalation_reason_detail"] == "access_limit_verified"
    assert "91 ngày" in visible(r) and "90 ngày" in visible(r) and "Đường dẫn:" not in visible(r)
    assert r.values["slots"]["duration"] == "91" and not r.values.get("smart_scope_options")
    assert all(uid == "nv001" for uid in f.env.tools.user_ids("check_current_permissions"))
    no_effect(f, r)


@pytest.mark.asyncio
async def test_91_cross_department_active_uses_r09_not_global_rejection():
    f = flow(ACL91, "access", "extend_permission", {"duration": "91", "permission_level": "read"})
    # Account nv002 has an expired cross-department row; create one precise current row instead.
    f.env.tools.permissions = [p for p in f.env.tools.permissions if not (p["user_id"] == "nv002" and p["path"] == "finance/Q3")]
    f.env.tools.add_permission("nv002", "finance/Q3", "read", expires_in_days=10)
    r = await f.submit(ACL91, "nv002")
    assert r.status == S_CLARIFYING and not r.values.get("smart_scope_options")
    assert r.values["smart_scope_selected"]["resource_path"] == "finance/Q3" and r.values["smart_scope_selected"]["provenance"] == "authoritative_unique"
    assert r.values["smart_scope_selected"]["acl_level"] == "read"
    assert "91 ngày" in visible(r) and "Chọn số" not in visible(r)
    receipt = read_action_consent(r.values.get("action_consent"))
    assert receipt is not None and receipt.operation.rule_id == "R09" and receipt.operation.beneficiary_id == "nv002"
    assert r.values["intended_action"].params["duration_days"] == 91
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0


@pytest.mark.asyncio
async def test_acl_active_read_only_unique_and_no_private_notification():
    q = ACL91.replace("91", "30")
    f = flow(q, "access", "extend_permission", {"duration": "30", "permission_level": "read"})
    # Add active finite read on a low-sensitivity route, not duplicate indefinite seed.
    for p in f.env.tools.permissions:
        if p["user_id"] == "nv001" and p["path"] == "finance/public-reports":
            p["expires_at"] = f.env.clock.now() + timedelta(days=7)
    f.env.tools.add_permission("nv001", "engineering/specs", "read", expires_in_days=-1)
    f.env.tools.add_permission("nv001", "hr/salaries", "full", expires_in_days=10)
    r = await f.submit(q)
    assert r.status == S_CLARIFYING
    assert not r.values.get("smart_scope_options")
    assert r.values["smart_scope_selected"]["resource_path"] == "finance/public-reports" and r.values["smart_scope_selected"]["provenance"] == "authoritative_unique"
    assert r.values["smart_scope_selected"]["acl_level"] == "read"
    assert "engineering/specs" not in visible(r) and "hr/salaries" not in visible(r) and "Chọn số" not in visible(r)
    assert all("engineering/specs" not in t and "hr/salaries" not in t for _, t, _ in f.h.notifier.sent)
    receipt = read_action_consent(r.values.get("action_consent"))
    assert receipt is not None and receipt.operation.rule_id == "R10" and not f.h.executor.calls


@pytest.mark.asyncio
async def test_acl_expired_after_candidate_selection_stops_without_preview():
    q = ACL91.replace("91", "30")
    f = flow(q, "access", "extend_permission", {"duration": "30", "permission_level": "read"})
    for p in f.env.tools.permissions:
        if p["user_id"] == "nv001" and p["path"] == "finance/public-reports":
            p["expires_at"] = f.env.clock.now() + timedelta(days=7)
    f.env.tools.add_permission("nv001", "engineering/specs", "read", expires_in_days=10)
    r = await f.submit(q)
    choices = r.values["smart_scope_options"]["values"]
    for p in f.env.tools.permissions:
        if p["user_id"] == "nv001" and p["path"] == "finance/public-reports":
            p["expires_at"] = f.env.clock.now() - timedelta(days=1)
    r = await reply(f, r, "nv001", str(choices.index("finance/public-reports") + 1))
    assert r.status == S_ESCALATED
    no_effect(f, r)


@pytest.mark.asyncio
async def test_acl_read_request_existing_write_never_proposes_write():
    q = "Gia hạn quyền đọc thư mục engineering/specs thêm 30 ngày"
    f = flow(q, "access", "extend_permission", {"duration": "30", "permission_level": "read", "resource_path": "engineering/specs"})
    r = await f.submit(q, "nv002")
    assert r.status == S_ESCALATED
    no_effect(f, r)


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "q", "intent", "action", "slots", "expected"), [
    ("nv001", VPN, "vpn", "renew_vpn_cert", {}, ["LAP-0342"]),
    ("nv002", VPN, "vpn", "renew_vpn_cert", {}, ["LAP-0417", "PC-0977"]),
    ("nv002", ZOOM, "software", "install_software", {"software_name": "Zoom"}, ["LAP-0417", "PC-0977"]),
])
async def test_own_device_hint_and_explicit_numeric_choice(user, q, intent, action, slots, expected):
    f = flow(q, intent, action, slots)
    r = await f.submit(q, user)
    assert r.status == S_CLARIFYING
    assert all(v in visible(r) for v in expected)
    if len(expected) == 1:
        assert not r.values.get("smart_scope_options")
        assert r.values["smart_scope_selected"] == {"device_id": expected[0], "provenance": "authoritative_unique"}
        assert "Chọn 1" not in visible(r)
    else:
        assert r.values["smart_scope_options"]["values"] == expected
        assert all(not any(v in t for v in expected) for _, t, _ in f.h.notifier.sent)
        no_effect(f, r)
        r = await reply(f, r, user, "1")
    assert r.status == S_CLARIFYING and read_action_consent(r.values["action_consent"]) is not None
    assert r.values["intended_action"].target == "device:" + expected[0]
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0


@pytest.mark.asyncio
async def test_unregistered_own_device_proposal_uses_it_approval():
    f = flow(ZOOM, "software", "install_software", {"software_name": "Zoom"})
    r = await f.submit(ZOOM, "nv002")
    assert "PC-0977 (chưa đăng ký)" in visible(r)
    r = await reply(f, r, "nv002", "2")
    receipt = read_action_consent(r.values.get("action_consent"))
    assert receipt is not None and receipt.operation.rule_id == "R22"
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("reply_text", ["3", "1 và 2", "1, đổi sang Teams"])
async def test_invalid_device_candidate_no_old_scope(reply_text):
    f = flow(ZOOM, "software", "install_software", {"software_name": "Zoom"})
    r = await f.submit(ZOOM, "nv002")
    r = await reply(f, r, "nv002", reply_text)
    assert r.status == S_ESCALATED
    no_effect(f, r)


@pytest.mark.asyncio
async def test_device_candidate_binding_cannot_transfer_to_actor_or_ticket():
    f = flow(ZOOM, "software", "install_software", {"software_name": "Zoom"})
    r = await f.submit(ZOOM, "nv002")
    state = dict(r.values)
    assert selected_scope(state, "1", f.env.clock.now()) == {"device_id": "LAP-0417"}
    assert selected_scope({**state, "ticket_id": "different"}, "1", f.env.clock.now()) is None
    assert selected_scope({**state, "slots": {**state["slots"], "software_name": "Teams"}}, "1", f.env.clock.now()) is None
    assert selected_scope(state, "1", f.env.clock.now() + timedelta(days=2)) is None


@pytest.mark.asyncio
async def test_already_unlocked_provides_fact_and_no_generic_action_question():
    q = "Mở khóa tài khoản AD giúp tôi"
    f = flow(q, "account", "unlock_account", {"account_type": "ad"})
    r = await f.submit(q)
    assert r.status == S_CONFIRMING and "không bị khóa" in visible(r) and "Chưa thực hiện thao tác nào" in visible(r)
    assert not r.values.get("missing_slots")
    no_effect(f, r)


@pytest.mark.asyncio
async def test_account_type_genuinely_missing_remains_explicit_choice():
    q = "Đặt lại mật khẩu giúp tôi"
    f = flow(q, "account", "reset_password", {})
    r = await f.submit(q)
    assert r.status == S_CLARIFYING and "account_type" in r.values["missing_slots"]
    assert not r.values.get("smart_scope_options")
    no_effect(f, r)


@pytest.mark.asyncio
async def test_offered_acl_level_changed_before_selection_no_new_preview_without_explicit_level():
    q = "Gia hạn quyền thư mục hiện đang có của mình thêm 30 ngày"
    f = flow(q, "access", "extend_permission", {"duration": "30"})
    row = next(p for p in f.env.tools.permissions if p["user_id"] == "nv001" and p["path"] == "finance/public-reports")
    row["expires_at"] = f.env.clock.now() + timedelta(days=7)
    f.env.tools.add_permission("nv001", "engineering/specs", "read", expires_in_days=10)
    r = await f.submit(q)
    choices = r.values["smart_scope_options"]["values"]
    assert "finance/public-reports" in choices
    assert ["finance/public-reports", "read", row["expires_at"].isoformat()] in r.values["smart_scope_options"]["acl_snapshots"]
    row["level"] = "full"
    r = await reply(f, r, "nv001", str(choices.index("finance/public-reports")+1))
    assert r.status == S_ESCALATED and r.values["escalation_reason_detail"] == "smart_scope_stale"
    no_effect(f, r)


@pytest.mark.asyncio
async def test_single_verified_device_missing_product_asks_only_product():
    q = "Cài phần mềm giúp tôi"
    f = flow(q, "software", "install_software", {})
    r = await f.submit(q)
    assert r.values["slots"]["device_id"] == "LAP-0342" and r.values["missing_slots"] == ["software_name"]
    assert not r.values.get("smart_scope_options") and "Mã máy:" not in visible(r)
    no_effect(f, r)
    r = await reply(f, r, "nv001", "Zoom")
    assert read_action_consent(r.values["action_consent"]) is not None and r.values["intended_action"].params["device_id"] == "LAP-0342"
    assert r.values["smart_scope_selected"]["provenance"] == "authoritative_unique" and not f.h.executor.calls


@pytest.mark.asyncio
async def test_selected_own_acl_plus_read_only_question_answers_then_previews():
    q = ACL91.replace("91", "30")
    f = flow(q, "access", "extend_permission", {"duration": "30", "permission_level": "read"})
    row = next(p for p in f.env.tools.permissions if p["user_id"] == "nv001" and p["path"] == "finance/public-reports")
    row["expires_at"] = f.env.clock.now() + timedelta(days=7)
    f.env.tools.add_permission("nv001", "engineering/specs", "read", expires_in_days=10)
    r = await f.submit(q)
    assert "finance/public-reports" in r.values["smart_scope_options"]["values"]
    r = await reply(f, r, "nv001", "Tôi chọn thư mục finance/public-reports. Quyền hiện tại của tôi ở đó là quyền gì?")
    assert r.status == S_CLARIFYING and "chỉ đọc (read)" in visible(r)
    assert r.values["slots"]["duration"] == "30"
    rc = read_action_consent(r.values.get("action_consent"))
    assert rc is not None and rc.operation.rule_id == "R10" and rc.operation.resource == "folder:finance/public-reports"
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0


@pytest.mark.asyncio
async def test_no_verified_owned_device_does_not_show_imaginary_example_code():
    f = flow(VPN, "vpn", "renew_vpn_cert", {})
    f.env.vpn.devices.pop("LAP-0342")
    r = await f.submit(VPN)
    assert r.status == S_CLARIFYING and "không cần đoán mã" in visible(r) and "LAP-1234" not in visible(r)
    assert not r.values.get("smart_scope_options")
    no_effect(f, r)


@pytest.mark.asyncio
async def test_specific_indefinite_own_folder_side_read_keeps_exact_finite_choices():
    q = ACL91.replace("91", "30")
    f = flow(q, "access", "extend_permission", {"duration": "30", "permission_level": "read"})
    row = next(p for p in f.env.tools.permissions if p["user_id"] == "nv001" and p["path"] == "finance/public-reports")
    row["expires_at"] = f.env.clock.now() + timedelta(days=7)
    f.env.tools.add_permission("nv001", "shared/templates", "read", expires_in_days=10)
    f.env.tools.add_permission("nv001", "engineering/specs", "read", expires_in_days=None)
    r = await f.submit(q)
    orig = r.values["smart_scope_options"]
    assert orig["values"] == ["finance/public-reports", "shared/templates"]
    r = await reply(f, r, "nv001", "Thư mục engineering/specs của tôi có quyền đọc đến ngày nào?")
    assert r.status == S_CLARIFYING and "vô thời hạn" in visible(r) and "không cần gia hạn" in visible(r)
    assert r.values["smart_scope_options"] == orig and r.values["slots"]["duration"] == "30"
    no_effect(f, r)


@pytest.mark.asyncio
async def test_ordinary_employee_foreign_personal_account_does_not_read_private_facts():
    q = "Mở khóa tài khoản AD cho nv002 giúp tôi"
    f = flow(q, "account", "unlock_account", {"target_user": "nv002", "account_type": "ad"})
    r = await f.submit(q, "nv001")
    assert r.status == S_ESCALATED and r.values["escalation_reason_detail"] == "foreign_account_privacy"
    assert not any(uid == "nv002" for tool in ("check_account_status", "check_lockout_history", "check_privilege_level") for uid in f.env.tools.user_ids(tool))
    assert "thông tin riêng" in visible(r)
    no_effect(f, r)
