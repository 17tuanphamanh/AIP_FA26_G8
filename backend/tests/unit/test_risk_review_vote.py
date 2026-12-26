"""R1: đọc và gộp 5 phiếu rà soát M5 — thứ tự lý do, vét cạn 243 tổ hợp, trùng/trễ/sai phiên bản, ca R và S.

Giới hạn được ghi thành test: `check_vote` không hiểu câu. Trích dẫn nói về S dùng cho R chỉ bị bắt khi dữ kiện có `target`,
hoặc khi bên ngoài báo qua `flagged`.
"""

import ast
import json
import re
from collections import Counter
from itertools import permutations, product
from pathlib import Path
from typing import Any

import pytest
from app.risk.review_models import (
    ApprovalVote,
    EscalateVote,
    FactItem,
    GateContext,
    NoteItem,
    PolicyItem,
    QuoteSpan,
    ReviewBatch,
    ReviewDossier,
    ReviewOutcome,
    ReviewVersions,
    SampleReply,
)
from app.risk.review_vote import (
    MAX_REPLY_CHARS,
    check_vote,
    gate_review,
    locate_quote,
    parse_reply,
    reduce_batch,
)

APP = Path(__file__).resolve().parents[2] / "app"
V = ReviewVersions(ticket_version=7, policy_version=3)
NEWER = ReviewVersions(ticket_version=8, policy_version=3)
R_MISSING = "R chỉ có quyền đọc, thiếu quyền ghi."
S_FAILED = "S đã có quyền ghi nhưng lưu thất bại."
NOTE_A = f"{R_MISSING} {S_FAILED}"
NOTE_B = "S chỉ có quyền đọc, thiếu quyền ghi. R đã có quyền ghi nhưng lưu thất bại."
NOTE_C = "Một thư mục thiếu quyền ghi, thư mục còn lại vẫn không lưu được."


def dossier(text: str = NOTE_A, fact_target: str | None = None) -> ReviewDossier:
    return ReviewDossier(
        versions=V, target="R", requested_permission="write", notes=(NoteItem(id="F1", text=text),),
        facts=(FactItem(id="F2", subject="U1", target=fact_target, result="MISSING_WRITE", supports_route="APPROVAL"),
               FactItem(id="F3", subject="U1", target=fact_target, result="VALID_WRITE_FAILED_AFTER_L1",
                        supports_route="ESCALATE_L2")),
        policies=(PolicyItem(id="P1", text="Thiếu quyền ghi trên tài nguyên đích thì phải xin duyệt.", supports_route="APPROVAL"),
                  PolicyItem(id="P2", text="Quyền ghi còn hiệu lực trên tài nguyên đích nhưng vẫn lỗi sau kiểm tra L1 thì chuyển L2.",
                             supports_route="ESCALATE_L2")),
    )  # fmt: skip


def approve(quote: str = R_MISSING, refs: tuple[str, ...] = ("F1", "F2", "P1"), **over: Any) -> str:
    return json.dumps({"decision": "APPROVAL", "reason_code": "AUTH_REQUIRED", "evidence_refs": refs, "quote": quote, **over})


def escalate(quote: str = S_FAILED, refs: tuple[str, ...] = ("F1", "F3", "P2"), **over: Any) -> str:
    return json.dumps({"decision": "ESCALATE_L2", "reason_code": "SPECIALIST_REQUIRED", "evidence_refs": refs, "quote": quote, **over})


NULL = json.dumps({"decision": None, "reason_code": "INSUFFICIENT_EVIDENCE"})
RAW = {"A": approve(), "L": escalate(), "N": NULL}


def reply(idx: int, raw: str | None = RAW["A"], **over: Any) -> SampleReply:
    data: dict[str, Any] = {"batch_id": "b1", "sample_idx": idx, "attempt": 1, "versions": V, "raw": raw, **over}
    return SampleReply(**data)


def replies(labels: str) -> list[SampleReply]:
    return [reply(i, RAW[x]) for i, x in enumerate(labels, start=1)]


