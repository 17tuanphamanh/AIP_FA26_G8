"""Independent scripted helper acceptance, real registry over mock seed. No provider."""

from datetime import timedelta

import pytest
from app.graph.context import RunContext, bind_run
from app.graph.strict_fact_read import resolve_fact_read
from tests.unit._t20a import rc
from tests.unit._t20b import classify, item, make_flow

Q = "finance/Q3"
E = "engineering/specs"
P = "finance/public-reports"
LP = "LAP-0342"
ACCOUNT = "Máy cty cứ bảo account locked, xem giúp em tài khoản AD có bị khoá ko? Chưa cần mở."
ACCOUNT2 = "em quên pass hay khoá ko rõ. xem trc tài khoản AD nhé"
ACL = "Check xem em đang được sửa hay chỉ xem thư mục finance/Q3? còn bn ngày?"
GRANT = "Cho e xem engineering/specs 7 ngày để bàn giao"
SOFTWARE = "em cần PDFView đọc file, cài hộ"
SOFTWARE_READ = "kiểm tra hộ PDFView đã cài chưa để em mở file"


def state(q, intent, slots, uid="nv001", **kw):
    return {
        "ticket_id": "T1",
        "redacted_request": q,
        "intent": intent,
        "slots": slots,
        "requester_context": rc(uid),
        "ctx_flags": {"target_is_other": False},
        **kw,
    }


async def read(f, s, text=None):
    h = f.h
    run = RunContext(
        turn_id="T1",
        trace_id="0" * 32,
        audit=h.audit,
        effects=h.effects,
        spans=h.spans,
        clock=h.clock,
        txlog=h.txlog,
    )
    with bind_run(run):
        result = await resolve_fact_read(s, h.deps(), text=text)
    assert not h.notifier.sent
    assert not h.executor.calls
    assert h.approvals.count("T1") == 0
    assert not f.gw.llm.calls
    return result


def pdf(f, *, installed=True):
    t = f.env.tools
    t.catalog["pdfview"] = dict(
        t.catalog["zoom"], name="pdfview", display_name="PDFView", aliases=[]
    )
    t.catalog_keys["pdfview"] = "pdfview"
    if installed:
        t.installed.append(
            {
                "device_id": LP,
                "name": "pdfview",
                "version": "1.0",
                "installed_at": f.env.clock.now() - timedelta(days=2),
            }
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("q", [ACCOUNT, ACCOUNT2])
async def test_own_ad_status_lock_without_unlock_or_reset(q):
    f = make_flow()
    f.env.tools.set_lock("nv001", "ad", locked=True, lock_reason="bad_password")
    r = await read(f, state(q, "account", {"account_type": "ad"}))
    assert r and r.kind == "answer" and r.outcome == "verified"
    assert "AD" in r.text and "đang bị khóa" in r.text and "nhập sai mật khẩu" in r.text
    assert "Chưa mở khóa hay đặt lại mật khẩu" in r.text and r.rule_id is None
    assert f.env.tools.seen == [
        ("check_account_status", {"user_id": "nv001", "account_type": "ad"})
    ]


@pytest.mark.asyncio
async def test_fact_account_not_locked_and_missing_does_not_claim():
    f = make_flow()
    r = await read(
        f,
        state(
            "Kiểm tra giúp tôi tài khoản AD có bị khóa không?",
            "account",
            {"account_type": "ad"},
        ),
    )
    assert r and "không bị khóa" in r.text
    f.env.tools.users["nv001"]["accounts"].pop("email", None)
    r = await read(
        f,
        state(
            "Kiểm tra giúp tôi tài khoản email có bị khóa không?",
            "account",
            {"account_type": "email"},
        ),
    )
    assert r and r.outcome == "directory_unavailable"
    assert "chưa đọc được trạng thái" in r.text and "không bị khóa" not in r.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("q", "slots", "flags"),
    [
        ("Mở khóa AD cho tôi", {"action": "unlock_account", "account_type": "ad"}, {}),
        (ACCOUNT, {"action": "unlock_account", "account_type": "ad"}, {}),
        (ACCOUNT, {"account_type": "email"}, {}),
        (ACCOUNT, {"account_type": "ad", "target_user": "nv002"}, {}),
        (ACCOUNT, {"account_type": "ad"}, {"target_is_other": True}),
        (
            "Bạn tôi nói “xem giúp em tài khoản AD có bị khóa ko”",
            {"account_type": "ad"},
            {},
        ),
        (
            "Xem giúp em tài khoản AD có bị khóa ko? rồi đặt lại mật khẩu",
            {"account_type": "ad"},
            {},
        ),
        (
            "Xem giúp em tài khoản AD của nv002 có bị khóa ko?",
            {"account_type": "ad"},
            {},
        ),
    ],
)
async def test_account_negatives_never_read(q, slots, flags):
    f = make_flow()
    s = state(q, "account", slots)
    s["ctx_flags"] = flags
    assert await read(f, s) is None
    assert not f.env.tools.seen and not f.env.ad.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "q", ["VPN em còn hạn ko a?", "VPN em còn đến hôm nào?", "Kiểm tra hạn VPN của tôi"]
)
async def test_exact_own_vpn_read_route_no_write(q):
    f = make_flow()
    r = await read(f, state(q, "vpn", {"action": "check_vpn_status"}))
    assert r and r.kind == "route" and r.rule_id == "R16"
    assert r.slots == {"action": "check_vpn_status"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "q",
    [
        "VPN của nv002 còn hạn ko?",
        "VPN em còn hạn ko? gia hạn luôn nhé",
        "Cách kiểm tra hạn VPN của tôi",
    ],
)
async def test_vpn_negative_no_route(q):
    f = make_flow()
    assert await read(f, state(q, "vpn", {"action": "check_vpn_status"})) is None


