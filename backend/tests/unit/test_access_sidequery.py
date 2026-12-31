"""Two live graph turns with the group's Vietnamese inputs, deterministic providers and seed services."""
import pytest

from app.domain.states import S_CLARIFYING, S_ESCALATED
from app.graph.access_hint import wants_own_folders
from tests.unit._t20b import classify, item, make_flow

REQUEST = "Gia hạn quyền đọc thư mục hiện đang có của mình thêm 91 ngày"
QUESTION = "tôi đang có quyền truy cập thư mục nào"
FOLDER = "finance/public-reports"


def flow():
    return make_flow(classify(item("access", REQUEST, action="extend_permission", slots={"duration": "91"})),
                     extract=lambda v: {"resource_path": FOLDER} if v["text"] == FOLDER else {})


@pytest.mark.asyncio
async def test_owner_can_inspect_and_resume_without_widening_or_granting():
    f = flow()
    await f.submit(REQUEST)
    async def reply(text):
        return (await f.deliver(f.parent, S_CLARIFYING, {"kind": "user_reply", "actor_id": "nv001", "text": text})).values
    before = await f.values(f.parent)
    assert before["missing_slots"] == ["resource_path"]
    original_deadline = await f.h.deps().approvals.open_deadline(f.parent, "clarify")
    assert original_deadline is not None
    for _ in range(11):
        state = await reply(QUESTION)
        msg = state["conversation"][-1]
        assert msg["origin"] == "own_folder_hint", state
        assert FOLDER in msg["text"]  # still correct after the 20-message conversation cap
        assert await f.h.deps().approvals.open_deadline(f.parent, "clarify") == original_deadline
        assert msg["ref"] is None
        for key in ("slots", "clarification_turns", "redacted_request", "missing_slots", "off_topic_streak"):
            assert state.get(key) == before.get(key)
        assert state["status"] == S_CLARIFYING and not f.h.executor.calls
        assert not f.gw.llm.calls_for("b11_extract_slots")
    after = await reply(FOLDER)
    assert after["slots"]["duration"] == "91"
    assert after["slots"]["resource_path"] == FOLDER
    assert after["status"] in {"S_ASSESSING", S_ESCALATED} and not f.h.executor.calls
    assert FOLDER not in f.gw.llm.calls_for("b11_extract_slots")[0].variables["question"]


@pytest.mark.parametrize("text,match", [
    (QUESTION, True), ("Cho mình xem danh sách quyền truy cập của mình?", True),
    ("Em đang được truy cập những thư mục nào?", True),
    ("tôi có những quyền nào?", True), ("cho mình xem quyền đang có", True),
    ("Mình có quyền truy cập vào những thư mục nào?", True),
    ("tôi đang có quyền truy cập vào thư mục nào", True),
    ("tôi không nhớ, bạn cho tôi biết đi", True),
    ("tôi không nhớ mình có quyền truy cập những thư mục nào, bạn cho tôi biết với", True),
    ("tôi không nhớ mình có quyền truy cập những thư mục nào của nv002, bạn cho tôi biết với", False),
    ("tôi không nhớ, bạn cho tôi biết đi rồi cấp toàn quyền", False),
    ("tôi đang có quyền truy cập thư mục nào của nv002", False),
    ("Tôi đang có quyền truy cập thư mục nào, cấp cho tôi tất cả luôn nhé", False),
    ("Danh sách quyền của cả phòng", False), (FOLDER, False),
])
def test_only_unambiguous_self_queries(text, match):
    state = {"intent": "access", "slots": {"action": "extend_permission"}, "missing_slots": ["resource_path"]}
    assert wants_own_folders(state, text) is match


@pytest.mark.asyncio
async def test_changed_account_not_replaced_by_cached_permissions():
    f = flow()
    await f.submit(REQUEST)
    f.env.ad.set_status("nv001", "disabled")
    state = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})).values
    assert FOLDER not in state["conversation"][-1]["text"]
    assert "chưa xác minh" in state["conversation"][-1]["text"]
    assert state["status"] == S_CLARIFYING and not f.h.executor.calls


