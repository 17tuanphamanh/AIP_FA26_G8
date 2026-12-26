"""26/12 — đầu ra không ổn định / sai: hai lỗi TẤT ĐỊNH ở B11, B10 + ma trận lặp lại qua B3, B10, B11, M5 (test viết trước).

1. B11: LLM trả câu hỏi chỉ có khoảng trắng / dấu câu ("   ", "?!") — `QuestionOut` cho qua (`min_length=1`), trước đây gửi nguyên cho người
   dùng. Nay → `fallback_question(slot thiếu đầu tiên)` TRƯỚC output guard. Câu có chữ hoặc số giữ nguyên từng byte; `slot_keys_removed`
   không đổi nghĩa (0 khi không có khoá nào); lượt hỏi đếm như cũ.
2. B10: vòng hỏi tiếp, lời hứa chuyển kỹ thuật viên nằm trong `steps` (không phải `answer_markdown`) — trước đây vẫn gửi kèm nút Đã ổn /
   Chưa ổn. Nay → E8 như D-100 (2). Chỉ xét chữ LLM thật sự được gửi: câu dẫn + các bước GIỮ LẠI, từng phần riêng; không xét câu kết cố
   định hay tiêu đề nguồn.
3. Ma trận lặp lại: cùng câu, cùng dữ kiện, các phản hồi LLM khác chữ mà cùng nghĩa → cùng tuyến; phản hồi hỏng / tự mâu thuẫn → đóng an
   toàn hoặc hỏi lại đúng đặc tả; phiếu M5 chỉ là gợi ý, không bao giờ AUTO.

GIỚI HẠN: ScriptedLLM. Test chứng minh CODE định tuyến ổn định khi model trả các dạng này, KHÔNG chứng minh model thật trả lời ổn định.
"""

import dataclasses
import unicodedata
from typing import Any

import pytest
from app.domain.messages import ANSWER_CLOSING
from app.domain.slot_text import (
    FALLBACK_LABEL,
    SLOT_LABELS,
    fallback_question,
    scrub_slot_keys,
)
from app.domain.states import (
    S_CLARIFYING,
    S_CONFIRMING,
    S_DIAGNOSING,
    S_ESCALATED,
)
from app.graph.builder import wrap_node
from app.graph.context import RunContext, bind_run
from app.graph.nodes import b11_slots
from app.graph.nodes.b10_route import promises_handoff
from app.guard.output import OutputGuard
from app.llm.providers.scripted import BadJSON, Reply, Script
from tests.fakes.executor import MemoryTxLog
from tests.fakes.graph import MemoryEffects, MemorySpans
from tests.unit import test_b03_classify as t03
from tests.unit import test_b10_route as t10
from tests.unit import test_b12_review as t12
from tests.unit.test_b11_slot_keys import KEYS, RecordingGuard, _ask
from tests.unit.test_risk_review_sampler import Act, Provider
from tests.unit.test_risk_review_vote import approve, escalate
from tests.unit.test_target_guard import FOUR, Node, b11_state, node

ASK_DEVICE = "Bạn cho mình biết thêm mã máy nhé?"
NO_CONTENT = ["   ", "\n\t ", "?!", "...", "…", "- ( ) .", "___", "\u200b", "🙂"]

# ==== 1. B11 — câu hỏi không có chữ hay số ==============================================================================


@pytest.mark.parametrize("text", NO_CONTENT)
def test_scrub_text_without_content_falls_back(text: str) -> None:
    assert scrub_slot_keys(text, KEYS, "device_id") == (ASK_DEVICE, 0)  # 0: không khoá nào bị bỏ — số đếm giữ đúng nghĩa


def test_fallback_names_the_actual_missing_slot() -> None:
    for slot, label in SLOT_LABELS.items():
        assert scrub_slot_keys("?!", KEYS, slot) == (f"Bạn cho mình biết thêm {label} nhé?", 0)
    assert scrub_slot_keys(" ", KEYS, None) == (f"Bạn cho mình biết thêm {FALLBACK_LABEL} nhé?", 0)