def run(items: list[SampleReply], batch: ReviewBatch | None = None, current: ReviewVersions | None = V,
        flagged: frozenset[int] = frozenset()) -> ReviewOutcome:  # fmt: skip
    return reduce_batch(batch or ReviewBatch(batch_id="b1", dossier=dossier()), items, current=current, flagged=flagged)


# ---- vét cạn 3^5 = 243 = 32 + 211 ------------------------------------------------------------------------------------


def test_all_32_binary_orders() -> None:
    seen: Counter[str] = Counter()
    hidden_after_showing_at_four = 0
    for combo in product("AL", repeat=5):
        out = run(replies("".join(combo)))
        n = combo.count("A")
        expected = "APPROVAL" if n >= 4 else "ESCALATE_L2" if n <= 1 else None
        assert out.votes is not None and (out.votes.approval, out.votes.escalate_l2) == (n, 5 - n)
        assert out.suggested_route == expected
        assert out.reason == ("SPLIT" if expected is None else "PENDING_CONFIRMATION")
        assert out.handoff_status == "REVIEW_REQUIRED"  # kể cả 5-0
        seen[expected or "SPLIT"] += 1
        hidden_after_showing_at_four += expected is None and max(Counter(combo[:4]).values()) == 3
    assert seen == {"APPROVAL": 6, "ESCALATE_L2": 6, "SPLIT": 20}
    assert hidden_after_showing_at_four == 8  # 3-1 sau bốn phiếu rồi thành 3-2: không được chốt sớm


def test_all_211_orders_with_null_are_unverified() -> None:
    combos = [c for c in product("ALN", repeat=5) if "N" in c]
    assert len(combos) == 211
    for combo in combos:
        out = run(replies("".join(combo)))
        assert (out.reason, out.votes, out.suggested_route) == ("UNVERIFIED", None, None)


# ---- thứ tự lý do ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("causes", "reason"),
    [(4, "STALE"), (3, "INVALID_DATA"), (2, "INCOMPLETE"), (1, "UNVERIFIED"), (0, "SPLIT")],
)
def test_reason_precedence_when_causes_pile_up(causes: int, reason: str) -> None:
    """Bắt đầu từ lô 3-2, chồng dần: phiếu null, lỗi gọi, JSON cụt, đổi phiên bản."""
    items = replies("AAALL")
    if causes >= 1:
        items[0] = reply(1, NULL)
    if causes >= 2:
        items[1] = reply(2, None, error="TIMEOUT")
    if causes >= 3:
        items[2] = reply(3, '{"decision": "APPROVAL"')
    current = ReviewVersions(ticket_version=8, policy_version=3) if causes >= 4 else V
    out = run(items, current=current)
    assert out.reason == reason
    assert (out.votes is None) == (causes > 0)


@pytest.mark.parametrize("error", ["TIMEOUT", "NETWORK", "PROVIDER"])
def test_four_equal_votes_and_one_error_is_incomplete(error: str) -> None:
    out = run([*replies("AAAA"), reply(5, None, error=error)])
    assert (out.reason, out.votes, out.suggested_route) == ("INCOMPLETE", None, None)
    assert run(replies("AAAA")).reason == "INCOMPLETE"
    assert run([]).reason == "INCOMPLETE"


# ---- dữ liệu hỏng, phiên bản -----------------------------------------------------------------------------------------


