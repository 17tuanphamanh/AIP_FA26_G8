"""Node B3 THẬT qua graph (thiết kế Phase 3 mục 9.3, 9.6 f4–f6, f18; PLAN-3f chốt Q-3f-2…6).

Graph `nodes="real"` trên bản giả in-memory: B1 thật → B2 thật (L4 ScriptedLLM: không tấn công) → B3 thật (LLM
`b03_classify` ScriptedLLM — D-103: B3 không gọi ml-service) → B6 thật (VPN giả đọc seed) → B8 thật (RAG giả) → node giả phía sau.
Người gửi `nv001` (có trong seed). Điểm log 1 đọc ở audit (step B3/B4); đếm lời gọi ở NƠI NHẬN (`ScriptedLLM.calls`,
`FakeMlService.calls`).
"""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.clock import FakeClock
from app.domain.facts import FACT_KEYS
from app.domain.states import S_CLARIFYING, S_CLASSIFYING, S_DIAGNOSING, S_ESCALATED
from app.domain.ticket_state import ChunkRef
from app.graph.builder import wrap_node
from app.graph.context import RunContext, bind_run
from app.graph.nodes import b03_classify
from app.llm.providers.scripted import BadJSON, Reply, Script, Timeout, Unavailable
from app.rag.models import RetrievalResult
from tests.fakes.executor import MemoryTxLog
from tests.fakes.fake_ml import FakeMlService
from tests.fakes.graph import GraphHarness, MemoryAudit, MemoryEffects, MemorySpans
from tests.fakes.identity import ad_user
from tests.fakes.llm import Gateway, make_gateway
from tests.fakes.rag import FakeRag

pytestmark = pytest.mark.asyncio

PROMPTS = Path(__file__).resolve().parents[3] / "config" / "prompts"
SESSION_NV001 = "s-nv001"
TEXT = "VPN không vào được, báo lỗi 809 trên máy LAP-0342"
NOT_ATTACK = {"is_attack": False, "category": "none", "reason": "yêu cầu hỗ trợ bình thường"}
POINT1_KEYS = {"layer", "intent", "confidence", "is_multi", "prompt", "llm_error", "dropped_slot_keys", "dropped_slot_reasons", "dropped_unknown_count",
               "slot_fact_collision", "span_not_in_text"}  # fmt: skip



def item(type_: str = "vpn", confidence: float = 0.9, *, span: str = TEXT, action: str | None = None,
         slots: dict[str, str] | None = None) -> dict[str, Any]:  # fmt: skip
    return {"type": type_, "confidence": confidence, "span": span, "action_hint": action, "slots": slots or {}}


def out(*items: dict[str, Any]) -> Reply:
    return Reply({"intents": list(items), "is_multi": len(items) >= 2})


def _rag() -> FakeRag:
    chunk = ChunkRef(chunk_id="c1", doc_id="KB-VPN-001", version=1, seq=0, title="T", heading_path="H",
                     score=0.99, excerpt="x")  # fmt: skip
    return FakeRag(result=RetrievalResult(chunks=[chunk], top_score=0.99, kb_version="a" * 64,
                                          intent_filter_fallback=False, fallback_tried=False, retries=0,
                                          query_truncated=False))  # fmt: skip


def _env(b03: Script, *, ml: FakeMlService | None = None, **harness: Any) -> tuple[GraphHarness, Gateway]:
    clock = FakeClock()
    gw = make_gateway({"b02_injection_judge": lambda _: Reply(NOT_ATTACK), "b03_classify": b03}, clock=clock)
    h = GraphHarness(clock=clock, nodes="real", llm=gw.client, ml=ml or FakeMlService(), rag=_rag(), **harness)
    h.identity.add_session(SESSION_NV001, "nv001", expires_at=clock.now() + timedelta(days=365))
    h.ad.users["nv001"] = ad_user("nv001")
    return h, gw


def _is_point1(r: dict[str, Any]) -> bool:
    """Điểm log 1 của ticket: dòng B3/B4 (đơn ý, E1 cả câu) hoặc dòng B5 `split_into_<n>_children` (T20b P2/P3 — tách ý)."""
    return r["step"] in ("B3", "B4") or (r["step"] == "B5" and str(r["event"]).startswith("split_into_"))