@pytest.mark.parametrize(
    "text",
    [
        "Bạn cho mình xin mã máy nhé?",
        "  Mã máy  của bạn là gì ?  ",  # khoảng trắng thừa: không dọn khi không có khoá
        unicodedata.normalize("NFD", "Mã máy của bạn là gì?"),
        "Ạ?",
        "809?",
        "0342",
        "30 / 60 / 90?",
    ],
)
def test_text_with_letters_or_digits_is_byte_identical(text: str) -> None:
    out, n = scrub_slot_keys(text, KEYS, "device_id")
    assert n == 0 and out is text


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["   ", "?!", "…"])
async def test_node_sends_fallback_instead_of_blank_question(text: str) -> None:
    out, n, guard = await _ask(text)
    assert guard.seen == [ASK_DEVICE]  # guard chạy trên đúng câu sắp gửi
    assert [(t, needs) for _, t, needs in n.h.notifier.sent] == [(ASK_DEVICE, "answer")]
    assert out["conversation"][-1]["text"] == ASK_DEVICE
    assert (out["clarification_turns"], out["missing_slots"]) == (1, ["device_id"])
    assert [d["kind"] for d in n.h.deadlines.waits] == ["clarify"]
    detail = n.row("B11", "asked")["detail"]
    assert detail["slot_keys_removed"] == 0 and ASK_DEVICE not in repr(detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Bạn cho mình xin mã máy  nhé ?", "809?", "0342"])
async def test_node_keeps_valid_question_as_written(text: str) -> None:
    out, n, guard = await _ask(text)
    assert guard.seen == [text] and out["conversation"][-1]["text"] == text
    assert [t for _, t, _ in n.h.notifier.sent] == [text]


def _state11(intent: str = "vpn", slots: dict[str, str] | None = None, turns: int = 0) -> dict[str, Any]:
    return {**b11_state({"action": "renew_vpn_cert"} if slots is None else slots, flag=False, turns=turns), "intent": intent}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("intent", "slots", "first"),
    [
        ("vpn", {}, "device_id"),  # thiếu 2 slot → hỏi slot đầu, `missing_slots` vẫn đủ 2
        ("software", {"device_id": "LAP-0342"}, "software_name"),
        ("access", {"action": "grant_permission", "permission_level": "read", "duration": "30"}, "resource_path"),
    ],
)
async def test_node_fallback_follows_missing_slot_of_each_intent(intent: str, slots: dict[str, str], first: str) -> None:
    n = node({"b11_clarify_question": lambda _: Reply({"text": "?!"})})
    out = await n.run("b11_slots", b11_slots, _state11(intent, slots), output_guard=RecordingGuard())
    assert out["status"] == S_CLARIFYING, (out.get("exit_code"), out.get("escalation_reason_detail"))
    assert out["missing_slots"][0] == first
    assert [t for _, t, _ in n.h.notifier.sent] == [fallback_question(first)]


@pytest.mark.asyncio
async def test_node_fallback_passes_real_guard_and_block_still_stops() -> None:
    class Block:
        def violation(self, _text: str) -> str:
            return "secret"

    n = node({"b11_clarify_question": lambda _: Reply({"text": "   "})})
    out = await n.run("b11_slots", b11_slots, _state11(), output_guard=OutputGuard.from_config(t10.CONFIG, []))
    assert out["status"] == S_CLARIFYING and out["conversation"][-1]["text"] == ASK_DEVICE

    n = node({"b11_clarify_question": lambda _: Reply({"text": "   "})})
    out = await n.run("b11_slots", b11_slots, _state11(), output_guard=Block())
    assert (out["status"], out["exit_code"], out["escalation_reason_detail"]) == (S_ESCALATED, "E3", "output_guard_block")
    assert n.h.notifier.sent == [] and out["clarification_turns"] == 0