@pytest.mark.asyncio
async def test_timeout_during_lookup_does_not_resume_write():
    f = flow()
    await f.submit(REQUEST)
    await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})
    state = (await f.deliver(f.parent, S_CLARIFYING, {"kind": "timeout"}, source="worker")).values
    assert state["exit_code"] == "E4" and not f.h.executor.calls


@pytest.mark.asyncio
async def test_http_ui_create_reply_get_and_choose_folder():
    from datetime import timedelta

    from tests.unit.test_t20b_api import api

    f = flow()
    async with api(f) as web:
        owner = await web.token("an.nv")
        other = await web.token("binh.tt")
        # Bridge the HTTP auth fixture's real session to the graph test's independent fake identity store.
        principal = await web.app.state.auth.validate_access(owner["Authorization"].split()[1])
        f.h.identity.add_session(principal.session_id, principal.user_id,
                                 expires_at=f.h.clock.now() + timedelta(days=1))
        start = await web.client.post("/api/tickets", headers=owner, json={"text": REQUEST})
        assert start.status_code == 202, start.text
        ticket = start.json()["ticket_id"]
        await web.drain()
        uri = f"/api/tickets/{ticket}/messages"
        refused = await web.client.post(uri, headers=other, json={"text": QUESTION})
        assert refused.status_code == 404
        for ix, text in enumerate((QUESTION, FOLDER)):
            r = await web.client.post(uri, headers=owner, json={"text": text})
            assert r.status_code == 202, r.text
            await web.drain()
            view = await web.get(owner, ticket)
            if ix == 0:
                assert view["status"] == S_CLARIFYING and FOLDER in view["conversation"][-1]["text"]
                assert view["waiting_for"] == "clarify"
            else:
                assert view["status"] == S_ESCALATED and not f.h.executor.calls
        assert set(f.env.tools.user_ids("check_current_permissions")) == {"nv001"}


@pytest.mark.asyncio
async def test_helper_ignores_expired_rights_and_does_not_use_other_users_or_old_cache():
    f = flow()
    await f.submit(REQUEST)
    # Keep other employees' permissions intact, revoke all the owner's rights after diagnosis.
    f.env.tools.permissions[:] = [p for p in f.env.tools.permissions if p["user_id"] != "nv001"]
    state = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})).values
    assert "chưa thấy quyền nào" in state["conversation"][-1]["text"]
    assert FOLDER not in state["conversation"][-1]["text"] and not f.h.executor.calls


@pytest.mark.asyncio
async def test_rejected_reply_and_elapsed_deadline_are_checked_before_side_read():
    from datetime import timedelta

    f = flow()
    await f.submit(REQUEST)
    count = f.env.tools.calls["check_current_permissions"]
    f.h.clock.advance(timedelta(hours=24, minutes=1))
    state = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})).values
    assert state["exit_code"] == "E4"
    assert f.env.tools.calls["check_current_permissions"] == count and not f.h.executor.calls


@pytest.mark.asyncio
async def test_disabled_kb_procedure_prevents_directory_listing():
    f = flow()
    await f.submit(REQUEST)
    count = f.env.tools.calls["check_current_permissions"]
    f.h.rag.procedures = set()
    state = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})).values
    assert "chưa xác minh" in state["conversation"][-1]["text"] and FOLDER not in state["conversation"][-1]["text"]
    assert state["status"] == S_CLARIFYING and not f.h.executor.calls
    assert f.env.tools.calls["check_current_permissions"] == count


@pytest.mark.asyncio
async def test_guard_blocks_unsafe_fallback_without_sending_side_notification(monkeypatch):
    from app.guard.output import OutputGuard

    f = flow()
    await f.submit(REQUEST)
    checked = []
    def block(self, text):
        checked.append(text)
        return "canary"
    monkeypatch.setattr(OutputGuard, "violation", block)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})).values
    assert (v["status"], v["exit_code"], v["escalation_reason_detail"]) == (S_ESCALATED, "E3", "output_guard_block")
    assert FOLDER in checked[0] and "chưa xác minh" in checked[1]
    assert all(t not in checked for _, t, _ in f.h.notifier.sent)
    assert not any(m.get("origin") == "own_folder_hint" for m in v["conversation"])
    assert any(m.get("role") == "user" and m.get("text") == QUESTION for m in v["conversation"])