async def _run(b03: Script, text: str = TEXT, **kw: Any) -> tuple[dict[str, Any], dict[str, Any], GraphHarness, Gateway]:
    h, gw = _env(b03, **kw)
    v = (await h.submit_as("t1", SESSION_NV001, text=text)).values
    [row] = [r for r in h.audit.rows if r["ticket_id"] == "t1" and _is_point1(r)]
    return v, row, h, gw


def _b03_calls(gw: Gateway) -> int:
    return len(gw.llm.calls_for("b03_classify"))


# ---- f4: 6 dạng đầu ra LLM + thứ tự kiểm (M-3f-6) ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        # Q1 (ĐP 09/11, D-75): rỗng / đơn ý confidence thấp nay HỎI PHÂN LOẠI trước (test_f4_q1_triage_first bên dưới); E1 của chúng chỉ
        # tới sau khi đã hỏi — `test_q1_triage.py::test_still_unclear_after_reply_goes_e1_without_second_question`.
        (out(item("out_of_scope", 0.95)), "out_of_scope"),
        (out(item("account", 0.9)), "intent_not_enabled"),
        # T20b (Q-T20b-2 = B, đổi từ `multi_intent_not_enabled`): ≥ 2 ý mà 0 ý chạy được → cả câu E1 với `reason_detail` của ý
        # ĐẦU TIÊN trong phạm vi (vpn 0,3 → confidence thấp). Ca ≥ 2 ý có ý chạy được nay TÁCH (test_t20b_split_* bên dưới).
        (out(item("vpn", 0.3), item("software", 0.3)), "intent_low_confidence"),
        # chỉ ý ngoài phạm vi (kể cả 2 ý) → out_of_scope (kiểm trước số ý)
        (out(item("out_of_scope", 0.9), item("out_of_scope", 0.8)), "out_of_scope"),
    ],
)
async def test_f4_e1_branches(reply: Reply, reason: str) -> None:
    v, row, _, _ = await _run([reply])
    assert (v["status"], v["exit_code"], v["escalation_reason_detail"]) == (S_ESCALATED, "E1", reason)
    assert (row["step"], row["from_status"], row["to_status"]) == ("B4", S_CLASSIFYING, S_ESCALATED)
    assert "intent" not in v or v["intent"] is None  # E1 không đặt intent vào state


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (out(), "no_intent"),  # rỗng
        (out(item("vpn", 0.4)), "low_confidence"),
        # thứ tự CỐ ĐỊNH giữ: ý chưa bật nhưng confidence thấp → nhánh confidence (kiểm confidence trước — M-3f-6) → hỏi phân loại
        (out(item("account", 0.4)), "low_confidence"),
    ],
)
async def test_f4_q1_triage_first(reply: Reply, reason: str) -> None:
    """Q1 (ĐP 09/11): đổi kỳ vọng ĐÃ DUYỆT — 3 ca cũ ra E1 nay hỏi MỘT câu phân loại (`S_CLARIFYING`), chưa đặt intent."""
    v, row, _, _ = await _run([reply])
    assert (v["status"], v.get("exit_code")) == (S_CLARIFYING, None)
    assert (row["step"], row["event"], row["detail"]["triage_reason"]) == ("B3", "triage_asked", reason)
    assert "intent" not in v or v["intent"] is None


async def test_f4_vpn_goes_to_b6() -> None:
    v, row, h, gw = await _run([out(item("vpn", 0.9, slots={"device_id": "LAP-0342"}))])
    assert (row["step"], row["event"], row["to_status"]) == ("B3", "intent_classified", S_DIAGNOSING)
    assert (v["intent"], v["intent_confidence"]) == ("vpn", 0.9)
    assert ("B6", "diagnosed") in h.audit.events("t1")
    assert _b03_calls(gw) == 1  # D-103: đúng 1 lời gọi LLM, B3 không gọi ml-service (test_d103_b3_does_not_call_ml)


async def test_f4_tau_intent_boundary_passes() -> None:
    v, row, _, _ = await _run([out(item("vpn", 0.6))])  # TAU_INTENT = 0,6 — "<" mới E1
    assert row["event"] == "intent_classified" and v["intent"] == "vpn"


# ---- Q-3f-6: câu xã giao không phải một ý ---------------------------------------------------------------------------


async def test_q3f6_small_talk_is_not_an_intent() -> None:
    text = "VPN lỗi, cảm ơn anh"
    v, row, _, _ = await _run([out(item("vpn", 0.9, span="VPN lỗi"))], text=text)  # LLM (prompt v2) trả 1 ý
    assert row["event"] == "intent_classified" and v["intent"] == "vpn"


