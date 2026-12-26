"""`risk_reviews` giả in-memory (D-104 R2) — cùng hợp đồng với `app/db/risk_reviews.SqlRiskReviewStore`. Dùng lại CHÍNH `claim_miss`,
`is_replay` của bản SQL; điều kiện trong `WHERE` chép lại ở `_may_review` (bản SQL kiểm ở `tests/integration/test_risk_review_pg.py`).

`users`: bảng `users` giả — `no_assignee` = không còn ai khác người gửi / người được yêu cầu hộ có vai trò xác minh."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from app.core.hashing import hash_action
from app.db.risk_reviews import (
    CLAIM_EVENT,
    OVERDUE_EVENT,
    _audit_row,
    claim_miss,
    is_replay,
)
from app.domain.risk_review import (
    ACTIVE_REVIEW_STATUSES,
    REVIEWER_ROLES,
    ClaimOutcome,
    ClaimReview,
    NewReview,
    ResolveOutcome,
    ReviewBinding,
    ReviewRow,
    VerifyReview,
    dump_bindings,
)


class MemoryRiskReviews:
    def __init__(self, tickets: Any, audit: Any, users: Mapping[str, Any]) -> None:
        self._tickets = tickets  # MemoryTickets
        self._audit = audit  # MemoryAudit
        self._users = users
        self.rows: dict[int, ReviewRow] = {}

    # ---- đọc ---------------------------------------------------------------------------------------------------------------

    def _live(self, row: ReviewRow) -> ReviewRow:
        """Như JOIN tickets: người gửi và "ticket đã kết thúc" đọc lúc dùng."""
        ticket = self._tickets.rows[row.ticket_id]
        return replace(row, requester_id=ticket["requester_id"], ticket_closed=ticket["final"] is not None)

    async def get(self, review_id: int) -> ReviewRow | None:
        row = self.rows.get(review_id)
        return None if row is None else self._live(row)

    def _open_rows(self) -> list[ReviewRow]:
        rows = [r for r in map(self._live, self.rows.values()) if r.status in ACTIVE_REVIEW_STATUSES and not r.ticket_closed]
        return sorted(rows, key=lambda r: (r.deadline, r.review_id))

    async def manual_candidates(self, limit: int, *, viewer_id: str) -> list[tuple[str, str, str]]:
        return []

    async def list_active(self, limit: int, *, viewer_id: str) -> list[ReviewRow]:
        return [r for r in self._open_rows() if self._may_review(r, viewer_id)][:limit]

    def of(self, ticket_id: str) -> list[ReviewRow]:
        return [self._live(r) for r in self.rows.values() if r.ticket_id == ticket_id]

    def active(self, ticket_id: str) -> bool:
        return any(r.ticket_id == ticket_id and r.status in ACTIVE_REVIEW_STATUSES for r in self.rows.values())

    # ---- ghi ---------------------------------------------------------------------------------------------------------------

    async def create(self, new: NewReview, *, at: datetime) -> str:
        if self.active(new.ticket_id):
            raise ValueError("UNIQUE ux_risk_reviews_one_active")  # như Postgres
        requester = self._tickets.rows[new.ticket_id]["requester_id"]
        assignees = [u for u in self._users.values() if u.role in REVIEWER_ROLES and u.employment_status == "active"
                     and u.user_id not in (requester, new.requested_for)]  # fmt: skip
        review_id = len(self.rows) + 1
        self.rows[review_id] = ReviewRow(
            review_id=review_id, ticket_id=new.ticket_id, requester_id=requester, requested_for=new.requested_for, status="open",
            version=1, dossier_version=len(self.of(new.ticket_id)) + 1, dossier_hash=hash_action(new.case),
            policy_version=new.policy_version, reason=new.reason, case=new.case, calls=new.calls, votes_approval=new.votes_approval,
            votes_escalate_l2=new.votes_escalate_l2, suggested_route=new.suggested_route, no_assignee=not assignees,
            deadline=new.deadline, overdue_at=None, claimed_by=None, claimed_at=None, verified_by=None, verified_at=None,
            bindings=None, created_at=at,
        )  # fmt: skip
        return str(review_id)

    def _may_review(self, row: ReviewRow, user_id: str) -> bool:
        return not row.ticket_closed and user_id not in (row.requester_id, row.requested_for)

    async def claim(self, req: ClaimReview) -> ClaimOutcome:
        row = await self.get(req.review_id)
        if row is not None:
            free = row.claimed_by is None or (req.takeover and row.claimed_by != req.user_id)
            if row.version == req.version and row.status in ACTIVE_REVIEW_STATUSES and free and self._may_review(row, req.user_id):
                self.rows[row.review_id] = replace(
                    row, status="claimed", claimed_by=req.user_id, claimed_at=req.at, no_assignee=False, version=row.version + 1,
                )
                await self._audit.record(_audit_row(CLAIM_EVENT, row.review_id, row.version + 1, row.ticket_id, req.at,
                                                    {"claimed_by": req.user_id, "takeover": row.claimed_by is not None}))  # fmt: skip
                return "claimed"
        return claim_miss(row, req)

    async def resolve(self, req: VerifyReview) -> ResolveOutcome:
        row = await self.get(req.review_id)
        if (row is not None and row.version == req.version and row.dossier_hash == req.dossier_hash and row.status == "claimed"
                and row.claimed_by == req.verifier_id and self._may_review(row, req.verifier_id)):  # fmt: skip
            self.rows[row.review_id] = replace(
                row, status="verified", verified_by=req.verifier_id, verified_at=req.at, version=row.version + 1,
                bindings=tuple(ReviewBinding.model_validate(b) for b in dump_bindings(req.bindings)),
            )
            return "applied"
        return "replayed" if is_replay(row, req) else "stale"

    async def mark_overdue(self, now: datetime, limit: int) -> list[int]:
        due = [r for r in self._open_rows() if r.overdue_at is None and r.deadline <= now][:limit]
        for r in due:
            self.rows[r.review_id] = replace(r, status="open", claimed_by=None, claimed_at=None, overdue_at=now, version=r.version + 1)
            await self._audit.record(_audit_row(OVERDUE_EVENT, r.review_id, r.version + 1, r.ticket_id, now, {}))
        return [r.review_id for r in due]