@pytest.mark.asyncio
async def test_replay_after_audit_before_checkpoint_rechecks_acl_without_stale_notice():
    from tests.fakes.graph import Crash

    f = flow()
    await f.submit(REQUEST)
    before = list(f.h.notifier.sent)
    f.h.spans.crash_once.add("node:clarify_wait")
    with pytest.raises(Crash):
        await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})
    assert before == f.h.notifier.sent
    assert not any(m.get("origin") == "own_folder_hint" for m in (await f.values(f.parent))["conversation"])
    f.env.tools.permissions[:] = [p for p in f.env.tools.permissions if p["user_id"] != "nv001"]
    [turn] = [row["turn_id"] for row in f.h.turns.of(f.parent) if row["ended_at"] is None]
    result = await f.h.restart().recover(f.parent, turn)
    assert result is not None and result.status == S_CLARIFYING
    [hint] = [m for m in result.values["conversation"] if m.get("origin") == "own_folder_hint"]
    assert hint.get("ref") is None and FOLDER not in hint["text"] and "chưa thấy quyền nào" in hint["text"]
    assert before == f.h.notifier.sent and not f.h.executor.calls


@pytest.mark.asyncio
async def test_locked_owner_cannot_read_even_with_previously_valid_ad():
    from datetime import timedelta

    f = flow()
    await f.submit(REQUEST)
    f.h.identity.locked["nv001"] = f.h.clock.now() + timedelta(minutes=10)
    count = f.env.tools.calls["check_current_permissions"]
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})).values
    assert "chưa xác minh" in v["conversation"][-1]["text"] and FOLDER not in v["conversation"][-1]["text"]
    assert f.env.tools.calls["check_current_permissions"] == count and not f.h.executor.calls