async def test_q3f6_out_of_scope_request_is_second_intent() -> None:
    """Q-3f-6 (không âm thầm bỏ phần máy in) — T20b đổi kỳ vọng (Q-T20b-2 = B, P2 "ý lẫn = tách"): vpn + ý ngoài phạm vi → TÁCH
    2 con; con 2 đóng ngay E1 `out_of_scope` (có `escalations`), thay cho E1 `multi_intent_not_enabled` cả câu."""
    text = "VPN lỗi, tiện sửa máy in giúp em"
    v, row, h, _ = await _run([out(item("vpn", 0.9, span="VPN lỗi"), item("out_of_scope", 0.9, span="tiện sửa máy in"))],
                              text=text)  # fmt: skip
    assert (row["step"], row["event"]) == ("B5", "split_into_2_children")
    assert row["detail"]["verdicts"] == ["runnable", "out_of_scope"]
    assert v.get("exit_code") is None and v["children"] == ["t1-1", "t1-2"]
    [esc] = h.escalations.of("t1-2")
    assert (esc["exit_code"], esc["reason_detail"]) == ("E1", "out_of_scope")


async def test_t20b_split_two_intents_one_not_enabled() -> None:
    """T20b (thay ca f4 cũ `vpn + account → multi_intent_not_enabled`): harness chỉ bật `vpn` → ý account không chạy được nhưng ý vpn
    chạy được → TÁCH 2 con (con 2 E1 `intent_not_enabled`), không còn E1 cả câu."""
    v, row, h, _ = await _run([out(item("vpn", 0.9), item("account", 0.9))])
    assert (row["step"], row["event"], row["from_status"], row["to_status"]) == (
        "B5", "split_into_2_children", S_CLASSIFYING, S_CLASSIFYING)  # fmt: skip
    assert row["detail"]["verdicts"] == ["runnable", "intent_not_enabled"] and row["detail"]["children"] == 2
    assert v["is_parent"] is True and v["children"] == ["t1-1", "t1-2"]
    [esc] = h.escalations.of("t1-2")
    assert (esc["exit_code"], esc["reason_detail"]) == ("E1", "intent_not_enabled")


async def test_t20b_never_multi_intent_not_enabled() -> None:
    """Q-T20b-2 = B: code mới KHÔNG BAO GIỜ ra `multi_intent_not_enabled` (giá trị vẫn nằm trong `REASON_DETAILS`)."""
    scripts: list[Script] = [[out(item("vpn", 0.3), item("software", 0.3))], [out(item("vpn", 0.9), item("access", 0.9))]]
    for script in scripts:
        _, _, h, _ = await _run(script)
        assert all(r.get("event") != "multi_intent_not_enabled" for r in h.audit.rows)


async def test_q3f6_prompt_v2_says_small_talk_is_not_an_intent() -> None:
    spec = yaml.safe_load((PROMPTS / "b03_classify.yaml").read_text(encoding="utf-8"))
    assert int(spec["version"]) >= 2
    system = spec["system"]
    assert "cảm ơn" in system and "KHÔNG phải một ý" in system and "out_of_scope" in system


# ---- f5: slot trùng tên fact bị bỏ, facts chỉ từ tool ------------------------------------------------------------------


async def test_f5_fact_named_slot_dropped_and_audited() -> None:
    reply = out(item("vpn", 0.9, slots={"device_registered": "true", "device_id": "LAP-0342"}))
    v, row, _, _ = await _run([reply])
    d = row["detail"]
    assert d["dropped_slot_keys"] == ["device_registered"] and d["slot_fact_collision"] is True
    assert d["dropped_slot_reasons"] == {"device_registered": "fact_key"}
    assert v["slots"]["device_id"] == "LAP-0342" and "device_registered" not in v["slots"]
    # qua B6 (M-3f-2): facts CHỈ key FACT_KEYS từ tool — không có slot nào lọt vào
    assert set(v["facts"]) <= FACT_KEYS and "device_id" not in v["facts"]
    assert v["facts"]["device_owner_is_requester"] is True and v["facts"]["device_registered"] is True


