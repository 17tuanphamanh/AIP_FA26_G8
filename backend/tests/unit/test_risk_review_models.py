"""R1: kiểu dữ liệu rà soát M5 — kiểu chặt, đúng ba nhãn, vị trí trích dẫn nửa mở, không có AUTO."""

import json
from typing import Any

import pytest
from app.risk.review_models import (
    ApprovalVote,
    EscalateVote,
    FactItem,
    GateContext,
    GateResult,
    NoteItem,
    NullVote,
    PolicyItem,
    QuoteSpan,
    ReviewBatch,
    ReviewDossier,
    ReviewOutcome,
    ReviewReply,
    ReviewVersions,
    SampleReply,
    VoteCount,
)
from pydantic import BaseModel, ValidationError

APPROVE: dict[str, Any] = {"decision": "APPROVAL", "reason_code": "AUTH_REQUIRED", "evidence_refs": ["F1", "F2", "P1"],
                           "quote": "R chỉ có quyền đọc, thiếu quyền ghi."}  # fmt: skip
ESCALATE: dict[str, Any] = {**APPROVE, "decision": "ESCALATE_L2", "reason_code": "SPECIALIST_REQUIRED"}
NULL: dict[str, Any] = {"decision": None, "reason_code": "INSUFFICIENT_EVIDENCE"}
V = ReviewVersions(ticket_version=7, policy_version=3)


def _parse(data: object) -> ApprovalVote | EscalateVote | NullVote:
    return ReviewReply.model_validate_json(json.dumps(data)).root


@pytest.mark.parametrize(("data", "cls"), [(APPROVE, ApprovalVote), (ESCALATE, EscalateVote), (NULL, NullVote)])
def test_three_labels_parse_to_their_own_type(data: dict[str, Any], cls: type[BaseModel]) -> None:
    reply = _parse(data)
    assert type(reply) is cls
    assert reply.decision == data["decision"]


BAD_REPLIES: dict[str, Any] = {
    "auto": {**APPROVE, "decision": "AUTO"},
    "nhan-chu-thuong": {**APPROVE, "decision": "approval"},
    "ma-ly-do-cua-nhan-khac": {**APPROVE, "reason_code": "SPECIALIST_REQUIRED"},
    "ma-ly-do-null-cho-phieu": {**ESCALATE, "reason_code": "INSUFFICIENT_EVIDENCE"},
    "truong-thua": {**APPROVE, "confidence": 0.9},
    "thieu-nhan": {k: v for k, v in APPROVE.items() if k != "decision"},
    "thieu-trich-dan": {k: v for k, v in APPROVE.items() if k != "quote"},
    "hai-ref": {**APPROVE, "evidence_refs": ["F1", "F2"]},
    "bon-ref": {**APPROVE, "evidence_refs": ["F1", "F2", "P1", "P2"]},
    "ref-khong-phai-chuoi": {**APPROVE, "evidence_refs": [1, 2, 3]},
    "ref-rong": {**APPROVE, "evidence_refs": ["F1", "", "P1"]},
    "trich-dan-rong": {**APPROVE, "quote": ""},
    "trich-dan-toan-trang": {**APPROVE, "quote": "  \n"},
    "span-rong": {**APPROVE, "quote_span": {"start": 3, "end": 3}},
    "span-chuoi": {**APPROVE, "quote_span": {"start": "0", "end": 3}},
    "null-kem-trich-dan": {**NULL, "quote": "x"},
    "null-thieu-ma": {"decision": None},
    "null-dang-chuoi": {**NULL, "decision": "null"},
    "mang": [APPROVE],
    "chuoi": "APPROVAL",
}


@pytest.mark.parametrize("name", sorted(BAD_REPLIES))
def test_reply_schema_rejects(name: str) -> None:
    with pytest.raises(ValidationError):
        _parse(BAD_REPLIES[name])


def test_errors_do_not_print_input_values() -> None:
    with pytest.raises(ValidationError) as e:
        _parse({**APPROVE, "decision": "BI-MAT-KHONG-DUOC-LO"})
    assert "BI-MAT" not in str(e.value)


def test_quote_span_is_half_open() -> None:
    span = QuoteSpan(start=0, end=2)
    assert "abc"[span.start : span.end] == "ab"


@pytest.mark.parametrize(("start", "end"), [(2, 2), (3, 2), (-1, 2), (0, 0), (True, 2), (0, 2.0), ("0", 2)])
def test_quote_span_rejects(start: Any, end: Any) -> None:
    with pytest.raises(ValidationError):
        QuoteSpan(start=start, end=end)


@pytest.mark.parametrize("over", [{"ticket_version": 0}, {"policy_version": "3"}, {"policy_version": None}, {"x": 1}])
def test_versions_are_strict(over: dict[str, Any]) -> None:
    data: dict[str, Any] = {"ticket_version": 7, "policy_version": 3, **over}
    with pytest.raises(ValidationError):
        ReviewVersions(**data)


def test_models_are_frozen() -> None:
    with pytest.raises(ValidationError):
        V.ticket_version = 8


