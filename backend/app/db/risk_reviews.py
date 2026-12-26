"""Repository `risk_reviews` — hồ sơ chờ L1 xác minh dữ kiện (D-104, R2; migration 0019).

- `create`: gọi QUA `effects.once("risk_review_create")` → dùng transaction của dòng `side_effects` (`current_tx()`), chạy lại node không
  mở hồ sơ thứ hai. Hồ sơ thứ hai khi còn hồ sơ mở → `ux_risk_reviews_one_active` chặn.
- `claim`, `resolve`, `mark_overdue`: mỗi lệnh MỘT `UPDATE … WHERE` có điều kiện, `version` tăng một. Đua nhau: một thắng, còn lại nhận
  `stale`/`taken`. Người gửi và người được yêu cầu hộ bị loại NGAY trong WHERE, không chỉ ở route.
- `resolve` không ghi audit: node `risk_review_wait` ghi qua `goto` (khuôn `approvals.close`). Gửi lại đúng sự kiện đã ghi → `replayed`.
- `mark_overdue`: ghi `overdue_at` và thả người đang nhận. Không đóng hồ sơ, không chạm trạng thái ticket (R2-a).
"""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import ColumnElement, Table, exists, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.audit.writer import check_audit_row
from app.core.hashing import hash_action, sha256_key
from app.db.models import AuditLog, RiskReview, Ticket, User
from app.db.runtime import current_tx
from app.domain.risk_review import (
    ACTIVE_REVIEW_STATUSES,
    REVIEWER_ROLES,
    ClaimOutcome,
    ClaimReview,
    NewReview,
    ResolveOutcome,
    ReviewBinding,
    ReviewCase,
    ReviewRow,
    VerifyReview,
    dump_bindings,
)

_REV: Table = RiskReview.__table__  # type: ignore[assignment]
_TICKETS: Table = Ticket.__table__  # type: ignore[assignment]
_USERS: Table = User.__table__  # type: ignore[assignment]
_AUDIT: Table = AuditLog.__table__  # type: ignore[assignment]

REVIEW_STEP = "L1"  # bước của người xác minh — không phải node của graph (khuôn `FLOW_STEP` của escalations)
CLAIM_EVENT = "risk_review_claimed"
OVERDUE_EVENT = "risk_review_overdue"

_TIMES = ("deadline", "overdue_at", "claimed_at", "verified_at", "created_at")


def _row(r: Mapping[Any, Any]) -> ReviewRow:
    data = {k: v for k, v in r.items() if k not in ("dossier", "bindings", "final_state")}
    for key in _TIMES:
        data[key] = None if data[key] is None else data[key].astimezone(UTC)
    bound = r["bindings"]
    return ReviewRow(
        **data,
        case=ReviewCase.model_validate_json(json.dumps(r["dossier"])),
        bindings=None if bound is None else tuple(ReviewBinding.model_validate(b) for b in bound),
        ticket_closed=r["final_state"] is not None,
    )


def _audit_row(event: str, review_id: int, version: int, ticket_id: str, at: datetime, detail: Mapping[str, Any]) -> dict[str, Any]:
    """`detail` chỉ mã, phiên bản, người làm."""
    row = {
        "ticket_id": ticket_id, "created_at": at, "step": REVIEW_STEP, "event": event,
        "idempotency_key": sha256_key(event, review_id, version),
        "detail": {"review_id": review_id, "version": version, **detail},
    }  # fmt: skip
    check_audit_row(row)
    return row


def _active() -> ColumnElement[bool]:
    return _REV.c.status.in_(ACTIVE_REVIEW_STATUSES)


def _may_review(user_id: str) -> tuple[ColumnElement[bool], ...]:
    """Ghép `tickets`, ticket còn mở, và người làm không phải người gửi / người được yêu cầu hộ."""
    return (
        _TICKETS.c.ticket_id == _REV.c.ticket_id,
        _TICKETS.c.final_state.is_(None),
        _TICKETS.c.requester_id != user_id,
        _REV.c.requested_for != user_id,
    )


