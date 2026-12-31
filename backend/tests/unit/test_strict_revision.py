import pytest
from app.domain.requester_choice import read_action_consent
from app.domain.states import S_CLARIFYING, S_ESCALATED, S_REJECTED
from tests.unit._t20b import classify, item, make_flow


@pytest.mark.asyncio
async def test_natural_own_device_selection_negates_other_offered_device():
    text = "gia han vpn cho máy em cầm đi họp đi"
    f = make_flow(classify(item("vpn", text, action="renew_vpn_cert")), strict_requester_transactions=True)
    f.env.vpn.devices["PC-0977"]["registered"] = True
    r = await f.submit(text, "nv002")
    assert r.status == S_CLARIFYING
    assert set(r.values["smart_scope_options"]["values"]) == {"LAP-0417", "PC-0977"}
    r = await f.deliver(f.parent, r.status, {"kind":"user_reply", "actor_id":"nv002", "text":"Máy mượn PC-0977, ko phải LAP-0417"})
    assert r.values["slots"]["device_id"] == "PC-0977"
    assert not f.h.executor.calls and not f.h.approvals.count(f.parent)


@pytest.mark.asyncio
@pytest.mark.parametrize("change",["khoan, đọc 3 ngày thôi, không sửa","đổi lại chỉ đọc ba ngày thôi"])
async def test_scope_reduction_restarts_exact_consent(change):
    q="xin sửa finance/public-reports 30 ngày"
    new="Xin quyền đọc finance/public-reports 3 ngày"
    f=make_flow([
        classify(item("access",q,action="grant_permission",slots={"resource_path":"finance/public-reports","permission_level":"write","duration":"30"})),
        classify(item("access",new,action="grant_permission",slots={"resource_path":"finance/public-reports","permission_level":"read","duration":"3"})),
    ],strict_requester_transactions=True)
    f.env.tools.permissions[:]=[x for x in f.env.tools.permissions if (x["user_id"],x["path"])!=("nv002","finance/public-reports")]
    r=await f.submit(q,"nv002")
    old=read_action_consent(r.values.get("action_consent")); assert old and old.operation.rule_id=="R09"
    r=await f.deliver(f.parent,r.status,{"kind":"user_reply","actor_id":"nv002","text":change})
    fresh=read_action_consent(r.values.get("action_consent"))
    assert fresh and fresh.nonce != old.nonce and fresh.selected is None
    assert fresh.operation.parameters != old.operation.parameters
    assert {p.name:p.value for p in fresh.operation.parameters}=={"resource_path":"finance/public-reports","permission_level":"read","duration_days":3}
    assert not f.h.executor.calls and not f.h.approvals.count(f.parent)
    r=await f.deliver(f.parent,r.status,{"kind":"user_reply","actor_id":"nv002","text":"XÁC NHẬN "+old.nonce})
    assert r.status==S_ESCALATED and not f.h.executor.calls and not f.h.approvals.count(f.parent)


@pytest.mark.asyncio
async def test_natural_cancel_exact_current_grant_no_escalation():
    q="Xin quyền đọc engineering/specs 7 ngày"
    f=make_flow(classify(item("access",q,action="grant_permission",slots={"resource_path":"engineering/specs","permission_level":"read","duration":"7"})),strict_requester_transactions=True)
    f.env.tools.permissions[:]=[x for x in f.env.tools.permissions if (x["user_id"],x["path"])!=("nv001","engineering/specs")]
    r=await f.submit(q);assert read_action_consent(r.values.get("action_consent"))
    r=await f.deliver(f.parent,r.status,{"kind":"user_reply","actor_id":"nv001","text":"thôi, không xin folder nữa"})
    assert r.status==S_REJECTED and not f.h.executor.calls and not f.h.approvals.count(f.parent)