def test_dossier_rejects_duplicate_ids_across_kinds() -> None:
    note, policy = NoteItem(id="F1", text="x"), PolicyItem(id="P1", text="y", supports_route="APPROVAL")
    fact = FactItem(id="F1", subject="U1", target=None, result="MISSING_WRITE", supports_route="APPROVAL")
    with pytest.raises(ValidationError, match="id bị trùng"):
        ReviewDossier(versions=V, target="R", requested_permission="write", notes=(note,), facts=(fact,), policies=(policy,))


@pytest.mark.parametrize(
    "over",
    [
        {"raw": None},
        {"error": "TIMEOUT"},
        {"sample_idx": 0},
        {"sample_idx": 6},
        {"sample_idx": True},
        {"attempt": 3},
        {"attempt": True},
        {"raw": None, "error": "LOI_LA"},
    ],
)
def test_sample_reply_rejects(over: dict[str, Any]) -> None:
    data: dict[str, Any] = {"batch_id": "b1", "sample_idx": 1, "attempt": 1, "versions": V, "raw": "{}"}
    assert SampleReply(**data).sample_idx == 1
    data.update(over)
    with pytest.raises(ValidationError):
        SampleReply(**data)


def test_vote_count_score_is_share_of_five() -> None:
    votes = VoteCount(approval=4, escalate_l2=1)
    assert votes.scores == {"APPROVAL": 0.8, "ESCALATE_L2": 0.2}
    assert votes.leader == "APPROVAL"
    with pytest.raises(ValidationError, match="đúng 5 phiếu"):
        VoteCount(approval=4, escalate_l2=0)


@pytest.mark.parametrize(
    "data",
    [
        {"reason": "UNVERIFIED", "votes": VoteCount(approval=5, escalate_l2=0), "suggested_route": "APPROVAL"},
        {"reason": "SPLIT"},
        {"reason": "SPLIT", "votes": VoteCount(approval=3, escalate_l2=2), "suggested_route": "APPROVAL"},
        {"reason": "SPLIT", "votes": VoteCount(approval=5, escalate_l2=0), "suggested_route": "APPROVAL"},
        {"reason": "PENDING_CONFIRMATION", "votes": VoteCount(approval=5, escalate_l2=0), "suggested_route": "ESCALATE_L2"},
        {"reason": "PENDING_CONFIRMATION", "votes": VoteCount(approval=5, escalate_l2=0)},
        {"reason": "STALE", "suggested_route": "AUTO"},
        {"reason": "STALE", "handoff_status": "AUTO"},
    ],
)
def test_outcome_rejects_inconsistent_values(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ReviewOutcome(**data)


# ---- cổng trước khi gọi ----------------------------------------------------------------------------------------------


def gate_data(target: str | None = None, **over: Any) -> dict[str, Any]:
    fact = FactItem(id="F2", subject="U1", target=target, result="MISSING_WRITE", supports_route="APPROVAL")
    dossier = ReviewDossier(
        versions=V, target="R", requested_permission="write", notes=(NoteItem(id="F1", text="x"),), facts=(fact,), policies=()
    )
    flags = dict.fromkeys(("policy_confirmed", "auto_excluded", "diagnosis_allowed", "facts_trusted", "notes_sourced"), "YES")
    return {"dossier": dossier, **flags, "open_point": "NOTE_LINK", **over}


@pytest.mark.parametrize("name", sorted(gate_data()))
def test_gate_context_has_no_default(name: str) -> None:
    data = gate_data()
    assert GateContext(**data).open_point == "NOTE_LINK"
    del data[name]
    with pytest.raises(ValidationError, match=name):
        GateContext(**data)


@pytest.mark.parametrize(
    "over",
    [
        {"auto_excluded": True},
        {"auto_excluded": None},
        {"auto_excluded": "yes"},
        {"open_point": "NOTE"},
        {"dossier": None},
        {"user_text": "x"},
    ],
)
def test_gate_context_rejects(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        GateContext(**gate_data(**over))


def test_gate_context_rejects_link_that_is_already_known() -> None:
    with pytest.raises(ValidationError, match="xét lại luật"):
        GateContext(**gate_data(target="R"))
    assert GateContext(**gate_data(target="R", open_point="OTHER")).open_point == "OTHER"
    assert GateContext(**gate_data(target="S")).dossier.facts[0].target == "S"


def test_dossier_needs_versions() -> None:
    with pytest.raises(ValidationError, match="versions"):
        ReviewDossier(**{**dict(gate_data()["dossier"]), "versions": None})


@pytest.mark.parametrize(
    ("reason", "calls"),
    [("ELIGIBLE", 5), ("RULE_DECIDED", 0), ("INVALID_DATA", 0), ("POLICY_GAP", 0), ("MISSING_CONTEXT", 0)],
)
def test_gate_result_calls_five_or_nothing(reason: Any, calls: int) -> None:
    assert GateResult(reason=reason).calls == calls


def test_gate_result_rejects_unknown_reason() -> None:
    bad: Any = "AUTO"
    with pytest.raises(ValidationError):
        GateResult(reason=bad)


@pytest.mark.parametrize("model", [ReviewReply, ReviewBatch, SampleReply, ReviewOutcome, GateContext, GateResult])
def test_no_schema_offers_auto(model: type[BaseModel]) -> None:
    assert '"AUTO"' not in json.dumps(model.model_json_schema())