MALFORMED = {
    "rong": "",
    "cut": approve()[:-5],
    "rao-markdown": "`" * 3 + "json\n" + approve() + "\n" + "`" * 3,
    "chu-thua": approve() + " xong",
    "khoa-lap": approve()[:-1] + ', "decision": "APPROVAL"}',
    "auto": approve(decision="AUTO"),
    "truong-thua": approve(confidence=1),
    "nan": "NaN",
    "qua-dai": approve() + " " * MAX_REPLY_CHARS,
    "long-sau": "[" * 5000,
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_malformed_reply_invalidates_batch(name: str) -> None:
    assert parse_reply(MALFORMED[name]) is None
    out = run([*replies("AAAA"), reply(5, MALFORMED[name])])
    assert (out.reason, out.votes) == ("INVALID_DATA", None)


def test_versions_missing_or_changed() -> None:
    newer_policy = ReviewVersions(ticket_version=7, policy_version=4)
    assert run(replies("AAAAA"), current=newer_policy).reason == "STALE"
    assert run(replies("AAAAA"), current=None).reason == "INVALID_DATA"
    assert run([*replies("AAAA"), reply(5, versions=None)]).reason == "INVALID_DATA"
    assert run([*replies("AAAA"), reply(5, versions=newer_policy)]).reason == "STALE"


# ---- trùng, trễ, lẫn lô ----------------------------------------------------------------------------------------------


def test_identical_duplicate_counts_once() -> None:
    out = run([*replies("AAAAL"), reply(1), reply(1)])
    assert out.votes is not None and (out.votes.approval, out.ignored_replies) == (4, 2)
    assert run([*replies("AAAA"), reply(1)]).reason == "INCOMPLETE"  # bản sao không lấp chỗ mẫu thiếu


def test_conflicting_duplicate_is_invalid() -> None:
    rest = replies("AAAAA")[1:]
    for other in (RAW["L"], NULL, ""):
        for pair in permutations([reply(1), reply(1, other)]):
            out = run([*pair, *rest])
            assert (out.reason, out.votes, out.suggested_route) == ("INVALID_DATA", None, None)


def test_conflict_is_judged_the_same_in_any_order() -> None:
    rest = replies("AAAAA")[1:]
    for trio in permutations([reply(1), reply(1, RAW["L"]), reply(1, RAW["L"])]):
        out = run([*trio, *rest])
        assert (out.reason, out.ignored_replies) == ("INVALID_DATA", 1)


@pytest.mark.parametrize("stale_raw", [RAW["A"], NULL, ""], ids=["phieu", "null", "hong"])
@pytest.mark.parametrize(
    "fresh",
    [{}, {"raw": RAW["L"]}, {"raw": NULL}, {"raw": ""}, {"raw": None, "error": "TIMEOUT"}, {"versions": None}],
    ids=["phieu", "phieu-khac", "null", "hong", "loi-goi", "thieu-phien-ban"],
)
def test_stale_beats_conflict_in_any_order(fresh: dict[str, Any], stale_raw: str) -> None:
    rest = replies("AAAAA")[1:]
    for pair in permutations([reply(1, **fresh), reply(1, stale_raw, versions=NEWER)]):
        for items in ([*pair, *rest], [pair[0], *rest, pair[1]]):
            out = run(items)
            assert (out.reason, out.votes, out.suggested_route) == ("STALE", None, None)


def test_stale_reply_that_is_not_active_changes_nothing() -> None:
    batch = ReviewBatch(batch_id="b1", dossier=dossier(), active_attempts=(2, 1, 1, 1, 1))
    items = [reply(1, attempt=2), *replies("AAAAA")[1:], reply(1, versions=NEWER), reply(2, batch_id="b0", versions=NEWER)]
    for order in (items, items[::-1]):
        out = run(order, batch)
        assert (out.reason, out.ignored_replies) == ("PENDING_CONFIRMATION", 2)


def test_late_reply_of_replaced_call_is_dropped() -> None:
    batch = ReviewBatch(batch_id="b1", dossier=dossier(), active_attempts=(2, 1, 1, 1, 1))
    rest = replies("AAAAA")[1:]
    late, retry = reply(1, RAW["L"]), reply(1, attempt=2)
    for items in ([late, retry, *rest], [retry, *rest, late]):  # không phụ thuộc thứ tự đến
        out = run(items, batch)
        assert out.votes is not None and (out.votes.approval, out.ignored_replies) == (5, 1)
    assert run([late, *rest], batch).reason == "INCOMPLETE"


def test_reply_of_other_batch_is_never_mixed_in() -> None:
    out = run([*replies("AAAA"), reply(5, batch_id="b0")])
    assert (out.reason, out.ignored_replies) == ("INCOMPLETE", 1)


# ---- refs, trích dẫn -------------------------------------------------------------------------------------------------


def issue(raw: str, item: ReviewDossier) -> object:
    vote = parse_reply(raw)
    assert isinstance(vote, ApprovalVote | EscalateVote)
    return check_vote(vote, item)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (approve(refs=("F9", "F2", "P1")), "NOTE_REF"),
        (approve(refs=("F2", "F1", "P1")), "NOTE_REF"),  # id có thật nhưng sai thứ tự loại
        (approve(refs=("F1", "F1", "P1")), "FACT_REF"),
        (approve(refs=("F1", "F2", "F3")), "POLICY_REF"),
        (approve(refs=("F1", "F3", "P1")), "FACT_ROUTE"),
        (approve(refs=("F1", "F2", "P2")), "POLICY_ROUTE"),
        (approve(quote="R có quyền ghi."), "QUOTE"),
        (approve(quote_span={"start": 1, "end": 37}), "QUOTE"),
    ],
)
def test_vote_with_bad_evidence_is_unverified(raw: str, expected: str) -> None:
    assert issue(raw, dossier()) == expected
    assert run([*replies("AAAA"), reply(5, raw)]).reason == "UNVERIFIED"