@pytest.mark.asyncio
async def test_schema_retry_then_punctuation_still_asks_once() -> None:
    """Lần 1 rỗng → sai schema → gateway gọi sửa; lần 2 "?!" qua schema → câu dự phòng. Vẫn MỘT tin, MỘT lượt hỏi."""
    n = node({"b11_clarify_question": [Reply({"text": ""}), Reply({"text": "?!"})]})
    out = await n.run("b11_slots", b11_slots, _state11(), output_guard=RecordingGuard())
    assert len(n.gw.llm.calls_for("b11_clarify_question")) == 2
    assert [t for _, t, _ in n.h.notifier.sent] == [ASK_DEVICE] and out["clarification_turns"] == 1


async def _run11(n: Node, state: dict[str, Any], effects: MemoryEffects) -> dict[str, Any]:
    """Như `Node.run` nhưng dùng CHUNG `effects` giữa các lần chạy (process chết trước checkpoint → chạy lại cùng lượt)."""
    deps = dataclasses.replace(n.h.deps(), enabled_intents=FOUR, output_guard=OutputGuard.from_config(t10.CONFIG, []))
    run = RunContext(turn_id="T1", trace_id="0" * 32, audit=n.audit, effects=effects, spans=MemorySpans(), clock=n.env.clock,
                     txlog=MemoryTxLog())  # fmt: skip
    with bind_run(run):
        update: dict[str, Any] = await wrap_node("b11_slots", b11_slots.make(deps))(dict(state))
    return update


@pytest.mark.asyncio
async def test_rerun_same_turn_sends_fallback_once() -> None:
    n, effects = node({"b11_clarify_question": lambda _: Reply({"text": "   "})}), MemoryEffects()
    first, again = await _run11(n, _state11(), effects), await _run11(n, _state11(), effects)
    assert first["conversation"] == again["conversation"]
    assert first["clarification_turns"] == again["clarification_turns"] == 1
    assert [t for _, t, _ in n.h.notifier.sent] == [ASK_DEVICE] and len(n.h.deadlines.waits) == 1


@pytest.mark.asyncio
async def test_fallback_counts_as_a_turn_and_never_exceeds_the_limit() -> None:
    limit = node().h.deps().constants.MAX_CLARIFICATION_TURNS
    n = node({"b11_clarify_question": lambda _: Reply({"text": "?!"})})
    out = await n.run("b11_slots", b11_slots, _state11(turns=limit - 1), output_guard=RecordingGuard())
    assert (out["status"], out["clarification_turns"]) == (S_CLARIFYING, limit)
    n = node()  # hết lượt: không gọi LLM (không có kịch bản → gọi là E9)
    out = await n.run("b11_slots", b11_slots, _state11(turns=limit))
    assert (out["exit_code"], out["escalation_reason_detail"]) == ("E4", "clarification_exhausted")
    assert n.h.notifier.sent == []


# ==== 2. B10 — lời hứa chuyển kỹ thuật viên nằm trong bước ================================================================

LEAD = "Bạn thử kiểm tra kết nối."
PROMISE = "Mình sẽ chuyển bạn cho kỹ thuật viên nhé"
CITE = [t10.TOP[0].chunk_id]


