"""D-104 R2: hồ sơ L1 xác minh dữ kiện — luật thuần (`domain/risk_review.py`), `is_replay`/`claim_miss` của repository, và hợp đồng
nhận → xác minh → chạy lại trên kho giả. Điều kiện `WHERE` của bản SQL chưa kiểm ở đây (cần Postgres — R2b)."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import pytest
from app.core.hashing import hash_action
from app.db.risk_reviews import CLAIM_EVENT, OVERDUE_EVENT, claim_miss, is_replay
from app.domain.risk_review import (
    REVIEW_REASONS,
    ClaimReview,
    NewReview,
    ReviewBinding,
    ReviewCase,
    ReviewItem,
    ReviewReason,
    ReviewRow,
    VerifyReview,
    check_bindings,
    dump_bindings,
    verified_payload,
)
from app.risk.review_models import BatchReason, GateReason
from pydantic import ValidationError
from tests.fakes.graph import GraphHarness

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
SOON = NOW + timedelta(hours=1)
F1 = ReviewItem(id="F1", kind="fact", source="backend", known=True, expires_at=SOON)
N1 = ReviewItem(id="N1", kind="note", source="l1", known=True)
F2 = ReviewItem(id="F2", kind="fact", source="backend", known=False)
CASE = ReviewCase(targets=("R", "S"), items=(F1, N1, F2))


def bind(*pairs: tuple[str, str]) -> tuple[ReviewBinding, ...]:
    return tuple(ReviewBinding(item_id=item, target=target) for item, target in pairs)


GOOD = bind(("F1", "R"), ("N1", "S"))


# ---- hồ sơ -----------------------------------------------------------------------------------------------------------


def test_reasons_match_r1() -> None:
    gate = set(get_args(GateReason.__value__)) - {"ELIGIBLE", "RULE_DECIDED"}
    assert set(REVIEW_REASONS) == gate | set(get_args(BatchReason.__value__))
    assert get_args(ReviewReason.__value__) == REVIEW_REASONS


@pytest.mark.parametrize(
    "over",
    [
        {"source": "user"},
        {"source": "llm"},
        {"kind": "text"},
        {"id": "có dấu"},
        {"known": "yes"},
        {"expires_at": NOW.replace(tzinfo=None)},  # thiếu múi giờ
        {"text": "nội dung ghi chú"},
    ],
)
def test_item_rejects(over: dict[str, Any]) -> None:
    data: dict[str, Any] = {"id": "F1", "kind": "fact", "source": "backend", "known": True}
    assert ReviewItem(**data).id == "F1"
    with pytest.raises(ValidationError):
        ReviewItem(**{**data, **over})


@pytest.mark.parametrize(
    "over",
    [{"targets": ()}, {"targets": ("R", "R")}, {"targets": (" ",)}, {"items": ()}, {"items": (F1, F1)}, {"route": "APPROVAL"}],
)
def test_case_rejects(over: dict[str, Any]) -> None:
    data: dict[str, Any] = {"targets": ("R",), "items": (F1,)}
    assert ReviewCase(**data).targets == ("R",)
    with pytest.raises(ValidationError):
        ReviewCase(**{**data, **over})


@pytest.mark.parametrize("extra", ["route", "decision", "verifier_id"])
def test_binding_has_no_room_for_a_decision(extra: str) -> None:
    with pytest.raises(ValidationError):
        ReviewBinding.model_validate({"item_id": "F1", "target": "R", extra: "APPROVAL"})


def test_case_survives_storage_with_the_same_hash() -> None:
    stored = json.dumps(CASE.model_dump(mode="json"))
    loaded = ReviewCase.model_validate_json(stored)
    assert loaded == CASE and hash_action(loaded) == hash_action(CASE)


def test_hash_changes_with_any_part_of_the_case() -> None:
    later = F1.model_copy(update={"expires_at": SOON + timedelta(seconds=1)})
    others = [
        ReviewCase(targets=("R",), items=CASE.items),
        ReviewCase(targets=CASE.targets, items=(F1, N1)),
        ReviewCase(targets=CASE.targets, items=(later, N1, F2)),
        ReviewCase(targets=CASE.targets, items=(F1, N1, F2.model_copy(update={"known": True}))),
    ]
    assert len({hash_action(c) for c in (CASE, *others)}) == 5


# ---- cặp mục → tài nguyên --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bindings", "expected"),
    [
        (GOOD, "ok"),
        (GOOD[::-1], "ok"),
        ((), "invalid"),
        (bind(("F1", "R")), "invalid"),  # thiếu N1
        (bind(("F1", "R"), ("F1", "S"), ("N1", "S")), "invalid"),  # một mục, hai tài nguyên
        (bind(("F1", "R"), ("N1", "T")), "invalid"),  # tài nguyên ngoài hồ sơ
        (bind(("F1", "R"), ("N1", "S"), ("X9", "R")), "invalid"),  # mục ngoài hồ sơ
        (bind(("F1", "R"), ("N1", "S"), ("F2", "R")), "invalid"),  # mục chưa biết không gắn được
    ],
)
def test_check_bindings(bindings: tuple[ReviewBinding, ...], expected: str) -> None:
    assert check_bindings(CASE, bindings, NOW) == expected


def test_expiry_is_inclusive_and_makes_bindings_stale() -> None:
    assert check_bindings(CASE, GOOD, SOON - timedelta(microseconds=1)) == "ok"
    assert check_bindings(CASE, GOOD, SOON) == "stale"
    assert check_bindings(CASE, bind(("N1", "S")), SOON) == "ok"  # tải lại: chỉ còn N1 dùng được
    nothing_known = ReviewCase(targets=("R",), items=(F2,))
    assert check_bindings(nothing_known, bind(("F2", "R")), NOW) == "stale"


# ---- replay, lý do trượt ---------------------------------------------------------------------------------------------


REQ = VerifyReview(review_id=1, version=2, dossier_hash=hash_action(CASE), verifier_id="l1_01", bindings=GOOD, at=NOW)


def row(**over: Any) -> ReviewRow:
    """Hồ sơ đã được `REQ` xác minh."""
    base = ReviewRow(
        review_id=1, ticket_id="t1", requester_id="nv001", requested_for="nv002", status="verified", version=3, dossier_version=1,
        dossier_hash=REQ.dossier_hash, policy_version=None, reason="MISSING_CONTEXT", case=CASE, calls=0, votes_approval=None,
        votes_escalate_l2=None, suggested_route=None, no_assignee=False, deadline=NOW + timedelta(hours=24), overdue_at=None,
        claimed_by="l1_01", claimed_at=NOW, verified_by="l1_01", verified_at=NOW, bindings=GOOD, created_at=NOW,
    )  # fmt: skip
    return replace(base, **over)


CHANGED: list[dict[str, Any]] = [
    {"review_id": 2},
    {"version": 1},
    {"version": 3},
    {"dossier_hash": "0" * 64},
    {"verifier_id": "l1_02"},
    {"at": NOW + timedelta(microseconds=1)},
    {"bindings": bind(("F1", "S"), ("N1", "S"))},
    {"bindings": bind(("F1", "R"))},
]


def test_replay_accepts_only_the_recorded_event() -> None:
    assert is_replay(row(), REQ)
    assert is_replay(row(), replace(REQ, bindings=GOOD[::-1]))  # thứ tự gửi không quan trọng
    assert dump_bindings(GOOD) == dump_bindings(GOOD[::-1])


@pytest.mark.parametrize("change", CHANGED)
def test_replay_rejects_any_changed_field(change: dict[str, Any]) -> None:
    assert not is_replay(row(), replace(REQ, **change))


def test_replay_needs_a_verified_row() -> None:
    assert not is_replay(None, REQ)
    assert not is_replay(row(status="claimed"), REQ)
    assert not is_replay(row(bindings=None), REQ)


@pytest.mark.parametrize(
    ("over", "user", "takeover", "expected"),
    [
        ({}, "l1_02", False, "closed"),
        ({"status": "open", "claimed_by": None, "ticket_closed": True}, "l1_02", False, "closed"),
        ({"status": "claimed"}, "nv001", True, "self_review"),
        ({"status": "claimed"}, "nv002", True, "self_review"),
        ({"status": "claimed"}, "l1_01", False, "claimed"),
        ({"status": "claimed"}, "l1_02", False, "taken"),
        ({"status": "claimed"}, "it_mgr01", True, "stale"),
        ({"status": "open", "claimed_by": None}, "l1_02", False, "stale"),
    ],
)
def test_claim_miss(over: dict[str, Any], user: str, takeover: bool, expected: str) -> None:
    req = ClaimReview(review_id=1, user_id=user, takeover=takeover, version=1, at=NOW)
    assert claim_miss(row(**over), req) == expected
    assert claim_miss(None, req) == "not_found"


def test_payload_copies_from_the_stored_case() -> None:
    claimed = row(status="claimed", version=2)
    payload = verified_payload(claimed, GOOD[::-1], "l1_01", NOW)
    assert payload == {
        "review_id": "1", "version": 2, "dossier_hash": REQ.dossier_hash, "verifier_id": "l1_01",
        "bindings": [{"item_id": "F1", "target": "R"}, {"item_id": "N1", "target": "S"}],
    }  # fmt: skip
    for bad, at in ((bind(("F1", "R")), NOW), (GOOD, SOON)):
        with pytest.raises(ValueError, match="check_bindings"):
            verified_payload(claimed, bad, "l1_01", at)


# ---- kho giả: nhận, xác minh, quá hạn --------------------------------------------------------------------------------


async def opened() -> GraphHarness:
    h = GraphHarness()
    h.tickets.register("t1", NOW, requester_id="nv001")
    new = NewReview(ticket_id="t1", requested_for="nv002", reason="MISSING_CONTEXT", case=CASE, deadline=NOW + timedelta(hours=24))
    assert await h.risk_reviews.create(new, at=NOW) == "1"
    return h


def claim(user: str, version: int, *, takeover: bool = False) -> ClaimReview:
    return ClaimReview(review_id=1, user_id=user, takeover=takeover, version=version, at=NOW)


@pytest.mark.asyncio
async def test_verify_then_replay_then_forged() -> None:
    h = await opened()
    assert await h.risk_reviews.resolve(replace(REQ, version=1)) == "stale"  # chưa ai nhận
    assert await h.risk_reviews.claim(claim("l1_01", 1)) == "claimed"
    for change in CHANGED:
        if set(change) <= {"review_id", "version", "dossier_hash", "verifier_id"}:
            assert await h.risk_reviews.resolve(replace(REQ, **change)) == "stale"
    assert await h.risk_reviews.resolve(REQ) == "applied"
    done = await h.risk_reviews.get(1)
    assert await h.risk_reviews.resolve(REQ) == "replayed"
    for change in CHANGED:
        assert await h.risk_reviews.resolve(replace(REQ, **change)) == "stale"
    assert await h.risk_reviews.get(1) == done


@pytest.mark.asyncio
async def test_overdue_releases_the_holder_and_beats_a_late_verify() -> None:
    h = await opened()
    await h.risk_reviews.claim(claim("l1_01", 1))
    late = NOW + timedelta(hours=24)
    assert await h.risk_reviews.mark_overdue(late - timedelta(seconds=1), 10) == []
    assert await h.risk_reviews.mark_overdue(late, 10) == [1]
    assert await h.risk_reviews.mark_overdue(late, 10) == []
    assert await h.risk_reviews.resolve(REQ) == "stale"
    now = await h.risk_reviews.get(1)
    assert now is not None and (now.status, now.claimed_by, now.version, now.overdue_at) == ("open", None, 3, late)
    assert len(h.audit.of("t1", OVERDUE_EVENT)) == 1
    assert await h.risk_reviews.claim(claim("l1_02", 3)) == "claimed"  # quá hạn vẫn nhận lại được


@pytest.mark.asyncio
async def test_takeover_makes_the_first_holder_stale() -> None:
    h = await opened()
    await h.risk_reviews.claim(claim("l1_01", 1))
    assert await h.risk_reviews.claim(claim("l1_02", 2)) == "taken"
    assert await h.risk_reviews.claim(claim("it_mgr01", 2, takeover=True)) == "claimed"
    assert await h.risk_reviews.resolve(REQ) == "stale"
    assert [r["detail"]["takeover"] for r in h.audit.of("t1", CLAIM_EVENT)] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("user", ["nv001", "nv002"])
async def test_own_case_is_neither_listed_nor_claimable(user: str) -> None:
    h = await opened()
    assert await h.risk_reviews.list_active(10, viewer_id=user) == []
    assert len(await h.risk_reviews.list_active(10, viewer_id="l1_01")) == 1
    assert await h.risk_reviews.claim(claim(user, 1, takeover=True)) == "self_review"