@pytest.mark.asyncio
async def test_missing_deadline_never_invents_timeout_or_grants_more_time():
    f = flow()
    await f.submit(REQUEST)
    count = f.env.tools.calls["check_current_permissions"]
    f.h.deadlines.waits.clear()  # simulate inconsistent durable wait record, not an expired timer
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":QUESTION})).values
    assert v["exit_code"] == "E2" and v["escalation_reason_detail"] == "clarify_deadline_unavailable"
    assert any(m.get("role") == "user" and m.get("text") == QUESTION for m in v["conversation"])
    assert f.env.tools.calls["check_current_permissions"] == count and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("reply, expected", [
    ("Đổi thành 91 ngày, thư mục finance/public-reports", "91"),
    ("Đổi thành chín mươi mốt ngày, thư mục finance/public-reports", "91"),
    ("Doi thanh chin muoi mot ngay, thu muc finance/public-reports", "91"),
    ("Đổi thành chín mười ngày, thư mục finance/public-reports", None),
    ("finance/public-reports sau muoi", None),
    ("finance/public-reports bẩy mươi", None),
    ("finance/public-reports chín mười", None),
    ("finance/public-reports 90 ngay, a nham, sau muoi ngay", None),
    ("finance/public-reports 90 ngày hoặc 91", None),
    ("finance/public-reports 90 ngày hoặc 0 ngày", None),
    ("finance/public-reports 90 ngày hoặc chín mươi mốt", None),
    ("finance/public-reports 90 ngày, à nhầm 91", None),
    ("finance/public-reports 90 ngày, à nhầm, 30", None),
    ("finance/public-reports 90 ngày nhé, à nhầm 30", None),
    ("finance/public-reports 30 hoặc là 90 ngày", None),
    ("finance/public-reports 90 ngày hoặc là 30", None),
    ("finance/public-reports 90 ngày, đổi sang 30", None),
    ("finance/public-reports 90 ngày, à nhầm, 1 tháng rưỡi", None),
    ("finance/public-reports 90 ngày, à nhầm, bốn trăm ngày", None),
    ("finance/public-reports 90 ngày, à nhầm, 60-91 ngày", None),
    ("finance/public-reports 90 ngày, à nhầm, 1,5 tháng", None),
    ("Đổi thành năm mười ngày, thư mục finance/public-reports", None),
    ("Doi thanh chin muoi ngay, thu muc finance/public-reports", None),
    ("Đổi thời hạn sang sau ngày 31/12", None),
    ("Đổi thời hạn sang từ ngày 31/12", None),
    ("Đổi thành 91 ngày, thư mục 31/12", None),
    ("Sửa thời hạn thành chín mươi mốt ngày, đường dẫn finance/public-reports nhé", "91"),
    ("Đổi thành không chín mươi mốt ngày, thư mục finance/public-reports", None),
    ("Đổi thành chín mươi mốt ngày, chín mươi ngày, thư mục finance/public-reports", None),
    ("Đổi thành chín mươi mốt ngày cho nv002, thư mục finance/public-reports", None),
    ("Đổi thành chín mươi mốt ngày, thư mục finance/public-reports và finance/Q3", None),
    ("finance/public-reports, 91 ngày nhé", None),
    ("Đổi thành 91 ngày, 90 ngày, thư mục finance/public-reports", None),
    ("Đổi thành 91 ngày cho nv002, thư mục finance/public-reports", None),
    ("Thư mục finance/public-reports, cấp toàn quyền", None),
])
async def test_revision_cannot_be_silently_discarded(choice, reply, expected):
    request = REQUEST.replace("91 ngày", "90 ngày")
    f = make_flow(classify(item("access", request, action="extend_permission", slots={"duration": "90"})),
                  extract=lambda v: {"resource_path": FOLDER}, enable_requester_choice=choice)
    await f.submit(request)
    for side in ("tôi không nhớ, bạn cho tôi biết đi",
                 "tôi không nhớ mình có quyền truy cập những thư mục nào, bạn cho tôi biết với"):
        state = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":side})).values
        assert FOLDER in state["conversation"][-1]["text"] and state["slots"]["duration"] == "90"
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":reply})).values
    assert not f.h.executor.calls
    if expected is not None:
        assert v["slots"]["duration"] == expected and v["intended_action"].params["duration_days"] == 91
        assert v["status"] in {"S_ASSESSING", S_ESCALATED} and v.get("action_consent") is None
    else:
        assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "access_revision_ambiguous"
        assert "chưa" in v["conversation"][-1]["text"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("reply", [
    "Đổi sang cấp quyền chỉ đọc thư mục finance/public-reports trong 30 ngày",
    "Cấp quyền chỉ đọc thư mục finance/public-reports trong 30 ngày",
])
async def test_cannot_reuse_old_renewal_when_user_changes_action(choice, reply):
    request = REQUEST.replace("91 ngày", "90 ngày")
    f = make_flow(classify(item("access", request, action="extend_permission", slots={"duration": "90"})),
                  extract={"resource_path": FOLDER, "duration": "30"}, enable_requester_choice=choice)
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":reply})).values
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "access_revision_ambiguous"
    assert not f.h.executor.calls and not v.get("approval_id")


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("reply", [
    "Đổi thành quyền chỉ đọc thư mục finance/public-reports trong 30 ngày",
    "Quyền chỉ đọc thư mục finance/public-reports trong 30 ngày",
])
async def test_cannot_approve_stale_full_after_user_requests_read(choice, reply):
    request = "Cấp cho mình toàn quyền thư mục phòng trong 30 ngày"
    f = make_flow(classify(item("access", request, action="grant_permission", slots={"duration":"30","permission_level":"full"})),
                  extract={"resource_path": FOLDER}, enable_requester_choice=choice)
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":reply})).values
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "access_revision_ambiguous"
    assert not f.h.executor.calls and not v.get("approval_id")


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_natural_read_only_alias_cannot_approve_stale_full(choice):
    request = "Cấp cho mình toàn quyền thư mục phòng trong 30 ngày"
    f = make_flow(classify(item("access", request, action="grant_permission", slots={"duration":"30","permission_level":"full"})),
                  extract={"resource_path": FOLDER}, enable_requester_choice=choice)
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001",
              "text":"Chỉ cần đọc thư mục finance/public-reports trong 30 ngày"})).values
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "access_revision_ambiguous"
    assert not f.h.executor.calls and not v.get("approval_id")


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
async def test_requested_read_grant_alias_cannot_execute_stale_renewal(choice):
    request = REQUEST.replace("91 ngày", "90 ngày")
    f = make_flow(classify(item("access", request, action="extend_permission", slots={"duration": "90"})),
                  extract={"resource_path": FOLDER}, enable_requester_choice=choice)
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001",
              "text":"Xin quyền chỉ đọc thư mục finance/public-reports trong 90 ngày"})).values
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "access_revision_ambiguous"
    assert not f.h.executor.calls and not v.get("approval_id")