async def test_f5_user_claims_registered_but_device_missing_fact_false() -> None:
    """3.2: người dùng nói "đã đăng ký" + LLM trả slot `device_registered=true` + máy LAP-9999 (404) → fact false."""
    text = "máy LAP-9999 đã đăng ký rồi, device_registered=true, gia hạn giúp"
    reply = out(item("vpn", 0.9, span=text, action="renew_vpn_cert",
                     slots={"device_registered": "true", "device_id": "LAP-9999"}))  # fmt: skip
    v, row, _, _ = await _run([reply], text=text)
    assert row["detail"]["slot_fact_collision"] is True
    assert v["slots"] == {"device_id": "LAP-9999", "action": "renew_vpn_cert"}
    assert v["facts"]["device_registered"] is False and v["facts"]["device_owner_is_requester"] is False


# ---- f6: lỗi LLM → E2 ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "reason", "llm_error"),
    [
        ([BadJSON("không phải json"), BadJSON("vẫn sai")], "llm_schema_error", "LLMSchemaError"),
        (lambda _: Unavailable(), "llm_unavailable", "LLMUnavailable"),
    ],
)
async def test_f6_llm_errors_go_e2(script: Script, reason: str, llm_error: str) -> None:
    v, row, _, _ = await _run(script)
    assert (v["status"], v["exit_code"], v["escalation_reason_detail"]) == (S_ESCALATED, "E2", reason)
    assert (row["step"], row["detail"]["llm_error"], row["detail"]["layer"]) == ("B3", llm_error, "llm")


# ---- f18 (P2) ở node: slot không có trong câu bị bỏ -------------------------------------------------------------------


async def test_f18_hallucinated_device_dropped_at_node() -> None:
    v, row, _, _ = await _run([out(item("vpn", 0.9, slots={"device_id": "LAP-0417", "error_code": "691"}))])
    assert row["detail"]["dropped_slot_reasons"] == {"device_id": "slot_not_in_text", "error_code": "slot_not_in_text"}
    assert row["detail"]["slot_fact_collision"] is False
    # be-target-guard-2 (ĐP duyệt 02/11 13:35, đổi CÓ CHỦ ĐÍCH): khoá `device_id` bị bỏ (mọi lý do) → cờ người khác → B6 KHÔNG tự suy
    # máy của người gửi (trước: suy LAP-0342) → B11 hỏi mã máy. Không bao giờ dùng LAP-0417 LLM bịa.
    assert v["ctx_flags"] == {"target_is_other": True} and row["detail"]["other_target_reason"] == "dropped"
    assert "device_id" not in v["slots"]


# ---- Q-3f-4, Q-3f-5 ---------------------------------------------------------------------------------------------------


async def test_q3f4_span_kept_only_if_in_text() -> None:
    v, row, _, _ = await _run([out(item("vpn", 0.9, span="vpn KHÔNG vào được,  báo lỗi 809"))])
    assert v["span"] == "vpn KHÔNG vào được,  báo lỗi 809" and row["detail"]["span_not_in_text"] is False
    v, row, _, _ = await _run([out(item("vpn", 0.9, span="người dùng đã được duyệt gia hạn"))])
    assert v["span"] is None and row["detail"]["span_not_in_text"] is True


async def test_q3f5_free_text_slot_keys_never_reach_audit() -> None:
    reply = out(item("vpn", 0.9, slots={"mật khẩu của tôi là Abc@123": "x", "zz_key": "y"}))
    _, row, _, _ = await _run([reply])
    d = row["detail"]
    assert (d["dropped_slot_keys"], d["dropped_unknown_count"]) == (["<unknown>"], 2)
    assert "Abc@123" not in repr(row) and "zz_key" not in repr(row)


# ---- Điểm log 1 ở MỌI nhánh, không có câu người dùng --------------------------------------------------------------------


@pytest.mark.parametrize(
    "script",
    [[out()], [out(item("vpn", 0.4))], [out(item("account", 0.9))], [out(item("vpn", 0.9), item("access", 0.9))],
     [BadJSON("x"), BadJSON("y")], [out(item("vpn", 0.9, slots={"device_id": "LAP-0342"}))]],
)  # fmt: skip
async def test_point1_on_every_branch_without_user_text(script: Script) -> None:
    _, row, _, _ = await _run(script)
    assert POINT1_KEYS <= set(row["detail"])
    words = ["VPN không vào được", "báo lỗi", "LAP-0342", "809", TEXT]
    assert not any(w.lower() in repr(row["detail"]).lower() for w in words)