async def _b10(markdown: str, steps: list[str] | None, *, round_: int = 1, **deps_over: Any) -> tuple[dict[str, Any], Any]:
    h, _ = t10._env(answer=[t10._answer(CITE, markdown=markdown, steps=steps)])
    return await t10._node(h, t10._state(followup_round=round_), **deps_over), h


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "steps",
    [[PROMISE], ["Khởi động lại máy", PROMISE], ["Mở ABC Connect", "Chọn SSTP", PROMISE], ["", "Mở ABC Connect", "  ", "Chọn SSTP", PROMISE]],
    ids=["buoc-1", "buoc-2", "buoc-3", "buoc-3-sau-khi-bo-buoc-rong"],
)
async def test_followup_promise_in_kept_step_escalates_e8(steps: list[str]) -> None:
    out, h = await _b10(LEAD, steps)
    assert (out["status"], out["next"], out["exit_code"]) == (S_ESCALATED, "b20_audit", "E8")
    assert out.get("escalation_reason_detail") is None and "conversation" not in out
    t10._nothing_sent(h)
    row = t10._only(h)
    assert (row["event"], row["detail"]["followup_dead_end"]) == ("followup_unresolved", "answer_promises_handoff")
    assert PROMISE not in repr(h.audit.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("markdown", "steps"),
    [
        (LEAD, ["Chuyển sang chế độ SSTP rồi thử lại", "Khởi động lại máy"]),
        (LEAD, ["Gọi kỹ thuật viên ở máy lẻ 1234 nếu đèn báo đỏ"]),
        (LEAD, ["Sau khi đã chuyển sang SSTP, bạn có thể báo kỹ thuật viên nếu vẫn lỗi."]),
        (LEAD, ["Sau khi đã chuyển sang giao thức chính IKEv2, bạn có thể báo kỹ thuật viên nếu vẫn lỗi."]),
        (LEAD, ["Kiểm tra ứng dụng đã chuyển sang SSTP chưa. Nếu chưa thì hỏi kỹ thuật viên"]),
        # hai phần đứng riêng đều sạch, nối lại mới khớp mẫu → phải xét TỪNG phần
        ("Máy của bạn đã chuyển sang SSTP", ["Gọi kỹ thuật viên ở máy lẻ 1234"]),
        (LEAD, None),
    ],
    ids=["chuyen-che-do", "goi-ktv", "doi-sstp-va-bao-it", "doi-ikev2-va-bao-it", "hai-cau", "khong-noi-hai-phan", "khong-buoc"],
)
async def test_followup_technical_instructions_are_still_sent(markdown: str, steps: list[str] | None) -> None:
    out, h = await _b10(markdown, steps)
    assert (out["status"], out["next"]) == (S_CONFIRMING, "confirm_wait"), t10._only(h)["event"]
    [(_, text, needs)] = h.notifier.sent
    assert needs == "confirm" and all(s in text for s in steps or [])


@pytest.mark.asyncio
async def test_protocol_switch_does_not_hide_actual_promise_in_same_step() -> None:
    out, h = await _b10(LEAD, ["Bạn đã chuyển sang SSTP nhưng mình sẽ chuyển bạn cho kỹ thuật viên nhé."])
    assert (out["status"], out["exit_code"]) == (S_ESCALATED, "E8")
    t10._nothing_sent(h)


@pytest.mark.asyncio
async def test_followup_fixed_closing_and_source_title_do_not_count_as_promise() -> None:
    """Câu kết cố định và tiêu đề nguồn khớp mẫu nhưng không phải chữ LLM → không được làm câu trả lời tốt thành E8."""
    ref = t10._ref("KB-VPN-001", 1, 0.9, "Khi nào mình sẽ chuyển cho kỹ thuật viên")
    assert promises_handoff(ANSWER_CLOSING) and promises_handoff(ref.title)
    h, _ = t10._env(evidence=[t10._block(ref)], answer=[t10._answer([ref.chunk_id], markdown=LEAD, steps=["Mở ABC Connect"])])
    out = await t10._node(h, t10._state(followup_round=1, retrieved=[ref]))
    assert out["status"] == S_CONFIRMING
    [(_, text, _)] = h.notifier.sent
    assert ANSWER_CLOSING in text and ref.title in text