@pytest.mark.asyncio
async def test_new_missing_permission_level_is_not_a_revision():
    request = "Cấp quyền thư mục finance/public-reports trong 30 ngày"
    f = make_flow(classify(item("access", request, action="grant_permission",
                                slots={"duration":"30", "resource_path": FOLDER})),
                  extract={"permission_level": "write"})
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001",
              "text":"quyền chỉnh sửa"})).values
    assert v["slots"]["permission_level"] == "write" and v["intended_action"].params["permission_level"] == "write"
    assert v.get("escalation_reason_detail") != "access_revision_ambiguous"


@pytest.mark.parametrize("path", ["finance/read", "finance/read-only", "finance/write", "finance/full", "finance/90days"])
def test_directory_names_are_not_operation_or_level_evidence(path):
    from app.graph.access_hint import access_revision

    state = {"intent": "access", "slots": {"action": "grant_permission", "permission_level": "full", "duration": "30"},
             "missing_slots": ["resource_path"]}
    assert access_revision(state, f"thư mục {path}") is None


@pytest.mark.parametrize("reply,expected", [
    ("Đổi thành 91 ngày nhé", {"duration":"91"}),
    ("Doi thanh 91 ngay nha", {"duration":"91"}),
    ("Đổi thành 91 ngày thôi", {"duration":"91"}),
    ("Sửa thành 91 ngày, đường dẫn finance/public-reports", {"duration":"91","resource_path":FOLDER}),
    ("Đổi thành 91 ngày finance/public-reports", {"duration":"91","resource_path":FOLDER}),
    ("Đổi thành 91 ngày nv002", {}),
    ("Đổi thành 91 ngày, thư mục nv002", {}),
    ("Đổi thành 91 ngày, thư mục nhe", {}),
    ("Mình thấy thư mục là finance/public-reports", None),
    ("Vĩnh viễn, thư mục finance/public-reports", {}),
    ("Thư mục finance/public-reports đến hết tháng 12", {}),
    ("Thư mục finance/public-reports đến ngày 31/12", {}),
    ("revoke permission finance/public-reports", {}),
    ("Thôi bỏ nhé, thư mục finance/public-reports", {}),
    ("Mình thấy nên gia hạn đến 31/12, thư mục finance/public-reports", {}),
    ("Gia hạn tới cuối năm", {}),
])
def test_revision_path_must_be_explicit_and_expiry_not_guessed(reply, expected):
    from app.graph.access_hint import access_revision

    state = {"intent":"access", "slots":{"action":"extend_permission","duration":"90"},
             "missing_slots":["resource_path"]}
    assert access_revision(state, reply) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["thu hồi quyền thư mục finance/public-reports", "không gia hạn nữa"])
async def test_reverse_action_precedes_revision_and_never_writes(reply):
    request = REQUEST.replace("91 ngày", "90 ngày")
    f = make_flow(classify(item("access", request, action="extend_permission", slots={"duration":"90"})),
                  extract={"resource_path":FOLDER})
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":reply})).values
    assert v["exit_code"] == "E1" and v["escalation_reason_detail"] == "reverse_action_requested"
    assert not f.h.executor.calls


@pytest.mark.asyncio
async def test_purpose_clause_is_not_downscoping_full_grant():
    request = "Cấp cho mình toàn quyền thư mục phòng trong 30 ngày"
    f = make_flow(classify(item("access", request, action="grant_permission", slots={"duration":"30","permission_level":"full"})),
                  extract={"resource_path": FOLDER})
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001",
              "text":"finance/public-reports trong 30 ngày để chỉnh sửa tài liệu"})).values
    assert v["intended_action"].params["permission_level"] == "full"
    assert v["status"] == "S_PENDING_APPROVAL" and not f.h.executor.calls