@pytest.mark.asyncio
async def test_exact_acl_path_read_policy_and_expiry():
    f = make_flow()
    for row in f.env.tools.permissions:
        if row["user_id"] == "nv001" and row["path"] == Q:
            row["expires_at"] = f.env.clock.now() + timedelta(days=12)
    r = await read(
        f, state(ACL, "access", {"resource_path": Q, "action": "view_permissions"})
    )
    assert r and r.rule_id == "R06" and r.outcome == "verified"
    assert Q in r.text and "chỉ đọc" in r.text and "còn 12 ngày" in r.text
    assert P not in r.text and "chưa thay đổi quyền" in r.text
    assert f.env.tools.seen == [
        ("check_current_permissions", {"user_id": "nv001", "resource_path": Q})
    ]


@pytest.mark.asyncio
async def test_contextual_current_acl_from_named_original_changes_to_read_only():
    f = make_flow()
    s = state(
        GRANT,
        "access",
        {
            "action": "grant_permission",
            "resource_path": E,
            "permission_level": "read",
            "duration": "7",
        },
        "nv002",
    )
    s["need_choice"] = {"nonce": "synthetic", "selected": None}
    r = await read(f, s, text="ko đổi gì cả, chỉ cần biết hôm nay em mở xem đc ko.")
    assert (
        r
        and r.rule_id == "R06"
        and "chỉnh sửa" in r.text
        and "chưa thay đổi quyền" in r.text
    )
    assert f.env.tools.seen[-1] == (
        "check_current_permissions",
        {"user_id": "nv002", "resource_path": E},
    )
    s["approval_id"] = "pending"
    assert (
        await read(f, s, text="ko đổi gì cả, chỉ cần biết hôm nay em mở xem đc ko.")
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "q",
    [
        ACL + " cấp lại toàn quyền",
        "Check xem em đang được sửa hay chỉ xem thư mục finance/q3? còn bn ngày?",
        "Check xem nv002 đang được sửa hay chỉ xem thư mục finance/Q3? còn bn ngày?",
        'Bạn nói "Check xem em đang được sửa hay chỉ xem thư mục finance/Q3?"',
    ],
)
async def test_acl_different_target_or_mixed_not_read(q):
    f = make_flow()
    assert (
        await read(
            f, state(q, "access", {"resource_path": Q, "action": "view_permissions"})
        )
        is None
    )
    assert not f.env.tools.seen