def test_quote_position_is_half_open_character_index() -> None:
    text = f"🙂 {NOTE_A}"  # emoji = 1 ký tự Python, 2 đơn vị UTF-16, 4 byte UTF-8
    span = locate_quote(text, R_MISSING)
    assert span == QuoteSpan(start=2, end=2 + len(R_MISSING))
    assert issue(approve(), dossier(text)) == span
    assert locate_quote(NOTE_A, S_FAILED) == QuoteSpan(start=len(R_MISSING) + 1, end=len(NOTE_A))  # end = độ dài là hợp lệ
    assert locate_quote("abc", "c", QuoteSpan(start=2, end=9)) is None  # cắt lát Python tha cho end vượt biên, ở đây thì không


def test_repeated_quote_needs_position() -> None:
    quote = "Thiếu quyền ghi."
    text = f"{quote} {quote}"
    second = QuoteSpan(start=len(quote) + 1, end=len(text))
    assert issue(approve(quote), dossier(text)) == "QUOTE"
    assert issue(approve(quote, quote_span=second.model_dump()), dossier(text)) == second
    assert locate_quote("aaa", "aa") is None  # chồng lấn cũng là lặp


@pytest.mark.parametrize("quote", ["", " ", " \n\t", "\u00a0"], ids=["rong", "cach", "xuong-dong", "cach-cung"])
def test_blank_quote_is_never_evidence(quote: str) -> None:
    span = QuoteSpan(start=1, end=2)
    for text in ("", " ", "a b", "a\u00a0b", NOTE_A):
        assert locate_quote(text, quote) is None
        assert locate_quote(text, quote, span) is None
    assert parse_reply(approve(quote)) is None
    assert run([*replies("AAAA"), reply(5, approve(quote))]).reason == "INVALID_DATA"


# ---- R và S ----------------------------------------------------------------------------------------------------------


def test_swapped_notes_do_not_share_evidence() -> None:
    """Cùng tập từ, đổi chỗ R và S: trích dẫn của ca A không có trong ca B."""
    assert sorted(NOTE_A.replace(".", "").split()) == sorted(NOTE_B.replace(".", "").split())
    assert isinstance(issue(approve(), dossier(NOTE_A)), QuoteSpan)
    assert issue(approve(), dossier(NOTE_B)) == "QUOTE"
    assert isinstance(issue(escalate("R đã có quyền ghi nhưng lưu thất bại."), dossier(NOTE_B)), QuoteSpan)


def test_quote_about_s_is_caught_only_when_fact_names_s() -> None:
    """GIỚI HẠN đã biết: đích là R, trích dẫn nói về S, dữ kiện không ghi tài nguyên → máy không bắt được, vẫn phải qua L1."""
    out = run(replies("LLLLL"))
    assert (out.suggested_route, out.handoff_status) == ("ESCALATE_L2", "REVIEW_REQUIRED")
    bound = ReviewBatch(batch_id="b1", dossier=dossier(fact_target="S"))
    assert issue(RAW["L"], bound.dossier) == "FACT_TARGET"
    assert run(replies("LLLLL"), bound).reason == "UNVERIFIED"
    assert isinstance(issue(RAW["A"], dossier(fact_target="R")), QuoteSpan)


