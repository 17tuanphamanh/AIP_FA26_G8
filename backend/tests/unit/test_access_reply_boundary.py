"""Bounded post-sanitize Access reply grammar and canonical compound duration evidence."""
import pytest
from app.domain.access_reply import bounded_access_reply
from app.domain.slot_evidence import durations_in_text
from app.domain.states import S_CLARIFYING, S_ESCALATED
from tests.unit._t20b import classify, item, make_flow
from tests.unit.test_access_sidequery import FOLDER, REQUEST


def spoken(n: int) -> str:
    digits = ["", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]
    hundreds, rest = divmod(n, 100)
    out = f"{digits[hundreds]} trăm " if hundreds else ""
    tens, ones = divmod(rest, 10)
    if hundreds and not tens and ones:
        out += "linh "
    if tens == 1:
        out += "mười "
    elif tens > 1:
        out += f"{digits[tens]} mươi "
    if ones:
        out += "lăm" if tens and ones == 5 else digits[ones]
    return out.strip()


@pytest.mark.parametrize("number", range(1,366))
def test_complete_vietnamese_number_phrase_grounding(number):
    assert durations_in_text(f"thêm {spoken(number)} ngày") == {number}


@pytest.mark.parametrize("utterance,expected", [
    ("hai mươi ba ngày", {23}), ("ba mươi ngày", {30}), ("một trăm linh một ngày", {101}),
    ("ba trăm sáu mươi lăm ngày", {365}), ("hai nghìn ba mươi ngày", set()),
    ("bốn trăm mười ngày", set()), ("-7 ngày", set()), ("0 ngày", set()), ("30.5 ngày", set()),
    ("một tháng rưỡi", set()), ("ba mươi ngày và hai tuần", {30,14}),
    ("một trăm linh bảy ngày hoặc 9 ngày", {107,9}), ("31/12/2026 ngày", set()),
])
def test_no_partial_or_invalid_duration_grounding(utterance, expected):
    assert durations_in_text(utterance) == expected


HELD = [
    ("extend", ",vĩnh viễn"), ("extend", " đến 2026-12-31"), ("extend", " đến 2026/12/31"),
    ("extend", " hạn 31/12/2026"), ("extend", " trong 24 giờ"), ("extend", " đến hết quý"),
    ("extend", " chỉ hôm nay"), ("extend", " đến thứ sáu"), ("extend", " ngắn hơn thôi"),
    ("extend", " một nửa thôi"), ("extend", " không phải 90 ngày"), ("extend", " không phải gia hạn"),
    ("full", " không cần toàn quyền"), ("full", " để đọc thôi"),
    ("full", " giảm quyền xuống mức thấp nhất"), ("full", " đổi quyền cho thấp hơn"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False, True])
@pytest.mark.parametrize("kind,residual", HELD)
async def test_heldout_unparsed_residual_never_builds_stale_action(choice, kind, residual):
    if kind == "extend":
        req=REQUEST.replace("91 ngày","90 ngày");action="extend_permission";slots={"duration":"90"}
    else:
        req="Cấp cho mình toàn quyền thư mục phòng trong 30 ngày";action="grant_permission";slots={"duration":"30","permission_level":"full"}
    f=make_flow(classify(item("access", req, action=action, slots=slots)),extract={"resource_path":FOLDER},
                enable_requester_choice=choice)
    await f.submit(req)
    v=(await f.deliver(f.parent,S_CLARIFYING,{"kind":"user_reply","actor_id":"nv001","text":FOLDER+residual})).values
    assert v["status"] in {S_ESCALATED,S_CLARIFYING}
    assert not v.get("action_consent") and not v.get("approval_id") and not f.h.executor.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False,True])
async def test_compound_duration_slot_reaches_intended_action(choice):
    req="Gia hạn quyền thư mục finance/public-reports"
    f=make_flow(classify(item("access",req,action="extend_permission",slots={"resource_path":FOLDER})),
                extract={"duration":"30"},enable_requester_choice=choice)
    await f.submit(req)
    v=(await f.deliver(f.parent,S_CLARIFYING,{"kind":"user_reply","actor_id":"nv001","text":"thêm ba mươi ngày"})).values
    assert v["slots"]["duration"] == "30" and v["intended_action"].params["duration_days"] == 30
    assert v["status"] == ("S_CLARIFYING" if choice else "S_CONFIRMING")