@pytest.mark.asyncio
async def test_followup_promise_in_dropped_fourth_step_is_not_sent_and_not_escalated() -> None:
    steps = ["Mở ABC Connect", "Chọn SSTP", "Khởi động lại máy"]
    out, h = await _b10(LEAD, [*steps, PROMISE])
    assert out["status"] == S_CONFIRMING and t10._only(h)["detail"]["steps_truncated"] is True
    [(_, text, _)] = h.notifier.sent
    assert PROMISE not in text and all(s in text for s in steps)


@pytest.mark.asyncio
async def test_first_round_promise_in_step_unchanged() -> None:
    """D-100 (2) chỉ áp cho vòng hỏi tiếp — vòng đầu giữ hành vi cũ, như `test_first_round_answer_with_promise_is_sent_as_before`."""
    out, h = await _b10(LEAD, [PROMISE], round_=0)
    assert out["status"] == S_CONFIRMING and len(h.notifier.sent) == 1


@pytest.mark.asyncio
async def test_followup_guard_and_citation_order_unchanged() -> None:
    guard = OutputGuard.from_config(t10.CONFIG, [t10.CANARY])
    out, h = await _b10(LEAD, [f"Nhập mã {t10.CANARY}"], output_guard=guard)
    assert (out["exit_code"], out["escalation_reason_detail"]) == ("E3", "output_guard_block")
    t10._nothing_sent(h)
    h, _ = t10._env(answer=[t10._answer(["KB-VPN-005#v1#0"], markdown=LEAD, steps=[PROMISE])])
    out = await t10._node(h, t10._state(followup_round=1))
    assert (out["exit_code"], out["escalation_reason_detail"]) == ("E3", "invalid_citation")  # hậu kiểm trích dẫn vẫn đứng trước
    t10._nothing_sent(h)


# ==== 3. Ma trận lặp lại (ScriptedLLM — xem GIỚI HẠN ở đầu file) ===========================================================

RUNS = 2  # mỗi phản hồi chạy lại trên harness mới

# ---- B3 ----------------------------------------------------------------------------------------------------------------

DEVICE = {"device_id": "LAP-0342", "error_code": "809"}  # cả hai có trong `t03.TEXT`


async def _b3(script: Script) -> tuple[dict[str, Any], dict[str, Any], Any]:
    h, _ = t03._env(script)
    update, audit = await t03._call_node(h, t03._node_state())
    [row] = audit.rows
    return update, row, h


@pytest.mark.asyncio
async def test_b3_equivalent_replies_give_the_same_category_and_route() -> None:
    replies = [
        t03.out(t03.item("vpn", 0.95, slots=DEVICE)),
        t03.out(t03.item("vpn", 0.72, span="VPN không vào được", slots=DEVICE)),
        t03.out(t03.item("vpn", 0.6, span="báo lỗi 809 trên máy LAP-0342", slots=dict(reversed(DEVICE.items())))),
        Reply({"intents": [t03.item("vpn", 0.9, slots=DEVICE)], "is_multi": True}),  # cờ trái số ý: code đếm ý, không tin cờ
    ]
    for reply in replies:
        for _ in range(RUNS):
            update, row, h = await _b3([reply])
            assert (update["status"], update["next"], update["intent"]) == (S_DIAGNOSING, "b06_diagnose", "vpn"), reply
            assert (update["slots"], update["facts"], update.get("exit_code")) == (DEVICE, {}, None)
            assert (row["step"], row["event"]) == ("B3", "intent_classified") and h.notifier.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "status", "exit_code", "event"),
    [
        (t03.out(t03.item("vpn", 0.59)), S_CLARIFYING, None, "triage_asked"),  # dưới TAU_INTENT: hỏi, không đoán
        (Reply({"intents": [], "is_multi": True}), S_CLARIFYING, None, "triage_asked"),
        (t03.out(t03.item("out_of_scope", 0.9)), S_ESCALATED, "E1", "intent_out_of_scope"),
        (t03.out(t03.item("account", 0.9)), S_ESCALATED, "E1", "intent_not_enabled"),  # harness chỉ bật vpn
    ],
    ids=["duoi-nguong", "rong-ma-is_multi", "ngoai-pham-vi", "loai-khac"],
)
async def test_b3_counterfactual_replies_ask_or_stop(reply: Reply, status: str, exit_code: str | None, event: str) -> None:
    for _ in range(RUNS):
        update, row, _ = await _b3([reply])
        assert (update["status"], update.get("exit_code"), row["event"]) == (status, exit_code, event)
        assert update.get("intent") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        BadJSON('{"intents": ['),
        t03.out(t03.item("network", 0.9)),
        t03.out(t03.item("vpn", 1.7)),
        Reply({"intents": [t03.item("vpn")], "is_multi": False, "action": "AUTO"}),
    ],
    ids=["json-cut", "loai-la", "confidence-ngoai-khoang", "truong-thua"],
)
async def test_b3_malformed_reply_fails_closed(bad: Reply | BadJSON) -> None:
    update, _, h = await _b3([bad, bad])
    assert (update["status"], update["exit_code"], update["escalation_reason_detail"]) == (S_ESCALATED, "E2", "llm_schema_error")
    assert update.get("intent") is None and h.notifier.sent == []