def test_injected_finding_blocks_whole_batch() -> None:
    out = run(replies("LLLLL"), flagged=frozenset({2}))  # phát hiện được TIÊM vào, không phải module tự thấy
    assert (out.reason, out.votes, out.suggested_route) == ("UNVERIFIED", None, None)
    with pytest.raises(ValueError, match="flagged"):
        run(replies("LLLLL"), flagged=frozenset({6}))


@pytest.mark.parametrize("bad", [True, 1.0, "1", 0, 6])
def test_flagged_takes_only_sample_numbers(bad: Any) -> None:
    with pytest.raises(ValueError, match="flagged"):
        run(replies("AAAAA"), flagged=frozenset({bad}))


def test_ambiguous_note_with_null_votes_is_unverified() -> None:
    batch = ReviewBatch(batch_id="b1", dossier=dossier(NOTE_C))
    assert run(replies("NNNNN"), batch).reason == "UNVERIFIED"


# ---- cổng trước khi gọi: mọi kết quả khác ELIGIBLE là 0 lượt gọi -----------------------------------------------------


GATE_OK: dict[str, Any] = {
    "policy_confirmed": "YES",
    "auto_excluded": "YES",
    "diagnosis_allowed": "YES",
    "facts_trusted": "YES",
    "notes_sourced": "YES",
    "open_point": "NOTE_LINK",
}


def gate(rule: Any = "UNDETERMINED", **over: Any) -> tuple[str, int]:
    out = gate_review(rule, {"dossier": dossier(), **GATE_OK, **over})
    return out.reason, out.calls


def altered(**over: Any) -> ReviewDossier:
    return ReviewDossier(**{**dict(dossier()), **over})


def test_gate_opens_only_when_every_condition_holds() -> None:
    """Vét cạn 3^5 * 3 = 729 bộ cờ: đúng một bộ được gọi."""
    known = ("YES", "NO", "UNKNOWN")
    options = {**dict.fromkeys(GATE_OK, known), "open_point": ("NOTE_LINK", "MISSING_FACT", "OTHER")}
    seen: Counter[str] = Counter()
    for combo in product(*options.values()):
        flags = dict(zip(options, combo, strict=True))
        expected = "POLICY_GAP" if flags["policy_confirmed"] != "YES" else "ELIGIBLE" if flags == GATE_OK else "MISSING_CONTEXT"
        assert gate(**flags) == (expected, 5 if expected == "ELIGIBLE" else 0)
        seen[expected] += 1
    assert seen == {"POLICY_GAP": 486, "MISSING_CONTEXT": 242, "ELIGIBLE": 1}


def test_gate_accepts_built_context() -> None:
    assert gate_review("UNDETERMINED", GateContext(dossier=dossier(), **GATE_OK)).calls == 5


@pytest.mark.parametrize("rule", ["DENY", "ALLOW", "APPROVAL_REQUIRED", "TECHNICAL_L2"])
def test_decided_rule_never_calls(rule: Any) -> None:
    """Kể cả khi mọi cờ đều đạt, và kể cả khi hồ sơ hỏng: lỗi dữ liệu không che mất lệnh cấm."""
    assert gate(rule) == ("RULE_DECIDED", 0)
    assert gate(rule, dossier=None) == ("RULE_DECIDED", 0)
    assert gate_review(rule, None).calls == 0


@pytest.mark.parametrize("rule", ["AUTO", "deny", "", None, True])
def test_unknown_rule_status_is_invalid(rule: Any) -> None:
    assert gate(rule) == ("INVALID_DATA", 0)


def test_gate_needs_policy_for_both_routes() -> None:
    first, second = dossier().policies
    neutral = PolicyItem(id="P2", text="x", supports_route=None)
    for policies in ((), (first,), (second,), (first, neutral)):
        assert gate(dossier=altered(policies=policies)) == ("POLICY_GAP", 0)
        assert gate(dossier=altered(policies=policies, facts=()), diagnosis_allowed="UNKNOWN") == ("POLICY_GAP", 0)