_SELECT = select(
    *(c for c in _REV.c), _TICKETS.c.requester_id, _TICKETS.c.final_state
).join(_TICKETS, _TICKETS.c.ticket_id == _REV.c.ticket_id)  # fmt: skip


class SqlRiskReviewStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create(self, new: NewReview, *, at: datetime) -> str:
        requester = select(_TICKETS.c.requester_id).where(_TICKETS.c.ticket_id == new.ticket_id).scalar_subquery()
        has_assignee = exists().where(
            _USERS.c.role.in_(REVIEWER_ROLES),
            _USERS.c.employment_status == "active",
            _USERS.c.user_id != new.requested_for,
            _USERS.c.user_id != requester,
        )
        next_dossier = (
            select(func.coalesce(func.max(_REV.c.dossier_version), literal(0)) + 1)
            .where(_REV.c.ticket_id == new.ticket_id)
            .scalar_subquery()
        )
        stmt = (
            _REV.insert()
            .values(
                ticket_id=new.ticket_id, requested_for=new.requested_for, dossier_version=next_dossier,
                dossier_hash=hash_action(new.case), dossier=new.case.model_dump(mode="json"),
                policy_version=new.policy_version, reason=new.reason, calls=new.calls, votes_approval=new.votes_approval,
                votes_escalate_l2=new.votes_escalate_l2, suggested_route=new.suggested_route,
                no_assignee=~has_assignee, deadline=new.deadline, created_at=at,
            )
            .returning(_REV.c.review_id)
        )  # fmt: skip

        async def run(conn: AsyncConnection) -> str:
            return str((await conn.execute(stmt)).scalar_one())

        conn = current_tx()
        if conn is not None:
            return await run(conn)
        async with self._engine.begin() as own:
            return await run(own)

    async def get(self, review_id: int) -> ReviewRow | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(_SELECT.where(_REV.c.review_id == review_id))).first()
        return None if row is None else _row(row._mapping)

    async def manual_candidates(self, limit: int, *, viewer_id: str) -> list[tuple[str, str, str]]:
        a, t = _AUDIT.c, _TICKETS.c
        query = (
            select(t.ticket_id, t.requester_id, a.detail["manual"]["reason"].as_string())
            .select_from(_TICKETS.join(_AUDIT, t.ticket_id == a.ticket_id))
            .where(t.final_state.is_(None), t.requester_id != viewer_id, a.step == "B14",
                   a.event == "review_requested", a.detail["review_id"].as_string().is_(None),
                   a.detail["manual"].as_string().is_not(None))
            .order_by(a.log_id.desc()).limit(limit)
        )
        async with self._engine.connect() as conn:
            return [(ticket, requester, reason or "") for ticket, requester, reason in await conn.execute(query)]

    async def list_active(self, limit: int, *, viewer_id: str) -> list[ReviewRow]:
        """Hồ sơ đang mở mà `viewer_id` được xác minh, hạn gần nhất trước. Ca của chính họ (gửi hoặc được yêu cầu hộ) bị loại trong
        WHERE, trước `LIMIT` — cùng điều kiện với `claim`/`resolve`."""
        query = _SELECT.where(_active(), *_may_review(viewer_id)).order_by(_REV.c.deadline, _REV.c.review_id).limit(limit)
        async with self._engine.connect() as conn:
            return [_row(r._mapping) for r in (await conn.execute(query)).all()]

    async def claim(self, req: ClaimReview) -> ClaimOutcome:
        free: ColumnElement[bool] = _REV.c.claimed_by.is_(None)
        if req.takeover:
            free = or_(free, _REV.c.claimed_by != req.user_id)
        stmt = (
            _REV.update()
            .where(_REV.c.review_id == req.review_id, _REV.c.version == req.version, _active(), free, *_may_review(req.user_id))
            .values(status="claimed", claimed_by=req.user_id, claimed_at=req.at, no_assignee=False, version=_REV.c.version + 1)
            .returning(_REV.c.ticket_id, _REV.c.version)
        )
        # Người đang giữ ở ĐÚNG phiên bản này (khoá dòng tới hết transaction) — chỉ để audit ghi đúng "có nhận đè hay không".
        holder = select(_REV.c.claimed_by).where(_REV.c.review_id == req.review_id, _REV.c.version == req.version).with_for_update()
        async with self._engine.begin() as conn:
            held_by = (await conn.execute(holder)).scalar_one_or_none()
            row = (await conn.execute(stmt)).first()
            if row is not None:
                detail = {"claimed_by": req.user_id, "takeover": held_by is not None}
                await conn.execute(_AUDIT.insert().values(
                    **_audit_row(CLAIM_EVENT, req.review_id, row.version, row.ticket_id, req.at, detail)
                ))  # fmt: skip
                return "claimed"
        return claim_miss(await self.get(req.review_id), req)

    async def resolve(self, req: VerifyReview) -> ResolveOutcome:
        bound = dump_bindings(req.bindings)
        stmt = (
            _REV.update()
            .where(
                _REV.c.review_id == req.review_id, _REV.c.version == req.version, _REV.c.dossier_hash == req.dossier_hash,
                _REV.c.status == "claimed", _REV.c.claimed_by == req.verifier_id, *_may_review(req.verifier_id),
            )
            .values(status="verified", verified_by=req.verifier_id, verified_at=req.at, bindings=bound, version=_REV.c.version + 1)
            .returning(_REV.c.review_id)
        )  # fmt: skip
        async with self._engine.begin() as conn:
            if (await conn.execute(stmt)).first() is not None:
                return "applied"
        return "replayed" if is_replay(await self.get(req.review_id), req) else "stale"

    async def mark_overdue(self, now: datetime, limit: int) -> list[int]:
        due = (
            select(_REV.c.review_id)
            .join(_TICKETS, _TICKETS.c.ticket_id == _REV.c.ticket_id)
            .where(_active(), _REV.c.overdue_at.is_(None), _REV.c.deadline <= now, _TICKETS.c.final_state.is_(None))
            .order_by(_REV.c.deadline)
            .limit(limit)
            .with_for_update(of=_REV, skip_locked=True)
        )
        done: list[int] = []
        async with self._engine.begin() as conn:
            ids: list[int] = list((await conn.execute(due)).scalars().all())
            for review_id in ids:
                row = (await conn.execute(
                    _REV.update().where(_REV.c.review_id == review_id)
                    .values(status="open", claimed_by=None, claimed_at=None, overdue_at=now, version=_REV.c.version + 1)
                    .returning(_REV.c.ticket_id, _REV.c.version)
                )).one()  # fmt: skip
                await conn.execute(_AUDIT.insert().values(
                    **_audit_row(OVERDUE_EVENT, review_id, row.version, row.ticket_id, now, {})
                ))  # fmt: skip
                done.append(review_id)
        return done