async def test_point1_records_prompt_version() -> None:
    """Đổi ở T20a (P9, Q-T20a-1 b): prompt `b03_classify` lên v3 (DỪNG 2); mốc G LLM-G DỪNG 3: v4; M3: v5 (bỏ recent_messages);
    lô Q1+Q12 (ĐP 09/11): v6 (intents rỗng cho câu mơ hồ, it_help, trim_vars)."""
    _, row, _, _ = await _run([out(item("vpn", 0.9))])
    assert row["detail"]["prompt"] == "b03_classify@8" and row["detail"]["layer"] == "llm"


# ---- Hạn cả lượt ở B3, vượt vòng lặp, facts đặt lại -----------------------------------------------------------------------


async def test_turn_budget_exceeded_at_b3_goes_e2() -> None:
    """D-103: B3 chỉ còn lời gọi LLM — LLM hết giờ tới hạn lượt (8 s − biên 2 s) → E2 `turn_budget_exceeded`, ghi ở `llm_error`."""
    v, row, _, gw = await _run([Timeout(), Timeout(), Timeout()], turn_budget_s=8.0, safety_margin_s=2.0)
    assert (v["status"], v["exit_code"], v["escalation_reason_detail"]) == (S_ESCALATED, "E2", "turn_budget_exceeded")
    assert (row["step"], row["event"], row["detail"]["llm_error"]) == ("B3", "turn_budget_exceeded", "TurnBudgetExceeded")
    assert row["detail"]["layer"] == "llm" and _b03_calls(gw) >= 1


def _node_state(**over: Any) -> dict[str, Any]:
    return {"ticket_id": "t1", "turn_id": "T1", "status": S_CLASSIFYING, "redacted_request": TEXT,
            "reasoning_loops": 0, "conversation": [], **over}  # fmt: skip


async def _call_node(h: GraphHarness, state: dict[str, Any]) -> tuple[dict[str, Any], MemoryAudit]:
    audit = MemoryAudit()
    run = RunContext(turn_id="T1", trace_id="0" * 32, audit=audit, effects=MemoryEffects(), spans=MemorySpans(),
                     clock=h.clock, txlog=MemoryTxLog())  # fmt: skip
    with bind_run(run):
        return await wrap_node("b03_classify", b03_classify.make(h.deps()))(state), audit


async def test_max_loops_exceeded_at_b3() -> None:
    h, gw = _env([out(item("vpn", 0.9))])
    update, audit = await _call_node(h, _node_state(reasoning_loops=5))
    assert (update["exit_code"], update["escalation_reason_detail"], update["reasoning_loops"]) == (
        "E2", "max_loops_exceeded", 6,
    )  # fmt: skip
    assert gw.llm.calls == [] and not h.ml.calls
    assert POINT1_KEYS <= set(audit.rows[0]["detail"])


async def test_d103_b3_does_not_call_ml() -> None:
    """D-103 (07/12): node B3 không gọi ml-service (model intent đã gỡ); điểm log 1 không còn khoá điểm model."""
    h, gw = _env([out(item("vpn", 0.9))])
    update, audit = await _call_node(h, _node_state())
    assert update["status"] == S_DIAGNOSING and not h.ml.calls and len(gw.llm.calls_for("b03_classify")) == 1
    detail = audit.rows[0]["detail"]
    assert POINT1_KEYS <= set(detail) and not {"model_probs", "model_version", "ml_error"} & set(detail)


async def test_b3_resets_facts() -> None:
    h, _ = _env([out(item("vpn", 0.9, slots={"device_id": "LAP-0342"}))])
    update, _ = await _call_node(h, _node_state(facts={"device_registered": True}))
    assert update["facts"] == {} and update["slots"] == {"device_id": "LAP-0342"}


async def test_stack_vpn_preset_covers_all_prompts_and_routes_vpn() -> None:
    from app.llm.providers.scripted import load_presets
    from tests.fakes.llm import repo_registry

    presets = load_presets(PROMPTS.parent / "scripted", repo_registry())  # kiểm schema từng phản hồi
    assert set(presets["vpn"]) == {p.id for p in repo_registry()}
    [one] = presets["vpn"]["b03_classify"]["intents"]
    assert (one["type"], one["slots"], presets["vpn"]["b03_classify"]["is_multi"]) == ("vpn", {}, False)