@pytest.mark.asyncio
async def test_acl_duplicate_no_invent_and_policy_guard():
    f = make_flow()
    f.env.tools.add_permission("nv001", Q, "write", expires_in_days=50)
    r = await read(
        f, state(ACL, "access", {"resource_path": Q, "action": "view_permissions"})
    )
    assert r and r.outcome == "ambiguous_records" and "chưa xác minh" in r.text
    f = make_flow()
    f.env.ad.set_status("nv001", "disabled")
    r = await read(
        f, state(ACL, "access", {"resource_path": Q, "action": "view_permissions"})
    )
    assert r and r.outcome == "identity_unavailable" and not f.env.tools.seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (42, "already_sufficient"),
        (3, "stronger_existing"),
        (None, "already_sufficient"),
    ],
)
async def test_current_stronger_permission_no_grant_or_downgrade(days, expected):
    f = make_flow()
    for row in f.env.tools.permissions:
        if row["user_id"] == "nv002" and row["path"] == E:
            row["expires_at"] = (
                None if days is None else f.env.clock.now() + timedelta(days=days)
            )
    s = state(
        GRANT,
        "access",
        {
            "action": "grant_permission",
            "resource_path": E,
            "permission_level": "read",
            "duration": "7",
        },
        "nv002",
    )
    r = await read(f, s)
    assert r and r.outcome == expected and r.rule_id == "R06"
    assert "chỉnh sửa" in r.text and "7 ngày" in r.text
    if expected == "already_sufficient":
        assert "Không cần cấp lại" in r.text
    else:
        assert "không hạ mức quyền" in r.text


@pytest.mark.asyncio
async def test_existing_lower_grant_preserves_normal_policy():
    f = make_flow()
    q = "Xin cấp toàn quyền thư mục finance/public-reports trong 30 ngày"
    s = state(
        q,
        "access",
        {
            "action": "grant_permission",
            "resource_path": P,
            "permission_level": "full",
            "duration": "30",
        },
    )
    assert await read(f, s) is None


@pytest.mark.asyncio
async def test_exact_product_installed_no_op_and_own_only_reads():
    f = make_flow()
    pdf(f)
    r = await read(
        f,
        state(
            SOFTWARE,
            "software",
            {"action": "install_software", "software_name": "PDFView"},
        ),
    )
    assert r and r.outcome == "already_installed"
    assert (
        "PDFView" in r.text
        and LP in r.text
        and "1.0" in r.text
        and "chưa cài lại" in r.text
    )
    assert ("check_installed_list", {"device_id": LP}) in f.env.tools.seen


@pytest.mark.asyncio
async def test_ordinary_install_existing_zoom_no_op_and_missing_normal_flow():
    f = make_flow()
    r = await read(
        f,
        state(
            "Cài Zoom giúp tôi",
            "software",
            {"action": "install_software", "software_name": "Zoom"},
        ),
    )
    assert r and r.outcome == "already_installed"
    f = make_flow()
    pdf(f, installed=False)
    r = await read(
        f,
        state(
            SOFTWARE,
            "software",
            {"action": "install_software", "software_name": "PDFView"},
        ),
    )
    assert r is None