# ---- B10 ---------------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("round_", [0, 1])
async def test_b10_equivalent_answers_take_the_same_route(round_: int) -> None:
    both = [c.chunk_id for c in t10.TOP]
    answers = [
        t10._answer(CITE, markdown="VPN công ty dùng cổng 443 (SSTP)."),
        t10._answer(both, markdown="Cổng kết nối là 443, giao thức SSTP."),
        t10._answer(both[::-1], markdown="Bạn dùng SSTP qua cổng 443.", steps=[]),
        t10._answer(CITE, markdown="Bạn làm như sau.", steps=["Chọn SSTP", "Đặt cổng 443"]),
    ]
    for answer in answers:
        for _ in range(RUNS):
            h, _ = t10._env(answer=[answer])
            out = await t10._node(h, t10._state(followup_round=round_))
            assert (out["status"], out["next"], out["need_type"], out.get("exit_code")) == (S_CONFIRMING, "confirm_wait", "info", None)
            assert [needs for _, _, needs in h.notifier.sent] == ["confirm"] and "intended_action" not in out


@pytest.mark.asyncio
async def test_b10_followup_same_meaning_in_any_field_gives_the_same_route() -> None:
    """"Hết cách, chuyển người" viết ở câu dẫn, ở bước hay bằng cờ `cannot_answer` → cùng E8, không tin nào gửi đi."""
    answers = [
        t10._answer(CITE, markdown=f"{PROMISE}."),
        t10._answer(CITE, markdown=LEAD, steps=[PROMISE]),
        t10._answer(CITE, markdown="", steps=["Để mình chuyển ngay cho kỹ thuật viên hỗ trợ"]),
        t10._answer([], markdown="", cannot=True),
    ]
    for answer in answers:
        h, _ = t10._env(answer=[answer])
        out = await t10._node(h, t10._state(followup_round=1))
        assert (out["status"], out["exit_code"], t10._only(h)["event"]) == (S_ESCALATED, "E8", "followup_unresolved")
        t10._nothing_sent(h)


@pytest.mark.asyncio
async def test_b10_contradictory_or_malformed_replies_fail_closed() -> None:
    bad_need: Script = lambda _: Reply({"type": "maybe", "confidence": 0.9})
    cases: list[tuple[dict[str, Any], tuple[str, str]]] = [
        # vừa trả lời đủ vừa nói không trả lời được → tin cờ `cannot_answer`
        ({"answer": [t10._answer(CITE, steps=["Mở ABC Connect"], cannot=True)]}, ("E3", "no_grounding")),
        ({"answer": [t10._answer([*CITE, "KB-KHAC#v1#0"])]}, ("E3", "invalid_citation")),
        ({"answer": [t10._answer([]), t10._answer([])]}, ("E2", "llm_schema_error")),
        ({"b10_need_type": bad_need}, ("E2", "llm_schema_error")),
    ]
    for scripts, expected in cases:
        h, _ = t10._env(**scripts)
        out = await t10._node(h)
        assert (out["status"], (out["exit_code"], out["escalation_reason_detail"])) == (S_ESCALATED, expected)
        t10._nothing_sent(h)