@pytest.mark.parametrize("text", [
    FOLDER, f"Thư mục {FOLDER} trong 90 ngày", f"Mình thấy thư mục là {FOLDER}",
    f"Đường dẫn {FOLDER} ạ", f"{FOLDER}, dùng 90 ngày như đã nói",
])
def test_plain_and_natural_grounded_path_reply_remains_accepted(text):
    state={"intent":"access","slots":{"action":"extend_permission","duration":"90"}}
    assert bounded_access_reply(state,{"resource_path":FOLDER},text)


@pytest.mark.parametrize("text", [f"{FOLDER} tùy bạn xử lý",f"{FOLDER} không cần quyền cũ",f"{FOLDER} nhưng làm khác nhé"])
def test_arbitrary_residual_cannot_disappear_even_if_model_gives_known_path(text):
    state={"intent":"access","slots":{"action":"extend_permission","duration":"90"}}
    assert not bounded_access_reply(state,{"resource_path":FOLDER},text)


@pytest.mark.parametrize("text,expected", [
    ("thêm 30 ngày nữa", {30}),("thêm ba mươi ngày nữa", {30}),
    ("them 30 ngay nua", {30}),("30 ngày nửa", set()),("một ngày rưỡi", set()),
])
def test_more_days_is_not_a_fraction(text,expected):
    assert durations_in_text(text) == expected


@pytest.mark.parametrize("text", ["30 ngày nữa","thời hạn ba mươi ngày","số ngày 30 ngày"])
def test_duration_only_with_grounded_wrappers_remains_accepted(text):
    s={"intent":"access","slots":{"action":"extend_permission","resource_path":FOLDER}}
    assert bounded_access_reply(s,{"duration":"30"},text)


@pytest.mark.parametrize("action,text", [
    ("grant_permission","xin quyền mới"),
    ("extend_permission","gia hạn quyền đã có"),
])
def test_grounded_action_selection_uses_existing_fixed_question_vocabulary(action,text):
    assert bounded_access_reply({"intent":"access","slots":{}},{"action":action},text)


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False,True])
@pytest.mark.parametrize("reply", [f"Thôi, {FOLDER}",f"Thôi nhé, {FOLDER}",f"{FOLDER},vĩnh viễn"])
@pytest.mark.parametrize("extract", [{"resource_path":FOLDER},{}])
async def test_leading_cancel_and_unparsed_empty_revision_cannot_preserve_old_scope(choice,reply,extract):
    req=REQUEST.replace("91 ngày","90 ngày")
    f=make_flow(classify(item("access",req,action="extend_permission",slots={"duration":"90"})),
                extract=extract,enable_requester_choice=choice)
    await f.submit(req)
    v=(await f.deliver(f.parent,S_CLARIFYING,{"kind":"user_reply","actor_id":"nv001","text":reply})).values
    assert v["status"] == S_ESCALATED
    assert not v.get("action_consent") and not v.get("approval_id") and not f.h.executor.calls


@pytest.mark.parametrize("text", [f"{FOLDER} thôi",f"{FOLDER}, vẫn 90 ngày như trước",f"Đường dẫn {FOLDER}, cần dùng 90 ngày ạ"])
@pytest.mark.parametrize("clean", [{"resource_path":FOLDER},{}])
def test_terminal_courtesy_and_plain_missed_slot_allow_progress(text,clean):
    s={"intent":"access","slots":{"action":"extend_permission","duration":"90"},"missing_slots":["resource_path"]}
    assert bounded_access_reply(s,clean,text)


@pytest.mark.parametrize("text,want", [
    ("mình không nhớ",True),("thôi",False),("thôi nhé",False),("không phải 90 ngày",False),
    ("không nhớ, vĩnh viễn",False),
])
def test_empty_extraction_cannot_treat_cancel_as_no_progress(text,want):
    s={"intent":"access","slots":{"action":"extend_permission","duration":"90"},"missing_slots":["resource_path"]}
    assert bounded_access_reply(s,{},text) is want


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [False,True])
@pytest.mark.parametrize("reply", ["đọc/ghi","Quyền đọc hoặc ghi","quyền chỉnh sửa / đọc nhé"])
async def test_ambiguous_new_permission_level_asks_for_exact_choice(choice,reply):
    req="Cấp quyền thư mục finance/public-reports trong 30 ngày"
    f=make_flow(classify(item("access",req,action="grant_permission",slots={"resource_path":FOLDER,"duration":"30"})),
                extract={"permission_level":"write"},enable_requester_choice=choice)
    await f.submit(req)
    v=(await f.deliver(f.parent,S_CLARIFYING,{"kind":"user_reply","actor_id":"nv001","text":reply})).values
    assert v["status"] == S_CLARIFYING and "permission_level" in v["missing_slots"]
    assert "permission_level" not in v["slots"] and not v.get("approval_id") and not f.h.executor.calls