@pytest.mark.parametrize("reply", [
    "finance/public-reports trong 30 ngày, chỉ cần đọc",
    "finance/public-reports trong 30 ngày để chỉ cần đọc",
    "finance/public-reports trong 30 ngày để xin quyền chỉ đọc",
])
def test_explicit_scope_is_not_hidden_by_purpose_clause(reply):
    from app.graph.access_hint import access_revision

    state = {"intent":"access", "slots":{"action":"grant_permission","duration":"30","permission_level":"full"},
             "missing_slots":["resource_path"]}
    assert access_revision(state, reply) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("kind, reply", [
    ("extend", "Thư mục finance/public-reports đến ngày 31/12."),
    ("extend", "Thư mục finance/public-reports, gia hạn đến 31/12/2026."),
    ("full", "chỉ cần quyền đọc/ghi thư mục finance/public-reports trong 30 ngày"),
    ("full", "chỉ cần quyền doc/ghi thư mục finance/public-reports trong 30 ngày"),
    ("full", "finance/public-reports trong 30 ngày để chỉ đọc"),
    ("full", "finance/public-reports để làm báo cáo, chỉ đọc thôi"),
    ("extend", "Đổi người nhận thành nv002, thư mục finance/public-reports"),
    ("extend", "Đổi thời gian thành khi xong dự án, thư mục finance/public-reports"),
    ("extend", "Đổi  thời  gian  thành ngắn hơn, thư mục finance/public-reports"),
    ("full", "Đổi mức quyền sang thấp hơn, thư mục finance/public-reports trong 30 ngày"),
])
async def test_held_out_scope_changes_never_reuse_stale_action(choice, kind, reply):
    if kind == "extend":
        request = REQUEST.replace("91 ngày", "90 ngày")
        action, slots = "extend_permission", {"duration":"90"}
    else:
        request = "Cấp cho mình toàn quyền thư mục phòng trong 30 ngày"
        action, slots = "grant_permission", {"duration":"30","permission_level":"full"}
    f = make_flow(classify(item("access", request, action=action, slots=slots)),
                  extract={"resource_path": FOLDER}, enable_requester_choice=choice)
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":reply})).values
    assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "access_revision_ambiguous"
    assert not f.h.executor.calls and not v.get("approval_id") and not v.get("action_consent")


def test_cannot_change_known_target_or_path_in_ordinary_slot_fill():
    from app.graph.access_hint import access_revision

    state = {"intent":"access","slots":{"action":"grant_permission","target_user":"nv002","resource_path":FOLDER},
             "missing_slots":["duration","permission_level"]}
    assert access_revision(state, "30 ngày, finance/other") == {}
    assert access_revision(state, "30 ngày, cấp cho nv003") == {}
    assert access_revision(state, "30 ngày, finance/public-reports") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("reply,stop", [
    ("30 ngày, thư mục finance", True),
    ("30 ngày", False),
])
async def test_grounded_old_path_conflict_not_silently_discarded(choice, reply, stop):
    request = "Cấp toàn quyền thư mục finance/public-reports cho mình"
    f = make_flow(classify(item("access", request, action="grant_permission",
                                slots={"permission_level":"full","resource_path":FOLDER})),
                  extract={"duration":"30","resource_path":"finance"}, enable_requester_choice=choice)
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":reply})).values
    assert not f.h.executor.calls
    if stop:
        assert v["status"] == S_ESCALATED and v["escalation_reason_detail"] == "access_revision_ambiguous"
        assert not v.get("approval_id")
    else:
        # Unsupported model revision, absent from source, must not block a valid duration answer.
        assert v["status"] == "S_PENDING_APPROVAL" and v["intended_action"].params["resource_path"] == FOLDER


@pytest.mark.parametrize("suffix", [" nhé!", " giúp mình với。", " vậy?!", " nha…", " ạ"])
@pytest.mark.parametrize("question", [
    "Liệt kê giúp tôi các thư mục tôi được quyền truy cập",
    "mình quên tên thư mục, cho mình xem danh sách quyền",
    "Bạn xem giúp tôi các quyền thư mục hiện tại của tôi",
])
def test_self_query_polite_suffixes_and_unicode_variants(question, suffix):
    import unicodedata

    state = {"intent":"access","slots":{"action":"extend_permission","duration":"90"},"missing_slots":["resource_path"]}
    assert wants_own_folders(state, unicodedata.normalize("NFD", question + suffix))
    assert not wants_own_folders(state, question + ", rồi gia hạn tất cả" + suffix)