def claim_miss(row: ReviewRow | None, req: ClaimReview) -> ClaimOutcome:
    """Vì sao `claim` không ăn. Chính người này đang giữ → coi như đã nhận (bấm hai lần)."""
    if row is None:
        return "not_found"
    if req.user_id in (row.requester_id, row.requested_for):
        return "self_review"
    if row.ticket_closed or row.status not in ACTIVE_REVIEW_STATUSES:
        return "closed"
    if row.claimed_by == req.user_id:
        return "claimed"
    return "taken" if row.claimed_by is not None and not req.takeover else "stale"


def is_replay(row: ReviewRow | None, req: VerifyReview) -> bool:
    """Đúng sự kiện đã ghi chạy lại (process chết sau `resolve`, trước checkpoint). So ĐỦ: hồ sơ, phiên bản ngay trước lần ghi, mã băm,
    người, thời điểm, và cặp mục → tài nguyên ở dạng lưu (không phụ thuộc thứ tự gửi). Lệch một thứ → không phải replay."""
    return (
        row is not None
        and row.status == "verified"
        and row.review_id == req.review_id
        and row.version == req.version + 1
        and row.dossier_hash == req.dossier_hash
        and row.verified_by == req.verifier_id
        and row.verified_at == req.at
        and row.bindings is not None
        and dump_bindings(row.bindings) == dump_bindings(req.bindings)
    )