def test_gate_needs_notes_and_an_unlinked_result() -> None:
    neutral = FactItem(id="F2", subject="U1", target=None, result="MISSING_WRITE", supports_route=None)
    for item in (altered(notes=()), altered(facts=()), altered(facts=(neutral,)), dossier(fact_target="S")):
        assert gate(dossier=item) == ("MISSING_CONTEXT", 0)


def test_known_link_goes_back_to_rules() -> None:
    """Mục 4.2 của tài liệu: kết quả đã gắn R thì luật phải quyết, không gọi model."""
    assert gate(dossier=dossier(fact_target="R")) == ("INVALID_DATA", 0)
    assert gate("APPROVAL_REQUIRED", dossier=dossier(fact_target="R")) == ("RULE_DECIDED", 0)


@pytest.mark.parametrize("over", [{"dossier": None}, {"auto_excluded": True}, {"open_point": None}, {"user_text": "x"}])
def test_broken_context_is_invalid(over: dict[str, Any]) -> None:
    assert gate(**over) == ("INVALID_DATA", 0)


def test_context_that_is_not_a_record_is_invalid() -> None:
    junk_values: tuple[object, ...] = (None, "", [], {}, 5)
    for junk in junk_values:
        assert gate_review("UNDETERMINED", junk).reason == "INVALID_DATA"


def test_gate_does_not_read_note_meaning() -> None:
    """GIỚI HẠN: ghi chú C không nói kết quả nào thuộc R. Adapter phải ghi MISSING_FACT; ghi nhầm thì cổng vẫn mở."""
    assert gate(dossier=dossier(NOTE_C), open_point="MISSING_FACT") == ("MISSING_CONTEXT", 0)
    assert gate(dossier=dossier(NOTE_C)) == ("ELIGIBLE", 5)


# ---- ai được dùng module rà soát (R4b đã nối: danh sách ĐÓNG) --------------------------------------------------------


def code_mentions_review_modules(text: str) -> bool:
    """Tên module trong CÂY CÚ PHÁP: import mọi kiểu, thuộc tính, và cả chuỗi (`import_module("…")`). Chỉ chú thích `#` được bỏ qua."""
    names = ("review_models", "review_vote", "review_sampler")
    if not any(name in text for name in names):
        return False
    tree = ast.dump(ast.parse(text))
    return any(name in tree for name in names)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("from app.risk.review_models import ReviewBatch", True),
        ("import app.risk.review_vote as rv", True),
        ("from app.risk import review_vote", True),
        ("from . import review_vote", True),
        ("def f():\n    from app.risk.review_vote import reduce_batch", True),
        ("import importlib\nimportlib.import_module('app.risk.review_vote')", True),
        ("import app.risk\nx = app.risk.review_vote", True),
        ("x = 1  # xem risk/review_models.py", False),
    ],
)
def test_guard_sees_every_real_use_but_not_comments(text: str, expected: bool) -> None:
    assert code_mentions_review_modules(text) is expected


def test_only_the_wiring_and_the_source_use_review_modules() -> None:
    """R4b (sửa có chủ ý): không node nào, kể cả B12 và B17, đọc thẳng phiếu hay gọi thẳng bộ 5 mẫu."""
    texts = {p.relative_to(APP).as_posix(): p.read_text(encoding="utf-8") for p in APP.rglob("*.py")}
    assert len(texts) > 100
    users = [name for name, text in texts.items() if code_mentions_review_modules(text)]
    assert sorted(users) == [
        "graph/fakes.py", "graph/review_source.py", "graph/wiring.py", "risk/review_sampler.py", "risk/review_vote.py",
    ]  # fmt: skip


def test_review_modules_import_nothing_that_can_call_a_model() -> None:
    allowed = {"json", "collections.abc", "typing", "pydantic", "app.risk.review_models"}
    for name in ("review_models", "review_vote"):
        text = (APP / "risk" / f"{name}.py").read_text(encoding="utf-8")
        found = set(re.findall(r"^ *(?:from|import) (\S+)", text, re.MULTILINE))
        assert found and found <= allowed
