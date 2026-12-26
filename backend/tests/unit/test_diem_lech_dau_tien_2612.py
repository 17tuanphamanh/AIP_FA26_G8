"""R-A (26/12) — tìm NODE ĐẦU TIÊN cho kết quả khác nhau giữa hai lần chạy: B3 → B6 → B8/B9 → B10 → B11 → B12/B14.

`trace()` chạy đồ thị thật trên `GraphHarness`, đọc lại chuỗi checkpoint và rút mỗi node thành vài trường có nghĩa (intent, slot, chunk, điểm, loại
nhu cầu, trích dẫn, dữ kiện, luật, cổng, phiếu, node kế tiếp). `first_divergence()` trả tên node và tên TRƯỜNG đầu tiên khác. None chỉ nghĩa
là không thấy khác ở các trường đo, KHÔNG kết luận văn bản cùng nghĩa/đúng. Test kiểm lượt đầu tới điểm dừng và dùng dòng audit cuối mỗi node;
chưa là trace đa lượt/đa ý đầy đủ. Giá trị slot, dữ kiện và hành động chỉ giữ mã băm; không có câu người dùng, chữ của model hay ghi chú.

Mỗi ca dưới đây đổi MỘT đầu vào ở một tầng và kiểm công cụ chỉ đúng tầng đó (ca cuối đổi hai, phải chỉ tầng sớm hơn). Ma trận định tuyến 67 ca
nằm ở `test_on_dinh_dau_ra_2612.py`, không lặp lại ở đây.

GIỚI HẠN: ScriptedLLM, KB giả, bằng chứng M5 giả. Đây là công cụ chẩn đoán, KHÔNG phải số đo chất lượng hay độ ổn định của model thật, và chưa
có ca phản hồi thật nào của người dùng trong này.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from itertools import pairwise, zip_longest
from typing import Any, cast

import pytest
from app.core.clock import FakeClock
from app.core.hashing import hash_action
from app.domain.ticket_state import ChunkRef
from app.llm.providers.scripted import Reply, Step
from app.rag.models import EvidenceBlock, RetrievalResult
from app.risk.review_sampler import ReviewSampler
from app.tools.models import UserDeviceIn
from tests.fakes.ad_seed import seed_ad
from tests.fakes.graph import GraphHarness
from tests.fakes.llm import make_gateway
from tests.fakes.rag import FakeRag
from tests.fakes.vpn import SeedVpn
from tests.fixtures.llm.vpn import vpn_scripts
from tests.unit.test_b12_assess import AFTER_HOURS, IN_HOURS
from tests.unit.test_b12_review import BAD_EVIDENCE, FakeEvidence
from tests.unit.test_risk_review_sampler import CFG, PROMPT, Act, Provider
from tests.unit.test_risk_review_vote import escalate

pytestmark = pytest.mark.asyncio

OWN = "gia hạn VPN cho máy LAP-0342"  # máy của nv001
OTHER = "gia hạn VPN cho máy LAP-0417"  # máy của nv002: không luật nào khớp → bước rà soát M5

type Trace = list[tuple[str, dict[str, Any]]]


# ==== công cụ ===========================================================================================================

AUDIT_STEPS = {
    "b03_classify": ("B3", "B4", "B5"), "b06_diagnose": ("B6", "B7"), "b08_retrieve": ("B8",), "b10_route": ("B9", "B10"),
    "b11_slots": ("B11",), "b12_assess": ("B13/B14", "B14"),
}  # fmt: skip


def _h(value: Any) -> str:
    return hash_action({"v": value})[:12]


def _hashed(values: Any) -> dict[str, str]:
    return {key: _h(value) for key, value in (values or {}).items()}


def _project(h: GraphHarness, node: str, v: dict[str, Any]) -> dict[str, Any]:
    """Kết quả có nghĩa của một node, từ state ngay sau node đó và dòng audit của nó."""
    rows = [r for r in h.audit.rows if r["ticket_id"] == "t1" and r["step"] in AUDIT_STEPS[node]]
    row = rows[-1] if rows else {"event": None, "detail": {}}
    detail = row["detail"]
    out: dict[str, Any] = {"event": row["event"], "exit_code": v.get("exit_code"), "next": v.get("next")}
    if node == "b03_classify":
        return out | {"intent": v.get("intent"), "slots": _hashed(v.get("slots"))}
    if node == "b06_diagnose":
        return out | {"facts": _hashed(v.get("facts")), "slots": _hashed(v.get("slots"))}
    if node == "b08_retrieve":
        return out | {
            "kb_version": detail.get("kb_version"), "chunks": detail.get("chunk_ids"), "top_score": detail.get("top_score"),
            "scores": [c.score for c in v.get("retrieved") or []], "above_threshold": detail.get("above_threshold"),
        }  # fmt: skip
    if node == "b10_route":
        return out | {"need_type": v.get("need_type"), "citation": detail.get("citation"), "cited": detail.get("cited")}
    if node == "b11_slots":
        action = v.get("intended_action")
        return out | {
            "missing": detail.get("missing"), "facts": _hashed(detail.get("facts")), "procedure": detail.get("procedure_doc"),
            "action": None if action is None else hash_action(action)[:12],
        }  # fmt: skip
    reviews = h.risk_reviews.of("t1")
    review = reviews[-1] if reviews else None
    return out | {
        "rule": row.get("matched_rule_id"), "route": detail.get("route"), "gate": detail.get("gate", detail.get("manual", {}).get("gate")),
        "reason": None if review is None else review.reason, "calls": None if review is None else review.calls,
        "votes": None if review is None else (review.votes_approval, review.votes_escalate_l2),
        "suggested": None if review is None else review.suggested_route, "dossier": v.get("risk_review_version"),
    }  # fmt: skip


async def trace(
    text: str = OWN, *, at: datetime = IN_HOURS, rag: FakeRag | None = None, vpn: Callable[[FakeClock], SeedVpn] = SeedVpn,
    evidence: FakeEvidence | None = None, votes: Provider | None = None, **scripts: Any,
) -> Trace:  # fmt: skip
    """Một yêu cầu mới, B1 → … → điểm dừng đầu tiên. `scripts` ghi đè phản hồi LLM theo prompt; `votes` là 5 mẫu của bước rà soát."""
    clock = FakeClock(at)
    gw = make_gateway(vpn_scripts(**scripts), clock=clock)  # type: ignore[arg-type]
    judge = make_gateway(providers={"scripted": votes or Provider()}, clock=clock)
    assert CFG is not None
    sampler = ReviewSampler(judge.client, PROMPT, timeout_s=CFG.timeout_s, deadline_s=CFG.deadline_s, clock=clock)
    h = GraphHarness(clock=clock, nodes="real", llm=gw.client, rag=rag or kb(), ad=seed_ad(at, ["nv001"]), vpn=vpn(clock),
                     risk_review=True, risk_sampler=sampler, risk_evidence=evidence)  # fmt: skip
    h.identity.add_session("s-nv001", "nv001", expires_at=clock.now() + timedelta(days=1))
    h.tickets.register("t1", clock.now(), requester_id="nv001")
    await h.runner.submit("t1", session_id="s-nv001", redacted_request=text)
    snaps = [s async for s in h.runner.graph.aget_state_history(h.runner.config("t1"))][::-1]  # LangGraph trả mới nhất trước
    ran = [(before.next[0], after.values) for before, after in pairwise(snaps) if before.next]
    return [(node, _project(h, node, values)) for node, values in ran if node in AUDIT_STEPS]


def first_divergence(a: Trace, b: Trace) -> tuple[str, tuple[str, ...]] | None:
    """(node, các trường khác nhau) của node đầu tiên lệch; None = chưa thấy trường đo khác. Không chấm ngữ nghĩa văn bản."""
    missing: tuple[str, dict[str, Any]] = ("", {})
    for (node, left), (other, right) in zip_longest(a, b, fillvalue=missing):
        if node != other:
            return node or other, ("node",)
        if fields := tuple(sorted(k for k in left.keys() | right.keys() if left.get(k) != right.get(k))):
            return node, fields
    return None


# ==== đầu vào giả ========================================================================================================


def kb(chunk: str = "c1", score: float = 0.99, *, answerable: bool = False, procedures: set[str] | None = None) -> FakeRag:
    ref = ChunkRef(chunk_id=chunk, doc_id="KB-VPN-004", version=1, seq=0, title="T", heading_path="H", score=score, excerpt="x")
    block = EvidenceBlock(anchor_chunk_id=chunk, doc_id="KB-VPN-004", title="T", heading_path="H", score=score, text="Mở ABC Connect.", tokens=5)
    result = RetrievalResult(chunks=[ref], top_score=score, kb_version="a" * 64, intent_filter_fallback=False, fallback_tried=False,
                             retries=0, query_truncated=False)  # fmt: skip
    return FakeRag(result=result, evidence=[block] if answerable else [], procedures=procedures)


def says(payload: dict[str, Any]) -> Callable[[Any], Step]:
    return lambda _: Reply(payload)


def answers(text: str, cite: str = "c1") -> Callable[[Any], Step]:
    return says({"answer_markdown": text, "citations": [cite], "cannot_answer": False})


INFO = says({"type": "info", "confidence": 0.9})
IT_HELP = says({"intents": [{"type": "it_help", "confidence": 0.92, "span": OWN, "action_hint": None, "slots": {}}], "is_multi": False})


class DeviceChangesAfterB06(SeedVpn):
    """Máy còn đăng ký lúc B6 tra, đã bị gỡ lúc B11 tra lại."""

    async def check_device_registered(self, a: UserDeviceIn, timeout: float) -> object:
        rows = cast(list[dict[str, Any]], await super().check_device_registered(a, timeout))
        return rows if self.calls["check_device_registered"] == 1 else [{**r, "registered": False} for r in rows]


def split_votes() -> Provider:
    return Provider({4: Act(raw=escalate()), 5: Act(raw=escalate())})


# ==== ca phản chứng ======================================================================================================


@pytest.mark.parametrize(
    ("left", "right"),
    [
        pytest.param({}, {"text": "Mình cần gia hạn VPN trên máy LAP-0342 nhé"}, id="cau-hoi-khac-chu"),
        pytest.param(
            {"rag": kb(answerable=True), "b10_need_type": INFO, "b10_answer": answers("Bạn mở ABC Connect.")},
            {"rag": kb(answerable=True), "b10_need_type": INFO, "b10_answer": answers("Trước hết, hãy khởi động ABC Connect.")},
            id="cau-tra-loi-khac-chu",
        ),
    ],
)
async def test_different_wording_is_not_a_divergence(left: dict[str, Any], right: dict[str, Any]) -> None:
    a, b = await trace(**left), await trace(**right)
    assert [node for node, _ in a][:4] == ["b03_classify", "b06_diagnose", "b08_retrieve", "b10_route"]
    assert first_divergence(a, b) is None


CASES: dict[str, tuple[dict[str, Any], dict[str, Any], str, set[str]]] = {
    "intent": ({}, {"b03_classify": IT_HELP}, "b03_classify", {"intent", "slots"}),
    "slot": ({}, {"text": OTHER}, "b03_classify", {"slots"}),
    "chunk": ({}, {"rag": kb("c2")}, "b08_retrieve", {"chunks"}),
    "diem": ({}, {"rag": kb(score=0.3)}, "b08_retrieve", {"scores", "top_score", "above_threshold"}),
    "loai-nhu-cau": ({}, {"b10_need_type": INFO}, "b10_route", {"need_type", "next"}),
    "trich-dan": (
        {"rag": kb(answerable=True), "b10_need_type": INFO, "b10_answer": answers("Bạn mở ABC Connect.")},
        {"rag": kb(answerable=True), "b10_need_type": INFO, "b10_answer": answers("Bạn mở ABC Connect.", cite="c-la")},
        "b10_route", {"citation", "cited", "next"},
    ),
    "thieu-quy-trinh": ({}, {"rag": kb(procedures=set())}, "b11_slots", {"event", "next"}),
    "du-kien-doi": ({}, {"vpn": DeviceChangesAfterB06}, "b11_slots", {"facts", "action"}),
    "gio-hanh-chinh": ({}, {"at": AFTER_HOURS}, "b12_assess", {"rule", "route", "next"}),
    "hai-cho-cung-lech": ({}, {"rag": kb("c2"), "b10_need_type": INFO}, "b08_retrieve", {"chunks"}),
}  # fmt: skip


@pytest.mark.parametrize(("left", "right", "node", "fields"), CASES.values(), ids=CASES.keys())
async def test_first_divergence_names_the_node_that_changed(left: dict[str, Any], right: dict[str, Any], node: str, fields: set[str]) -> None:
    found = first_divergence(await trace(**left), await trace(**right))
    assert found is not None and found[0] == node and fields <= set(found[1]), found


async def test_vote_split_is_a_divergence_in_the_votes_only() -> None:
    """Cùng hồ sơ, cùng 5 lần gọi, cùng node kế tiếp: chỉ phiếu, lý do và gợi ý khác — tuyến không đổi theo phiếu."""
    a = await trace(OTHER, evidence=FakeEvidence())
    b = await trace(OTHER, evidence=FakeEvidence(), votes=split_votes())
    assert first_divergence(a, b) == ("b12_assess", ("reason", "suggested", "votes"))
    node, last = b[-1]
    assert (node, last["gate"], last["calls"], last["votes"], last["next"]) == ("b12_assess", "ELIGIBLE", 5, (3, 2), "risk_review_wait")


async def test_bad_evidence_shows_up_at_the_gate() -> None:
    a = await trace(OTHER, evidence=FakeEvidence())
    b = await trace(OTHER, evidence=FakeEvidence(BAD_EVIDENCE["ghi-chu-trung-du-kien-backend"]))
    found = first_divergence(a, b)
    assert found is not None and found[0] == "b12_assess" and {"calls", "dossier", "gate", "votes"} <= set(found[1])
    assert (b[-1][1]["gate"], b[-1][1]["calls"], b[-1][1]["dossier"]) == ("INVALID_DATA", 0, None)


async def test_trace_holds_no_request_text_or_identifier() -> None:
    shown = repr(await trace(OTHER, evidence=FakeEvidence()))
    assert not [text for text in (OTHER, "gia hạn", "LAP-0417", "nv001", "nv002", "quyền") if text in shown]
