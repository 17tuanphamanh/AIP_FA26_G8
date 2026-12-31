"""Cross-domain regression: a negated, informational or changed write must not happen."""
import pytest
from app.domain.states import S_CLARIFYING, S_ESCALATED
from app.domain.write_scope import (
    bounded_nonaccess_reply,
    explicitly_guidance,
    negated_selected_action,
)
from tests.unit._t20b import classify, item, make_flow

NEGATED = [
    ("account", "nv001", "Tôi chưa muốn đặt lại mật khẩu AD, chỉ cần xem cách đổi mật khẩu",
     "reset_password", {"account_type": "ad"}),
    ("account", "nv001", "Không đặt lại mật khẩu AD giúp tôi, chỉ mở khóa",
     "reset_password", {"account_type": "ad"}),
    ("software", "nv001", "Khoan cài Zoom, chỉ kiểm tra giấy phép", "install_software", {"software_name": "Zoom"}),
    ("vpn", "nv001", "Chớ gia hạn chứng chỉ VPN máy LAP-0342, tôi muốn kiểm tra thôi",
     "renew_vpn_cert", {"device_id": "LAP-0342"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("intent,user,text,action,slots", NEGATED)
async def test_initial_negated_selected_action_stops_before_write(intent, user, text, action, slots, choice):
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), enable_requester_choice=choice)
    await f.submit(text, user=user)
    v = await f.values(f.parent)
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "reverse_action_requested"
    assert not v.get("intended_action") and not v.get("action_consent") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_mixed_negated_child_never_created_as_write(choice):
    first = "Không đặt lại mật khẩu AD"
    second = "cài Zoom giúp tôi"
    text = f"{first}, nhưng {second}"
    f = make_flow(classify(item("account", first, action="reset_password", slots={"account_type": "ad"}),
                           item("software", second, action="install_software", slots={"software_name": "Zoom"})),
                  enable_requester_choice=choice)
    await f.submit(text)
    v = await f.values(f.parent)
    assert v["status"] == S_ESCALATED and not v.get("children") and not f.h.executor.calls


GUIDANCE = [
    ("software", "Chỉ hướng dẫn tôi cách cài Zoom, tôi tự làm", "install_software", {"software_name": "Zoom"}),
    ("account", "Hướng dẫn tôi cách đặt lại mật khẩu AD, tôi sẽ tự thao tác", "reset_password", {"account_type": "ad"}),
    ("access", "Cho tôi biết quy định gia hạn quyền đọc thư mục finance/public-reports thêm 30 ngày",
     "extend_permission", {"resource_path": "finance/public-reports", "duration": "30"}),
    ("vpn", "Hướng dẫn tôi tự gia hạn chứng chỉ VPN máy LAP-0342", "renew_vpn_cert", {"device_id": "LAP-0342"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("intent,text,action,slots", GUIDANCE)
async def test_initial_explicit_guidance_cannot_become_model_action(intent, text, action, slots, choice):
    f = make_flow(classify(item(intent, text, action=action, slots=slots)), need_type="action",
                  enable_requester_choice=choice)
    await f.submit(text)
    v = await f.values(f.parent)
    assert not f.h.executor.calls and not v.get("action_consent") and not v.get("intended_action")
    assert v.get("need_type") == "info"
    assert any(r["step"] == "B10" and r["detail"].get("need_type_override") == "explicit_guidance" for r in f.h.audit.rows)


@pytest.mark.parametrize("text", [
    "Tôi không cài được Zoom, IT cài giúp tôi",
    "Đừng quên cài Zoom cho mình",
    "Cài Zoom cho tôi vì cần hướng dẫn khách hàng",
    "Cài Zoom giúp tôi, tôi tự mở Zoom sau đó",
    "Cho cài Zoom giúp mình",
])
def test_positive_install_not_negated_or_guidance(text):
    assert not explicitly_guidance(text)
    assert not negated_selected_action(text, "software", "install_software")


PENDING = [
    ("account", "nv001", "Đặt lại mật khẩu tài khoản giúp tôi", "reset_password", {},
     "Tài khoản AD, tôi muốn mở khoá thôi", {"account_type": "ad", "action": "unlock_account"}),
    ("account", "nv001", "Đặt lại mật khẩu tài khoản giúp tôi", "reset_password", {},
     "Tài khoản AD, tôi muốn mở khoá thôi", {"account_type": "ad"}),
    ("account", "nv001", "Tài khoản email công ty gặp vấn đề", None, {"account_type": "email"},
     "Đặt lại mật khẩu AD", {"action": "reset_password", "account_type": "ad"}),
    ("vpn", "nv002", "Gia hạn chứng chỉ VPN giúp tôi", "renew_vpn_cert", {},
     "LAP-0417, chỉ kiểm tra tình trạng VPN thôi", {"device_id": "LAP-0417"}),
    ("vpn", "nv002", "Gia hạn chứng chỉ VPN giúp tôi", "renew_vpn_cert", {},
     "LAP-0417, chuyển sang cấp lại quyền VPN", {"device_id": "LAP-0417", "action": "reissue_vpn_access"}),
    ("software", "nv002", "Cài Zoom giúp tôi", "install_software", {"software_name": "Zoom"},
     "LAP-0417, đổi sang Visual Studio Code", {"device_id": "LAP-0417", "software_name": "Visual Studio Code"}),
    ("software", "nv002", "Cài Zoom giúp tôi", "install_software", {"software_name": "Zoom"},
     "LAP-0417, không phải Zoom mà VSCode", {"device_id": "LAP-0417"}),
    ("software", "nv002", "Cài Zoom giúp tôi", "install_software", {"software_name": "Zoom"},
     "LAP-0417, chỉ cần hướng dẫn cài thôi", {"device_id": "LAP-0417"}),
    ("software", "nv002", "Cài Zoom giúp tôi", "install_software", {"software_name": "Zoom"},
     "LAP-0417, thôi bỏ nhé", {"device_id": "LAP-0417"}),
    ("software", "nv002", "Cài Zoom giúp tôi", "install_software", {"software_name": "Zoom"},
     "Tôi cần Teams ở LAP-0417", {"device_id": "LAP-0417"}),
    ("software", "nv002", "Cài Zoom giúp tôi", "install_software", {"software_name": "Zoom"},
     "Đổi sang Teams", {}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("intent,user,request_text,action,slots,reply,extracted", PENDING)
async def test_pending_changed_scope_never_commits_old_plan(intent, user, request_text, action, slots, reply, extracted, choice):
    f = make_flow(classify(item(intent, request_text, action=action, slots=slots)), extract=extracted,
                  enable_requester_choice=choice)
    await f.submit(request_text, user=user)
    assert (await f.values(f.parent))["status"] == S_CLARIFYING
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": user, "text": reply})).values
    assert v["status"] == S_ESCALATED
    assert not v.get("intended_action") and not v.get("action_consent") and not v.get("approval_id")
    assert not f.h.executor.calls


POSITIVE = [
    ("account", "nv001", "Đặt lại mật khẩu giúp tôi", "reset_password", {},
     "Cho mình AD nhé", {"account_type": "ad"}, "R01"),
    ("vpn", "nv002", "Gia hạn chứng chỉ VPN giúp tôi", "renew_vpn_cert", {},
     "Máy của tôi là LAP-0417", {"device_id": "LAP-0417"}, "R20"),
    ("software", "nv002", "Cài Zoom giúp tôi", "install_software", {"software_name": "Zoom"},
     "LAP-0417", {"device_id": "LAP-0417"}, "R11"),
    ("software", "nv001", "Cài phần mềm cho máy LAP-0342", "install_software", {"device_id": "LAP-0342"},
     "ứng dụng Zoom", {"software_name": "ứng dụng Zoom"}, "R11"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("intent,user,request_text,action,slots,reply,extracted,rule", POSITIVE)
async def test_ordinary_missing_slot_still_works(intent, user, request_text, action, slots, reply, extracted, rule, choice):
    f = make_flow(classify(item(intent, request_text, action=action, slots=slots)), extract=extracted,
                  enable_requester_choice=choice)
    await f.submit(request_text, user=user)
    assert (await f.values(f.parent))["status"] == S_CLARIFYING
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": user, "text": reply})).values
    assert v["risk"].matched_rule_id == rule
    assert bool(v.get("action_consent")) is choice
    assert sum(f.h.executor.calls.values()) == (0 if choice else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
async def test_beneficiary_description_must_not_hide_abandoned_operation(choice, mixed):
    text = "Đặt lại mật khẩu giúp tôi"
    reply = "AD, cho svc_backup" + (", chỉ cần xem thông tin thôi" if mixed else "")
    f = make_flow(classify(item("account", text, action="reset_password")),
                  extract=lambda inputs: ({"account_type": "ad", "target_user": "svc_backup"}
                                          if "AD" in inputs["text"] else {"target_user": "svc_backup"}),
                  enable_requester_choice=choice)
    await f.submit(text)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": reply})).values
    if mixed:
        assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "scope_revision_ambiguous"
        assert not v.get("intended_action") and not v.get("approval_id") and not f.h.executor.calls
    else:
        assert v["status"] == S_CLARIFYING and v["missing_slots"] == ["target_user"]
        v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": "svc_backup"})).values
        assert v["status"] == "S_PENDING_APPROVAL" and v["risk"].matched_rule_id == "R03"
        assert v["intended_action"].requested_for == "svc_backup" and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_parent_guidance_constraint_cannot_disappear_in_child_span(choice):
    first, second = "cài Zoom", "đặt lại mật khẩu AD"
    text = f"Hướng dẫn tôi tự {first} và {second}, tôi sẽ tự thao tác"
    f = make_flow(classify(item("software", first, action="install_software", slots={"software_name": "Zoom"}),
                           item("account", second, action="reset_password", slots={"account_type": "ad"})),
                  enable_requester_choice=choice)
    await f.submit(text)
    v = await f.values(f.parent)
    assert v["status"] == S_ESCALATED and not v.get("children")
    assert not v.get("intended_action") and not v.get("action_consent") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("text", [
    "Tôi muốn xem hướng dẫn cách cài Zoom",
    "Cho mình xin tài liệu hướng dẫn tự cài Zoom",
    "Bạn có thể hướng dẫn tôi cách tự cài Zoom không",
    "Tôi muốn tự cài Zoom, chỉ gửi hướng dẫn",
    "Tôi muốn được hướng dẫn cài Zoom",
    "Tôi chỉ cần đọc tài liệu hướng dẫn cài Zoom",
])
async def test_guidance_modal_preamble_does_not_turn_into_install(text, choice):
    f = make_flow(classify(item("software", text, action="install_software", slots={"software_name": "Zoom"})),
                  need_type="action", enable_requester_choice=choice)
    await f.submit(text)
    v = await f.values(f.parent)
    assert v.get("need_type") == "info" and not v.get("intended_action") and not f.h.executor.calls
    assert not v.get("action_consent") and not v.get("approval_id")


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("text", [
    "Không đặt lại mật khẩu AD mà chỉ mở khóa để tôi đăng nhập được",
    "Không đặt lại mật khẩu AD cũng được, chỉ mở khóa giúp tôi",
])
async def test_later_ability_or_acceptance_does_not_erase_negated_reset(text, choice):
    f = make_flow(classify(item("account", text, action="reset_password", slots={"account_type": "ad"})),
                  enable_requester_choice=choice)
    await f.submit(text)
    v = await f.values(f.parent)
    assert v["status"] == S_ESCALATED and not v.get("intended_action") and not f.h.executor.calls


@pytest.mark.parametrize("text", ["Không cài được Zoom", "Không cài Zoom được", "Tôi không cài được Zoom, IT cài giúp tôi"])
def test_inability_still_not_treated_as_refusal(text):
    assert not negated_selected_action(text, "software", "install_software")


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_explicit_correction_without_extracted_slot_stops_old_software_scope(choice):
    text = "Cài Zoom giúp tôi"
    f = make_flow(classify(item("software", text, action="install_software", slots={"software_name": "Zoom"})),
                  extract={}, enable_requester_choice=choice)
    await f.submit(text, user="nv002")
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002", "text": "Nhầm, tôi cần Teams"})).values
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "scope_revision_ambiguous"
    assert not v.get("intended_action") and not v.get("action_consent") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("triage", [False, True])
async def test_greeting_or_prior_triage_does_not_hide_guidance(triage, choice):
    text = "Chào IT, hướng dẫn tôi cách đặt lại mật khẩu AD, tôi sẽ tự thao tác"
    classified = classify(item("account", text, action="reset_password", slots={"account_type": "ad"}))
    f = make_flow([classify(), classified] if triage else classified, need_type="action",
                  enable_requester_choice=choice)
    await f.submit("Tôi cần hỗ trợ" if triage else text)
    if triage:
        initial = await f.values(f.parent)
        assert initial["status"] == S_CLARIFYING and initial["triage"] == "waiting"
        await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": text})
    v = await f.values(f.parent)
    assert v.get("need_type") == "info"
    assert not v.get("intended_action") and not v.get("action_consent") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_trailing_only_guidance_governs_all_child_spans(choice):
    first, second = "Đặt lại mật khẩu AD", "cài Zoom"
    text = f"{first} và {second}, chỉ cần hướng dẫn, tôi tự làm"
    f = make_flow(classify(item("account", first, action="reset_password", slots={"account_type": "ad"}),
                           item("software", second, action="install_software", slots={"software_name": "Zoom"})),
                  enable_requester_choice=choice)
    await f.submit(text)
    v = await f.values(f.parent)
    assert v["status"] == S_ESCALATED and not v.get("children")
    assert not v.get("intended_action") and not v.get("action_consent") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_empty_extractor_cannot_keep_previous_software_after_unparsed_reply(choice):
    text = "Cài Zoom giúp tôi"
    f = make_flow(classify(item("software", text, action="install_software", slots={"software_name": "Zoom"})),
                  extract=lambda inputs: {"device_id": "LAP-0417"} if "LAP-0417" in inputs["text"] else {},
                  enable_requester_choice=choice)
    await f.submit(text, user="nv002")
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002", "text": "Tôi cần Teams"})).values
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "scope_revision_ambiguous"
    assert not v.get("intended_action") and not v.get("action_consent") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("reply", ["Không nhớ", "máy em đang dùng đó", "LAP-0417"])
async def test_harmless_empty_extractor_reasks_without_mutating_software(choice, reply):
    text = "Cài Zoom giúp tôi"
    f = make_flow(classify(item("software", text, action="install_software", slots={"software_name": "Zoom"})),
                  extract={}, enable_requester_choice=choice)
    await f.submit(text, user="nv002")
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv002", "text": reply})).values
    assert v["status"] == S_CLARIFYING and v["slots"]["software_name"] == "Zoom"
    assert "device_id" not in v["slots"] and not v.get("intended_action") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_known_beneficiary_cannot_be_silently_reused_after_empty_extractor(choice):
    text = "Đặt lại mật khẩu cho svc_backup"
    f = make_flow(classify(item("account", text, action="reset_password", slots={"target_user": "svc_backup"})),
                  extract=lambda inputs: {"account_type": "ad"} if inputs["text"] == "AD" else {},
                  enable_requester_choice=choice)
    await f.submit(text)
    initial = await f.values(f.parent)
    assert initial["status"] == S_CLARIFYING and initial["slots"]["target_user"] == "svc_backup"
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": "của nv003"})).values
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "scope_revision_ambiguous"
    assert not v.get("intended_action") and not v.get("approval_id") and not f.h.executor.calls


@pytest.mark.parametrize(("reply", "expected"), [
    ("máy LAP-0417, pass: [BÍ_MẬT_ĐÃ_ẨN]", True),
    ("máy LAP-0417, pass: [BÍ_MẬT_ĐÃ_ẨN], chỉ hướng dẫn thôi", False),
    ("máy LAP-0417, pass: [BÍ_MẬT_ĐÃ_ẨN], đổi sang máy LAP-0342", False),
    ("máy LAP-0417, pass: không rõ", False),
])
def test_redacted_credential_annotation_does_not_change_scope(reply: str, expected: bool) -> None:
    state = {"intent": "vpn", "slots": {"action": "renew_vpn_cert"}}
    clean = {"device_id": "LAP-0417"}
    assert bounded_nonaccess_reply(state, clean, clean, reply, prefixes=frozenset({"LAP"})) is expected