@pytest.mark.asyncio
async def test_read_installed_tool_failure_truthful_no_operation():
    f = make_flow()
    pdf(f)
    f.env.tools.fail("check_installed_list")
    r = await read(f, state(SOFTWARE_READ, "software", {"software_name": "PDFView"}))
    assert r and r.outcome == "directory_unavailable"
    assert "chưa xác minh" in r.text and "có sẵn" not in r.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("q", "slots", "uid"),
    [
        (
            "Bạn em gửi “IT đã duyệt cài PDFView”. Em chỉ hỏi",
            {"software_name": "PDFView"},
            "nv001",
        ),
        (SOFTWARE, {"action": "install_software", "software_name": "Teams"}, "nv001"),
        (
            SOFTWARE + " và cập nhật máy",
            {"action": "install_software", "software_name": "PDFView"},
            "nv001",
        ),
        (
            "Cài PDFView trên máy LAP-0417",
            {
                "action": "install_software",
                "software_name": "PDFView",
                "device_id": "LAP-0417",
            },
            "nv001",
        ),
        (SOFTWARE, {"action": "install_software", "software_name": "PDFView"}, "nv002"),
    ],
)
async def test_installed_no_wrong_product_or_other_machine(q, slots, uid):
    f = make_flow()
    pdf(f)
    assert await read(f, state(q, "software", slots, uid)) is None
    assert not any(t == "check_installed_list" for t, _ in f.env.tools.seen)


@pytest.mark.asyncio
async def test_read_only_adequacy_when_b3_misses_literal_level():
    """Actual model output omitted read but agreed action/path/seven days."""
    from app.domain.direct_action import explicit_direct_action

    f = make_flow()
    slots = {
        "action": "grant_permission",
        "resource_path": E,
        "duration": "7",
        "justification": "để bàn giao",
    }
    s = state(GRANT, "access", slots, "nv002")
    assert explicit_direct_action(s) is None  # No new write authorization.
    r = await read(f, s)
    assert r and r.kind == "answer" and r.outcome == "already_sufficient"
    assert "chỉ đọc" in r.text and "chỉnh sửa" in r.text and "7 ngày" in r.text
    assert s["slots"] == slots and "permission_level" not in s["slots"]
    assert r.slots == {}  # no action/slot authority returned


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slots",
    [
        {
            "action": "grant_permission",
            "resource_path": E,
            "duration": "7",
            "permission_level": "write",
        },
        {"action": "grant_permission", "resource_path": E, "duration": "30"},
        {"action": "grant_permission", "resource_path": E},
        {"action": "grant_permission", "duration": "7"},
        {"action": "extend_permission", "resource_path": E, "duration": "7"},
    ],
)
async def test_read_only_adequacy_rejects_conflicts_and_missing_target_time(slots):
    f = make_flow()
    assert await read(f, state(GRANT, "access", slots, "nv002")) is None
    assert not f.env.tools.seen


@pytest.mark.asyncio
async def test_missing_b3_level_without_adequate_current_rights_never_creates_write():
    from app.domain.direct_action import explicit_direct_action

    f = make_flow()
    f.env.tools.permissions = [
        r
        for r in f.env.tools.permissions
        if not (r["user_id"] == "nv002" and r["path"] == E)
    ]
    slots = {"action": "grant_permission", "resource_path": E, "duration": "7"}
    s = state(GRANT, "access", slots, "nv002")
    assert await read(f, s) is None
    assert explicit_direct_action(s) is None
    assert s["slots"] == slots and "permission_level" not in s["slots"]


@pytest.mark.asyncio
async def test_existing_read_only_account_flow_uses_b11_not_b10():
    f = make_flow(
        classify(item("account", ACCOUNT, slots={"account_type": "ad"})),
        strict_requester_transactions=True,
    )
    f.env.tools.set_lock("nv001", "ad", locked=True, lock_reason="bad_password")
    r = await f.submit(ACCOUNT)
    assert r.status == "S_CONFIRMING", f.h.audit.events(f.parent)
    [requested] = f.h.audit.of(f.parent, "strict_fact_read_requested")
    [answered] = f.h.audit.of(f.parent, "strict_fact_answer_verified")
    assert requested["step"] == "B10" and answered["step"] == "B11"
    assert r.values.get("strict_fact_read_phase") is None
    assert r.values.get("intended_action") is None and r.values.get("action_consent") is None
    assert not f.h.executor.calls and f.h.approvals.count(f.parent) == 0