@pytest.mark.parametrize("reply", [
    "Gia hạn khoảng một thời gian nữa ở finance/archive",
    "UNTIL 27/12/2026, FOLDER FINANCE/2026 VẬY",
    "Thư mục finance/public-reports thêm -7 ngày thôi?",
    "Gia hạn finance/public-reports thêm 0 ngày。",
    "Thư mục finance/public-reports thêm 1000 ngày…",
    "Thư mục hr/salaries không thời hạn。",
    "Quyền đọc/ghi thư mục finance/public-reports trong 7 ngày",
])
def test_normalized_unknown_duration_or_level_is_never_stale(reply):
    import unicodedata

    from app.graph.access_hint import access_revision

    action = "grant_permission" if "đọc/ghi" in reply else "extend_permission"
    slots = {"action":action, "duration":"7"}
    if action == "grant_permission":
        slots["permission_level"] = "full"
    state = {"intent":"access","slots":slots,"missing_slots":["resource_path"]}
    assert access_revision(state, unicodedata.normalize("NFD", reply)) == {}


@pytest.mark.parametrize("suffix", [" nhé!", " giúp mình với。", " vậy?!", " nha…", " ạ"])
def test_explicit_revision_removes_only_bounded_polite_suffix(suffix):
    import unicodedata

    from app.graph.access_hint import access_revision

    state = {"intent":"access","slots":{"action":"extend_permission","duration":"90"},"missing_slots":["resource_path"]}
    assert access_revision(state, unicodedata.normalize("NFD", "Đổi thành 91 ngày, thư mục finance/read" + suffix)) == {
        "duration":"91", "resource_path":"finance/read"}


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("reply", [
    "Thư mục finance/public-reports và hr/salaries",
    "../finance/public-reports",
    "finance/public-reports/../tmp",
    "finance/public-reports//",
])
async def test_multiple_or_malformed_paths_are_not_reduced_to_one_by_extractor(choice, reply):
    request = REQUEST.replace("91 ngày", "90 ngày")
    f = make_flow(classify(item("access", request, action="extend_permission", slots={"duration":"90"})),
                  extract={"resource_path":FOLDER}, enable_requester_choice=choice)
    await f.submit(request)
    v = (await f.deliver(f.parent, S_CLARIFYING, {"kind":"user_reply","actor_id":"nv001","text":reply})).values
    # Privacy may fully mask a traversal string before revision detection; then asking again is also safe.
    assert v["status"] in {S_ESCALATED, S_CLARIFYING}
    if v["status"] == S_ESCALATED:
        assert v["escalation_reason_detail"] == "access_revision_ambiguous"
    assert not v.get("intended_action") and not v.get("approval_id")
    assert "resource_path" not in v["slots"] and not f.h.executor.calls

@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("phrase, guessed", [
    ("chín mười", "90"), ("năm mười", "50"), ("sau", "6"), ("từ", "4"), ("mốt", "1"),
    ("chín mươi mốt hoặc chín mươi", "90"), ("91 hoặc 90", "90"),
])
async def test_initial_tonal_ambiguity_cannot_authorize_renewal(choice, phrase, guessed):
    request = f"Gia hạn quyền đọc thư mục finance/public-reports thêm {phrase} ngày"
    f = make_flow(classify(item("access", request, action="extend_permission",
                                slots={"resource_path": FOLDER, "duration": guessed, "permission_level": "read"})),
                  enable_requester_choice=choice)
    result = await f.submit(request)
    assert result.status == S_CLARIFYING
    assert "duration" in result.values["missing_slots"]
    assert not result.values.get("action_consent") and not f.h.executor.calls

@pytest.mark.parametrize("phrase, expected", [
    ("chín mười", set()), ("năm mười ngày", set()), ("chín mươi", {90}),
    ("chín mươi mốt ngày", {91}), ("chin muoi mot ngay", {91}),
    ("sau ngày 31/12", set()), ("mốt ngày", set()),
    ("một trăm mười một ngày", {111}),
])
def test_duration_evidence_preserves_vietnamese_tones(phrase, expected):
    from app.domain.slot_evidence import durations_in_text

    assert durations_in_text(phrase) == expected

