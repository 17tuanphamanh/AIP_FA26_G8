"""D-104 R2b: `risk_reviews` trên Postgres 16 thật — điều kiện `WHERE` của `SqlRiskReviewStore` mà kho giả chỉ chép lại
(`tests/fakes/risk_reviews.py`), rồi đồ thị node giả chết giữa chừng và ticket cha/con. Không LLM. Chỉ chạy ở verify/CI (testcontainers).

Đua: ca nào cần thứ tự chắc chắn thì giữ khoá dòng ở một transaction khác và chờ tới khi lệnh kia THẬT SỰ bị chặn (`_until_blocked`).
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest
import pytest_asyncio
from alembic import command
from app.core.clock import FakeClock
from app.core.hashing import hash_action
from app.db.models import AuditLog
from app.db.risk_reviews import (
    CLAIM_EVENT,
    OVERDUE_EVENT,
    SqlRiskReviewStore,
    _audit_row,
)
from app.db.runtime import OrphanChild, SqlDeadlineStore
from app.db.tickets import SqlTicketStore
from app.domain.risk_review import (
    ClaimReview,
    NewReview,
    ResolveOutcome,
    ReviewBinding,
    ReviewCase,
    ReviewItem,
    ReviewRow,
    VerifyReview,
    verified_payload,
)
from app.domain.states import S_ASSESSING, S_CLASSIFYING, S_PENDING_APPROVAL
from app.graph import effects
from app.graph.late_event import deliver_event
from app.graph.nodes import b12_assess
from app.graph.review_source import policy_version
from app.graph.runner import RunResult
from app.graph.worker_jobs import WorkerJobs
from sqlalchemy import insert, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from tests.fakes.graph import Crash
from tests.integration.graph_pg import (
    APPROVER,
    REQUESTER,
    SESSION,
    PgRuntime,
    create_ticket,
    open_pg_runtime,
    scalar,
    seed_users,
)
from tests.integration.pg import PgUrls, alembic_config, fresh_database
from tests.integration.test_t20b_pg import (
    _children,
    _close_turns,
    _final,
    _notice,
    _parent,
    _run,
    _turn,
)
from tests.unit.test_b12_assess import _action, _state

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
DEADLINE = NOW + timedelta(hours=24)
L1, L1_B, MANAGER, FOR = APPROVER, "l1-review-b", "mgr-review", "nv-review-for"
CASE = ReviewCase(
    targets=("R", "S"),
    items=(
        ReviewItem(id="F1", kind="fact", source="backend", known=True, expires_at=NOW + timedelta(hours=1)),
        ReviewItem(id="N1", kind="note", source="l1", known=True),
        ReviewItem(id="F2", kind="fact", source="backend", known=False),
    ),
)
GOOD = (ReviewBinding(item_id="F1", target="R"), ReviewBinding(item_id="N1", target="S"))


@pytest.fixture(scope="module")
def db(pg: PgUrls) -> Iterator[PgUrls]:
    with fresh_database(pg) as fresh:
        command.upgrade(alembic_config(fresh), "head")
        yield fresh


@pytest_asyncio.fixture
async def rw(db: PgUrls) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(db.role("app_rw"))
    await seed_users(engine)
    async with engine.begin() as conn:
        await conn.execute(text(
            "INSERT INTO users (user_id, username, role) VALUES "
            f"('{L1_B}', 'review.l1b', 'l1'), ('{MANAGER}', 'review.mgr', 'manager'), ('{FOR}', 'review.for', 'employee') "
            "ON CONFLICT DO NOTHING"
        ))  # fmt: skip
    yield engine
    await engine.dispose()


async def _ticket(rw: AsyncEngine) -> str:
    ticket = f"rr-{uuid4().hex[:12]}"
    await create_ticket(rw, ticket)
    return ticket


def _new(ticket: str, *, requested_for: str = FOR) -> NewReview:
    return NewReview(ticket_id=ticket, requested_for=requested_for, reason="MISSING_CONTEXT", case=CASE, deadline=DEADLINE)


async def _open(rw: AsyncEngine, ticket: str | None = None, *, requested_for: str = FOR) -> int:
    return int(await SqlRiskReviewStore(rw).create(_new(ticket or await _ticket(rw), requested_for=requested_for), at=NOW))


async def _get(rw: AsyncEngine, review_id: int) -> ReviewRow:
    row = await SqlRiskReviewStore(rw).get(review_id)
    assert row is not None
    return row


def _claim(review_id: int, user: str, version: int, *, takeover: bool = False) -> ClaimReview:
    return ClaimReview(review_id=review_id, user_id=user, takeover=takeover, version=version, at=NOW)


def _verify(review_id: int, *, version: int = 2, user: str = L1) -> VerifyReview:
    return VerifyReview(
        review_id=review_id, version=version, dossier_hash=hash_action(CASE), verifier_id=user, bindings=GOOD, at=NOW,
    )  # fmt: skip


async def _claimed(rw: AsyncEngine) -> int:
    """Hồ sơ L1 đang giữ, phiên bản 2."""
    review_id = await _open(rw)
    assert await SqlRiskReviewStore(rw).claim(_claim(review_id, L1, 1)) == "claimed"
    return review_id


async def _audit(rw: AsyncEngine, ticket: str, event: str) -> list[dict[str, Any]]:
    async with rw.connect() as conn:
        rows = await conn.execute(
            text("SELECT detail FROM audit_logs WHERE ticket_id=:t AND event=:e ORDER BY log_id"), {"t": ticket, "e": event}
        )
        return [dict(r.detail or {}) for r in rows]


async def _until_blocked(rw: AsyncEngine, task: asyncio.Task[Any]) -> None:
    """Chờ tới khi `task` đứng ở khoá dòng — không thì ca đua không chứng minh gì."""
    for _ in range(100):
        assert not task.done(), "lệnh chạy xong mà không gặp khoá"
        if await scalar(rw, "SELECT count(*) FROM pg_locks WHERE NOT granted"):
            return
        await asyncio.sleep(0.05)
    pytest.fail("lệnh không bị khoá dòng chặn")


# ---- create ----------------------------------------------------------------------------------------------------------


async def test_create_stores_the_case_and_reads_it_back(rw: AsyncEngine) -> None:
    ticket = await _ticket(rw)
    row = await _get(rw, await _open(rw, ticket))
    assert (row.ticket_id, row.requester_id, row.requested_for, row.status) == (ticket, REQUESTER, FOR, "open")
    assert (row.version, row.dossier_version, row.dossier_hash, row.case) == (1, 1, hash_action(CASE), CASE)
    assert (row.deadline, row.created_at, row.no_assignee, row.ticket_closed) == (DEADLINE, NOW, False, False)
    assert row.deadline.tzinfo == UTC
    assert await SqlRiskReviewStore(rw).get(999_999_999) is None


async def test_create_through_effects_once_is_deduplicated(rw: AsyncEngine) -> None:
    """Cùng khoá → cùng mã, một hồ sơ. Lượt khác khi còn hồ sơ mở → chỉ mục chặn, dòng `side_effects` mất cùng transaction."""
    store, ticket = SqlRiskReviewStore(rw), await _ticket(rw)
    state = {"ticket_id": ticket, "reasoning_loops": 1}
    with _run(rw, await _turn(rw, ticket)):
        refs = [await effects.once(state, "risk_review_create", store.create, _new(ticket), at=NOW, step="B14") for _ in range(2)]
    assert refs[0] is not None and refs[0] == refs[1]
    with _run(rw, await _turn(rw, ticket)), pytest.raises(IntegrityError, match="ux_risk_reviews_one_active"):
        await effects.once(state, "risk_review_create", store.create, _new(ticket), at=NOW, step="B14")
    for table in ("risk_reviews", "side_effects"):
        assert await scalar(rw, f"SELECT count(*) FROM {table} WHERE ticket_id=:t", t=ticket) == 1


async def test_two_creates_at_once_open_one_case(rw: AsyncEngine) -> None:
    ticket = await _ticket(rw)
    results = await asyncio.gather(_open(rw, ticket), _open(rw, ticket), return_exceptions=True)
    assert sorted(type(r).__name__ for r in results) == ["IntegrityError", "int"], results
    assert await scalar(rw, "SELECT count(*) FROM risk_reviews WHERE ticket_id=:t", t=ticket) == 1


async def test_next_case_after_verification_gets_the_next_dossier_version(rw: AsyncEngine) -> None:
    first = await _claimed(rw)
    assert await SqlRiskReviewStore(rw).resolve(_verify(first)) == "applied"
    second = await _get(rw, await _open(rw, (await _get(rw, first)).ticket_id))
    assert (second.dossier_version, second.version, second.status) == (2, 1, "open")


async def test_no_assignee_ignores_the_requested_for_reviewer(rw: AsyncEngine) -> None:
    """Người duy nhất còn hoạt động là người được yêu cầu hộ → không ai xác minh được. Có người nhận thì cờ tắt."""
    async with rw.begin() as conn:
        off: list[str] = list((await conn.execute(
            text("UPDATE users SET employment_status='terminated' WHERE role IN ('l1', 'manager') AND user_id <> :u "
                 "AND employment_status='active' RETURNING user_id"), {"u": L1_B},
        )).scalars())  # fmt: skip
    try:
        nobody, somebody = await _open(rw, requested_for=L1_B), await _open(rw)
    finally:
        async with rw.begin() as conn:
            await conn.execute(text("UPDATE users SET employment_status='active' WHERE user_id = ANY(:ids)"), {"ids": off})
    assert (await _get(rw, nobody)).no_assignee is True
    assert (await _get(rw, somebody)).no_assignee is False
    assert await SqlRiskReviewStore(rw).claim(_claim(nobody, L1, 1)) == "claimed"
    assert (await _get(rw, nobody)).no_assignee is False


# ---- claim -----------------------------------------------------------------------------------------------------------


async def test_claim_twice_writes_one_audit_row(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _open(rw)
    assert [await store.claim(_claim(review_id, L1, 1)) for _ in range(2)] == ["claimed", "claimed"]
    row = await _get(rw, review_id)
    assert (row.status, row.claimed_by, row.claimed_at, row.version) == ("claimed", L1, NOW, 2)
    assert await _audit(rw, row.ticket_id, CLAIM_EVENT) == [
        {"review_id": review_id, "version": 2, "claimed_by": L1, "takeover": False}
    ]


async def test_takeover_needs_the_flag_and_the_current_version(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _claimed(rw)
    assert await store.claim(_claim(review_id, L1_B, 2)) == "taken"
    assert await store.claim(_claim(review_id, MANAGER, 1, takeover=True)) == "stale"
    assert await store.claim(_claim(review_id, MANAGER, 2, takeover=True)) == "claimed"
    row = await _get(rw, review_id)
    assert (row.claimed_by, row.version) == (MANAGER, 3)
    assert await store.resolve(_verify(review_id)) == "stale"  # người giữ cũ
    assert await store.resolve(_verify(review_id, version=3)) == "stale"  # đúng phiên bản, sai người
    assert [a["takeover"] for a in await _audit(rw, row.ticket_id, CLAIM_EVENT)] == [False, True]


async def test_two_claims_at_once_one_wins(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _open(rw)
    results = await asyncio.gather(store.claim(_claim(review_id, L1, 1)), store.claim(_claim(review_id, L1_B, 1)))
    assert sorted(results) == ["claimed", "taken"]
    row = await _get(rw, review_id)
    assert row.version == 2 and row.claimed_by == (L1 if results[0] == "claimed" else L1_B)
    assert len(await _audit(rw, row.ticket_id, CLAIM_EVENT)) == 1


async def test_claim_and_its_audit_row_commit_together(rw: AsyncEngine) -> None:
    """Khoá audit đã có → INSERT vỡ → lần nhận cũng không được ghi."""
    review_id = await _open(rw)
    before = await _get(rw, review_id)
    async with rw.begin() as conn:
        await conn.execute(insert(AuditLog).values(**_audit_row(CLAIM_EVENT, review_id, 2, before.ticket_id, NOW, {})))
    with pytest.raises(IntegrityError, match="ux_audit_idem"):
        await SqlRiskReviewStore(rw).claim(_claim(review_id, L1, 1))
    assert await _get(rw, review_id) == before


# ---- từ chối ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("own", ["requester", "requested_for"])
async def test_own_case_is_refused_by_every_query(rw: AsyncEngine, own: str) -> None:
    store = SqlRiskReviewStore(rw)
    user = REQUESTER if own == "requester" else L1_B
    review_id = await _open(rw, requested_for=FOR if own == "requester" else L1_B)
    assert review_id not in [r.review_id for r in await store.list_active(1000, viewer_id=user)]
    assert review_id in [r.review_id for r in await store.list_active(1000, viewer_id=L1)]
    assert await store.claim(_claim(review_id, user, 1, takeover=True)) == "self_review"
    async with rw.begin() as conn:  # dù dòng đã lỡ mang tên họ, `resolve` vẫn chặn trong WHERE
        await conn.execute(text("UPDATE risk_reviews SET status='claimed', claimed_by=:u, claimed_at=:a, version=2 "
                                "WHERE review_id=:r"), {"u": user, "a": NOW, "r": review_id})  # fmt: skip
    assert await store.resolve(_verify(review_id, user=user)) == "stale"
    row = await _get(rw, review_id)
    assert (row.status, row.verified_by) == ("claimed", None)
    assert await _audit(rw, row.ticket_id, CLAIM_EVENT) == []


async def test_closed_ticket_freezes_the_case(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _claimed(rw)
    ticket = (await _get(rw, review_id)).ticket_id
    await SqlTicketStore(rw).finalize_once(ticket, _final("S_ESCALATED"))
    before = await _get(rw, review_id)
    assert before.ticket_closed
    assert await store.claim(_claim(review_id, MANAGER, 2, takeover=True)) == "closed"
    assert await store.resolve(_verify(review_id)) == "stale"
    assert review_id not in await store.mark_overdue(DEADLINE, 1000)
    assert review_id not in [r.review_id for r in await store.list_active(1000, viewer_id=L1)]
    assert await _get(rw, review_id) == before


async def test_app_rw_cannot_delete_history(rw: AsyncEngine) -> None:
    review_id = await _open(rw)
    with pytest.raises(ProgrammingError) as err:
        async with rw.begin() as conn:
            await conn.execute(text("DELETE FROM risk_reviews WHERE review_id=:r"), {"r": review_id})
    assert isinstance(err.value.orig, psycopg.errors.InsufficientPrivilege)
    assert await SqlRiskReviewStore(rw).claim(_claim(999_999_999, L1, 1)) == "not_found"


# ---- resolve ---------------------------------------------------------------------------------------------------------


async def test_replay_accepts_only_the_recorded_event(rw: AsyncEngine) -> None:
    store, review_id, other = SqlRiskReviewStore(rw), await _claimed(rw), await _claimed(rw)
    req = _verify(review_id)
    changed = [
        replace(req, review_id=other, version=1), replace(req, version=1), replace(req, version=3),
        replace(req, dossier_hash="0" * 64), replace(req, verifier_id=L1_B), replace(req, at=NOW + timedelta(microseconds=1)),
        replace(req, bindings=GOOD[:1]), replace(req, bindings=(ReviewBinding(item_id="F1", target="S"), GOOD[1])),
    ]  # fmt: skip
    for forged in (r for r in changed if r.at == NOW and r.bindings == GOOD):  # trước khi ghi: khoá nào lệch cũng trượt
        assert await store.resolve(forged) == "stale", forged
    assert await store.resolve(req) == "applied"
    done = await _get(rw, review_id)
    assert (done.status, done.verified_by, done.verified_at, done.version, done.bindings) == ("verified", L1, NOW, 3, GOOD)
    assert [await store.resolve(r) for r in (req, replace(req, bindings=GOOD[::-1]))] == ["replayed", "replayed"]
    for forged in changed:
        assert await store.resolve(forged) == "stale", forged
    assert await _get(rw, review_id) == done
    assert (await _get(rw, other)).status == "claimed"


async def test_same_event_twice_at_once_is_applied_once(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _claimed(rw)
    results: list[ResolveOutcome] = await asyncio.gather(*(store.resolve(_verify(review_id)) for _ in range(2)))
    assert sorted(results) == ["applied", "replayed"]
    assert (await _get(rw, review_id)).version == 3


# ---- quá hạn ---------------------------------------------------------------------------------------------------------


async def test_overdue_releases_once_and_can_be_claimed_again(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _claimed(rw)
    assert review_id not in await store.mark_overdue(DEADLINE - timedelta(microseconds=1), 1000)
    assert review_id in await store.mark_overdue(DEADLINE, 1000)
    assert review_id not in await store.mark_overdue(DEADLINE + timedelta(hours=1), 1000)
    row = await _get(rw, review_id)
    assert (row.status, row.claimed_by, row.claimed_at, row.overdue_at, row.version) == ("open", None, None, DEADLINE, 3)
    assert await _audit(rw, row.ticket_id, OVERDUE_EVENT) == [{"review_id": review_id, "version": 3}]
    assert await store.resolve(_verify(review_id)) == "stale"
    assert await store.claim(_claim(review_id, L1_B, 3)) == "claimed"
    assert await store.resolve(_verify(review_id, version=4, user=L1_B)) == "applied"


async def test_verify_waiting_behind_an_overdue_release_is_stale(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _claimed(rw)
    async with rw.connect() as conn:
        await conn.execute(text("UPDATE risk_reviews SET status='open', claimed_by=NULL, claimed_at=NULL, overdue_at=:a, "
                                "version=version+1 WHERE review_id=:r"), {"a": DEADLINE, "r": review_id})  # fmt: skip
        late = asyncio.create_task(store.resolve(_verify(review_id)))
        await _until_blocked(rw, late)
        await conn.commit()
        assert await late == "stale"
    row = await _get(rw, review_id)
    assert (row.status, row.version, row.bindings) == ("open", 3, None)


async def test_overdue_scan_skips_a_locked_case(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _claimed(rw)
    async with rw.connect() as conn:
        await conn.execute(text("SELECT 1 FROM risk_reviews WHERE review_id=:r FOR UPDATE"), {"r": review_id})
        assert review_id not in await asyncio.wait_for(store.mark_overdue(DEADLINE, 1000), timeout=10)
        await conn.rollback()
    assert review_id in await store.mark_overdue(DEADLINE, 1000)


async def test_verify_and_overdue_at_once_one_wins(rw: AsyncEngine) -> None:
    store, review_id = SqlRiskReviewStore(rw), await _claimed(rw)
    outcome, released = await asyncio.gather(store.resolve(_verify(review_id)), store.mark_overdue(DEADLINE, 1000))
    row = await _get(rw, review_id)
    assert (outcome, review_id in released, row.status) in {("applied", False, "verified"), ("stale", True, "open")}
    assert row.version == 3
    assert len(await _audit(rw, row.ticket_id, OVERDUE_EVENT)) == int(review_id in released)


# ---- đồ thị node giả: chết giữa chừng, phục hồi ----------------------------------------------------------------------


class CrashingReviews(SqlRiskReviewStore):
    """Kho thật; process "chết" ngay sau lệnh ghi. `create`: transaction của `effects.once` chưa commit. `resolve`: đã commit."""

    async def create(self, new: NewReview, *, at: datetime) -> str:
        raise Crash(f"chết trước commit hồ sơ {await super().create(new, at=at)}")

    async def resolve(self, req: VerifyReview) -> ResolveOutcome:
        raise Crash(f"chết sau resolve, trước checkpoint: {await super().resolve(req)}")


async def _submit(rt: PgRuntime, ticket: str) -> RunResult:
    rt.scenario.plan(ticket, b12_assess=["review", "hitl"])
    return await rt.runner.submit(ticket, session_id=SESSION, redacted_request="x")


async def _review_of(rw: AsyncEngine, ticket: str) -> ReviewRow:
    """Hồ sơ DUY NHẤT của ticket."""
    async with rw.connect() as conn:
        ids: list[int] = list((await conn.execute(text("SELECT review_id FROM risk_reviews WHERE ticket_id=:t"), {"t": ticket})).scalars())
    [review_id] = ids
    return await _get(rw, review_id)


async def _claim_event(rw: AsyncEngine, ticket: str, clock: FakeClock) -> dict[str, Any]:
    """L1 nhận hồ sơ rồi dựng đúng sự kiện mà route `/verify` gửi."""
    row, now = await _review_of(rw, ticket), clock.now()
    assert await SqlRiskReviewStore(rw).claim(replace(_claim(row.review_id, L1, row.version), at=now)) == "claimed"
    row = await _review_of(rw, ticket)
    bindings = [ReviewBinding(item_id=i.id, target=row.case.targets[0]) for i in row.case.items if i.known]
    return {"kind": "review_verified", "review": verified_payload(row, bindings, L1, now), "at": now.isoformat()}


async def _deliver(rt: PgRuntime, ticket: str, event: dict[str, Any]) -> RunResult:
    return await deliver_event(rt.runner, ticket, S_ASSESSING, event, wait_node="risk_review_wait")


@pytest.mark.parametrize("committed", [False, True])
async def test_crash_while_opening_the_case_recovers_to_one_case(db: PgUrls, rw: AsyncEngine, committed: bool) -> None:
    ticket, clock = await _ticket(rw), FakeClock()

    def die(_: Any) -> None:
        raise Crash("chết sau commit hồ sơ, trước checkpoint")

    async with open_pg_runtime(db.role("app_rw"), clock=clock, risk_review=True) as rt:
        if committed:
            rt.scenario.on(ticket, "after_risk_review_create", die)
        else:
            rt.deps.risk_reviews = CrashingReviews(rt.engines.main)
        with pytest.raises(Crash):
            await _submit(rt, ticket)
    for table in ("risk_reviews", "side_effects"):
        assert await scalar(rw, f"SELECT count(*) FROM {table} WHERE ticket_id=:t", t=ticket) == int(committed)
    clock.advance(timedelta(minutes=3))
    async with open_pg_runtime(db.role("app_rw"), clock=clock, can_execute=False, risk_review=True) as rt:
        rt.scenario.plan(ticket, b12_assess=["review", "hitl"])
        assert await WorkerJobs(rt.runner, rt.deadlines, rt.turns).scan_stale_turns() >= 1
        snap = await rt.runner.snapshot(ticket)
    row = await _review_of(rw, ticket)
    assert (snap.values["status"], snap.next) == (S_ASSESSING, ("risk_review_wait",))
    assert (snap.values["risk_review_id"], row.status, row.version) == (str(row.review_id), "open", 1)
    assert await scalar(rw, "SELECT count(*) FROM side_effects WHERE ticket_id=:t AND kind='risk_review_create'", t=ticket) == 1


async def test_crash_after_resolve_replays_the_same_event(db: PgUrls, rw: AsyncEngine) -> None:
    """Hồ sơ đã `verified` mà checkpoint chưa ghi: chạy lại cùng sự kiện → `replayed` → xét lại một lần, không thực thi."""
    ticket, clock = await _ticket(rw), FakeClock()
    async with open_pg_runtime(db.role("app_rw"), clock=clock, risk_review=True) as rt:
        assert (await _submit(rt, ticket)).waiting_at == "risk_review_wait"
        event = await _claim_event(rw, ticket, clock)
        rt.deps.risk_reviews = CrashingReviews(rt.engines.main)
        with pytest.raises(Crash):
            await _deliver(rt, ticket, event)
    done = await _review_of(rw, ticket)
    assert (done.status, done.version) == ("verified", 3)
    clock.advance(timedelta(minutes=3))
    async with open_pg_runtime(db.role("app_rw"), clock=clock, can_execute=False, risk_review=True) as rt:
        rt.scenario.plan(ticket, b12_assess="hitl")
        assert await WorkerJobs(rt.runner, rt.deadlines, rt.turns).scan_stale_turns() >= 1
        snap = await rt.runner.snapshot(ticket)
        assert rt.executor.calls[ticket] == 0
    assert (snap.values["status"], snap.next) == (S_PENDING_APPROVAL, ("approval_wait",))
    assert await _review_of(rw, ticket) == done
    assert len(await _audit(rw, ticket, "review_verified")) == 1 and await _audit(rw, ticket, "review_stale") == []
    assert await scalar(rw, "SELECT count(*) FROM approvals WHERE ticket_id=:t AND status='pending'", t=ticket) == 1


async def test_overdue_then_late_verify_keeps_waiting(db: PgUrls, rw: AsyncEngine) -> None:
    """Worker thả người nhận; sự kiện dựng từ phiên bản cũ → `review_stale`, vẫn chờ. Nhận lại rồi xác minh → chờ duyệt."""
    ticket, clock = await _ticket(rw), FakeClock()
    async with open_pg_runtime(db.role("app_rw"), clock=clock, risk_review=True) as rt:
        await _submit(rt, ticket)
        old = await _claim_event(rw, ticket, clock)
        clock.advance(timedelta(hours=25))
        report = await WorkerJobs(rt.runner, rt.deadlines, rt.turns, risk_reviews=rt.deps.risk_reviews).scan_deadlines()
        assert report.review_overdue >= 1
        waiting = await rt.runner.snapshot(ticket)
        assert (waiting.values["status"], waiting.next) == (S_ASSESSING, ("risk_review_wait",))
        r = await _deliver(rt, ticket, {**old, "at": clock.now().isoformat()})
        assert (r.status, r.waiting_at) == (S_ASSESSING, "risk_review_wait")
        released = await _review_of(rw, ticket)
        assert (released.status, released.version, released.claimed_by) == ("open", 3, None)
        assert released.overdue_at is not None
        r = await _deliver(rt, ticket, await _claim_event(rw, ticket, clock))
        assert (r.status, r.waiting_at) == (S_PENDING_APPROVAL, "approval_wait")
        assert rt.executor.calls[ticket] == 0
    assert (await _review_of(rw, ticket)).status == "verified"
    assert [len(await _audit(rw, ticket, e)) for e in ("review_stale", "review_verified", OVERDUE_EVENT)] == [1, 1, 1]


# ---- B12 THẬT trên kho thật (R4b) --------------------------------------------------------------------------------------


async def test_real_b12_opens_one_case_then_trusts_only_the_stored_row(db: PgUrls, rw: AsyncEngine) -> None:
    """Chạy lại cùng lượt → một hồ sơ. Chưa xác minh → chờ tiếp. Xác minh xong mà vẫn không luật → chờ thủ công, không phiếu."""
    ticket, clock = await _ticket(rw), FakeClock(NOW)
    state = _state(ticket_id=ticket, intended_action=_action(owner=False))  # máy của người khác: không luật nào khớp
    async with open_pg_runtime(db.role("app_rw"), clock=clock, risk_review=True) as rt:
        node = b12_assess.make(rt.deps)
        with _run(rw, await _turn(rw, ticket)):
            first, again = await node(state), await node(state)
        row = await _review_of(rw, ticket)
        assert first["next"] == "risk_review_wait" and first["risk_review_id"] == again["risk_review_id"] == str(row.review_id)
        assert (row.reason, row.calls, row.policy_version, row.requested_for) == ("MISSING_CONTEXT", 0, policy_version(), "nv001")
        state |= first
        with _run(rw, await _turn(rw, ticket)):
            assert (await node(state))["next"] == "risk_review_wait"  # bảng còn `open`
        store = SqlRiskReviewStore(rw)
        assert await store.claim(_claim(row.review_id, L1, 1)) == "claimed"
        bindings = tuple(ReviewBinding(item_id=i.id, target=row.case.targets[0]) for i in row.case.items)
        assert await store.resolve(replace(_verify(row.review_id), dossier_hash=row.dossier_hash, bindings=bindings)) == "applied"
        with _run(rw, await _turn(rw, ticket)):
            out = await node(state)
    assert out["next"] == "risk_review_wait" and out.get("exit_code") is None
    assert (await _get(rw,row.review_id)).status == "verified"
    pending = await _get(rw,int(out["risk_review_id"]))
    assert pending.status == "open" and pending.reason == "MISSING_CONTEXT"
    assert not pending.case.items[0].known
    assert await scalar(rw, "SELECT count(*) FROM approvals WHERE ticket_id=:t", t=ticket) == 0


# ---- ticket cha / con ------------------------------------------------------------------------------------------------


async def test_child_waiting_for_review_wakes_the_parent(db: PgUrls, rw: AsyncEngine) -> None:
    parent = await _ticket(rw)
    child = f"{parent}-1"
    await create_ticket(rw, child)
    async with open_pg_runtime(db.role("app_rw"), clock=FakeClock(), risk_review=True) as rt:
        rt.scenario.plan(parent, b03_classify="split", parent_wait="wait").plan(child, b12_assess="review")
        await rt.runner.submit(parent, session_id=SESSION, redacted_request="x")
        r = await rt.runner.submit(child, session_id=SESSION, redacted_request="x", parent_ticket_id=parent)
        snap = await rt.runner.snapshot(parent)
    assert (r.status, r.waiting_at) == (S_ASSESSING, "risk_review_wait")
    assert (snap.values["status"], snap.next) == (S_CLASSIFYING, ("parent_wait",))
    assert len(await _audit(rw, parent, "parent_woken")) == 1


async def test_parent_queries_treat_an_open_review_as_stopped(rw: AsyncEngine) -> None:
    """`children_view`, `parents_to_wake`, `children_status`: con có hồ sơ mở và không còn lượt chạy = đã dừng."""
    store, deadlines, parent = SqlTicketStore(rw), SqlDeadlineStore(rw), await _parent(rw)
    c1, c2 = await _children(rw, parent, 2)
    review_id = await _open(rw, c1)
    await _notice(rw, c2, "B11", "answer")
    assert [v.awaiting_review for v in await store.children_view(parent, [c1, c2])] == [False, False]  # c1 còn lượt mở
    assert parent not in await deadlines.parents_to_wake(1000)
    await _close_turns(rw, c1)
    assert [v.awaiting_review for v in await store.children_view(parent, [c1, c2])] == [True, False]
    assert parent in await deadlines.parents_to_wake(1000)
    assert {r.child_id: r.pending_review for r in await store.children_status(parent)} == {c1: True, c2: False}
    reviews = SqlRiskReviewStore(rw)
    assert await reviews.claim(_claim(review_id, L1, 1)) == "claimed"
    assert parent in await deadlines.parents_to_wake(1000)  # đang có người nhận vẫn là đang chờ
    assert await reviews.resolve(_verify(review_id)) == "applied"
    assert parent not in await deadlines.parents_to_wake(1000)  # c1 chạy tiếp, chưa dừng ở đâu


async def test_orphan_scan_leaves_a_child_under_review_alone(rw: AsyncEngine) -> None:
    """Cha đã kết thúc: con còn hồ sơ mở thì không giao `timeout`; xác minh xong thì quay về luật thường."""
    parent = await _parent(rw)
    [child] = await _children(rw, parent, 1)
    await _notice(rw, child, "B11", "answer")
    review_id = await _open(rw, child)
    await SqlTicketStore(rw).finalize_once(parent, _final("S_ESCALATED", parent=True))

    async def orphans() -> list[OrphanChild]:
        later = datetime.now(UTC) + timedelta(hours=25)
        found = await SqlDeadlineStore(rw).orphan_children(later, 1000, clarify_hours=24, confirm_hours=48)
        return [o for o in found if o.ticket_id == child]

    assert await orphans() == []
    reviews = SqlRiskReviewStore(rw)
    assert await reviews.claim(_claim(review_id, L1, 1)) == "claimed"
    assert await orphans() == []
    assert await reviews.resolve(_verify(review_id)) == "applied"
    assert await orphans() == [OrphanChild(child, "answer")]


async def test_manual_projection(rw: AsyncEngine) -> None:
    ticket = await _ticket(rw)
    async with rw.begin() as conn:
        await conn.execute(insert(AuditLog).values(
            ticket_id=ticket, step="B14", event="review_requested",
            detail={"review_id": None, "manual": {"reason": "POLICY_GAP", "note": "hidden"}},
        ))
    store = SqlRiskReviewStore(rw)
    assert (ticket, REQUESTER, "POLICY_GAP") in await store.manual_candidates(50, viewer_id=L1)
    assert all(t != ticket for t, _, _ in await store.manual_candidates(50, viewer_id=REQUESTER))


async def test_manual_candidate_from_real_b12_guard(db: PgUrls, rw: AsyncEngine) -> None:
    from app.audit.writer import AuditWriter
    from app.graph.context import bind_run
    from app.guard.privacy import NotRedactingGuard

    ticket = await _ticket(rw)
    state = _state(ticket_id=ticket, intended_action=_action(owner=False))
    async with open_pg_runtime(db.role("app_rw"), clock=FakeClock(NOW), risk_review=True) as rt:
        rt.deps.privacy = NotRedactingGuard()
        with _run(rw, await _turn(rw, ticket)) as run, bind_run(replace(run, audit=AuditWriter(rw))):
            out = await b12_assess.make(rt.deps)(state)
    assert out["risk_review_id"] is None
    assert (ticket, REQUESTER) in [(t, r) for t, r, _ in await SqlRiskReviewStore(rw).manual_candidates(50, viewer_id=L1)]