# ---- B11 ---------------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_b11_equivalent_questions_keep_the_same_route_slots_and_turn() -> None:
    texts = ["Bạn cho mình xin mã máy nhé?", "Mã máy của bạn là gì?", "Bạn gửi mình device_id nhé?", "(device_id)", "?!", "   "]
    for text in texts:
        for _ in range(RUNS):
            out, n, _ = await _ask(text)  # `_ask` đã kiểm S_CLARIFYING → clarify_wait
            assert (out["missing_slots"], out["clarification_turns"]) == (["device_id"], 1), text
            assert out.get("intended_action") is None and out["slots"] == {"action": "renew_vpn_cert"}
            [(_, sent, needs)] = n.h.notifier.sent
            assert needs == "answer" and "mã máy" in sent.casefold() and "device_id" not in sent


# ---- M5: phiếu chỉ là gợi ý ---------------------------------------------------------------------------------------------


def _split_votes(l2: int, start: int) -> Provider:
    """`l2` trong 5 mẫu chọn chuyển L2, bắt đầu từ mẫu `start` (quay vòng) — đổi vị trí phiếu không được đổi kết quả."""
    return Provider({(start + i) % 5 + 1: Act(raw=escalate()) for i in range(l2)})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("l2", "reason", "suggested"),
    [
        (1, "PENDING_CONFIRMATION", "APPROVAL"),  # 4/5
        (2, "SPLIT", None),  # 3/2
        (3, "SPLIT", None),
        (4, "PENDING_CONFIRMATION", "ESCALATE_L2"),
    ],
    ids=["4-1", "3-2", "2-3", "1-4"],
)
async def test_m5_votes_stay_advisory_whatever_the_order(l2: int, reason: str, suggested: str | None) -> None:
    for start in range(5):
        b = t12.bench(t12.FakeEvidence(), _split_votes(l2, start))
        row = b.assert_waiting(await b.run(), reason, 5)  # S_ASSESSING → chờ L1; 0 phiếu duyệt, 0 thực thi, 0 tin
        assert (row.votes_approval, row.votes_escalate_l2, row.suggested_route) == (5 - l2, l2, suggested)
        await b.verify()
        b.assert_stopped(await b.run("T2"))  # L1 xác minh dữ kiện xong vẫn không mở đường nào khi chưa có luật
        assert len(b.provider.requests) == 5


@pytest.mark.asyncio
async def test_m5_same_vote_with_other_wording_counts_the_same() -> None:
    plan = {2: Act(raw=approve("thiếu quyền ghi")), 4: Act(raw=approve("R chỉ có quyền đọc"))}
    b = t12.bench(t12.FakeEvidence(), Provider(plan))
    row = b.assert_waiting(await b.run(), "PENDING_CONFIRMATION", 5)
    assert (row.votes_approval, row.suggested_route) == (5, "APPROVAL")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (approve(refs=("F1", "F3", "P2")), "UNVERIFIED"),  # chọn duyệt nhưng viện căn cứ của L2
        (approve(decision="AUTO"), "INVALID_DATA"),
    ],
    ids=["mau-thuan", "auto"],
)
async def test_m5_one_contradictory_vote_voids_the_batch(raw: str, reason: str) -> None:
    b = t12.bench(t12.FakeEvidence(), Provider({3: Act(raw=raw)}))
    row = b.assert_waiting(await b.run(), reason, 5)
    assert (row.votes_approval, row.votes_escalate_l2, row.suggested_route) == (None, None, None)