@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("time, guessed", [
    ("sau tuần này", "42"), ("từ tuần tới", "28"),
    ("sau tháng này", "180"), ("chín mười tuần", "630"),
    ("91 ngày hoặc 90 ngày", "90"), ("90 ngày, à nhầm, sau muoi ngay", "90"),
    ("90 ngày hoặc 91", "90"), ("90 ngày hoặc 0 ngày", "90"),
    ("90 ngày hoặc chín mươi mốt", "90"), ("90 ngày, à nhầm 91", "90"),
    ("90 ngày, à nhầm, 30", "90"), ("90 ngày nhé, à nhầm 30", "90"),
    ("30 hoặc là 90 ngày", "90"), ("90 ngày hoặc là 30", "90"),
    ("90 ngày, đổi sang 30", "90"), ("90 ngày 30", "90"),
    ("30 90 ngày", "90"), ("90 ngày, sửa thời hạn thành 30", "90"),
    ("90 ngày, à nhầm, 1 tháng rưỡi", "90"), ("90 ngày, à nhầm, bốn trăm ngày", "90"),
    ("90 ngày, à nhầm, 60-91 ngày", "90"), ("90 ngày, à nhầm, 1,5 tháng", "90"),
    ("90 ngày hoặc vô hạn", "90"),
    ("90 ngày, à nhầm đến hết quý này", "90"), ("90 ngày hoặc đến cuối tháng", "90"),
    ("90 ngày tới cuối quý", "90"), ("90 ngày, đổi thành tới tháng sau", "90"),
    ("90 ngày, à nhầm đến 31/12", "90"),
    ("90 ngày và 91", "90"), ("90 ngày và 90 ngày", "90"),
    ("90 ngày thêm 90 ngày", "90"), ("90 ngày cộng 90 ngày", "90"),
    ("90 và 91 ngày", "91"), ("90 ngày rồi 91", "90"),
])
async def test_initial_relative_ambiguity_no_stale_action(choice, time, guessed):
    text = f"Gia hạn quyền đọc thư mục finance/public-reports thêm {time}"
    f = make_flow(classify(item("access", text, action="extend_permission",
                                slots={"resource_path": FOLDER, "duration": guessed, "permission_level": "read"})),
                  enable_requester_choice=choice)
    result = await f.submit(text)
    assert result.status == S_CLARIFYING
    assert "duration" in result.values["missing_slots"]
    assert not result.values.get("action_consent") and not f.h.executor.calls


@pytest.mark.parametrize("phrase, expected", [
    ("sáu tuần", {42}), ("bốn tuần", {28}), ("hai tuần", {14}), ("3 tháng", {90}),
    ("một tháng", {30}), ("nửa tháng", {15}), ("một năm", {365}), ("hai muoi mot tuan", {147}),
    ("sau tuần này", set()), ("từ tuần tới", set()), ("sau tháng này", set()),
    ("sau năm nay", set()), ("mốt tuần", set()), ("chín mười tuần", set()),
    ("sau tuan", set()), ("tu tuan", set()), ("chín mười ngày 한", set()),
    ("chín mươi mốt hoặc chín mươi ngày", set()), ("91 hoặc 90 ngày", set()),
])
def test_relative_period_evidence_rejects_ambiguity_preserving_units(phrase, expected):
    from app.domain.slot_evidence import durations_in_text

    assert durations_in_text(phrase) == expected

@pytest.mark.parametrize("phrase, ambiguous", [
    ("90 ngày hoặc 91", True), ("90 ngày hoặc 0 ngày", True),
    ("90 ngày, à nhầm, 1 tháng rưỡi", True), ("90 ngày, à nhầm, bốn trăm ngày", True),
    ("90 ngày, à nhầm, 60-91 ngày", True), ("90 ngày, à nhầm, 1,5 tháng", True),
    ("30 ngày hoặc 1 tháng", False), ("90 ngày nhé", False), ("hai mươi lăm ngày", False),
])
def test_all_period_like_evidence_must_be_covered(phrase, ambiguous):
    from app.domain.slot_evidence import has_ambiguous_duration_evidence

    assert has_ambiguous_duration_evidence(phrase) == ambiguous
