"""L1 xác minh dữ kiện cho M5 (D-104, R2) — quyền `risk:review` (L1, Trưởng IT dự phòng). Xác minh KHÔNG phải duyệt: không route nào ở đây
ghi `approvals`, chọn tuyến hay thực thi. `ENABLE_RISK_REVIEW=false` (mặc định) → mọi route 404.

- `GET /api/risk-reviews?limit=` → hồ sơ đang mở, hạn gần nhất trước. Mỗi dòng kèm phiên bản, mã băm, nguồn và tình trạng từng mục
  (`known` | `unknown` | `expired`), tài nguyên được gắn. Không có câu người dùng hay chữ ghi chú. Hồ sơ của chính người xem (gửi hoặc
  được yêu cầu hộ) KHÔNG hiện. Tài khoản kiểm lại trong AD như hai route dưới: hết hợp lệ hoặc đổi vai trò → 403, AD lỗi → 503.
- `POST /api/risk-reviews/{id}/claim` thân `{version}` → 200. Bấm lại khi chính mình đang giữ → 200, không đổi gì.
- `POST /api/risk-reviews/{id}/verify` thân `{version, dossier_hash, bindings: [{item_id, target}]}` → 202: chạy tiếp đồ thị, backend xét
  lại từ đầu. Trường khác trong thân → 422.

Thứ tự kiểm: 401 → 403 (`require`) → 404 → 403 + `permission_denied` (người gửi, người được yêu cầu hộ, tài khoản không còn hợp lệ trong
AD) → 409 `review_closed` (kèm đúng một dòng `late_event`) → 422 thân → 409 khác: `already_claimed`, `not_claimed`, `review_changed`
(phiên bản, mã băm hoặc hạn dùng đã đổi → tải lại rồi làm lại). Người xác minh CHỈ lấy từ token.
"""

import logging
import re
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.dashboard import ErrorDetail, InvalidRequestBody
from app.api.desk import Desk, get_desk, parse_body
from app.api.errors import InvalidRequest
from app.auth.authz import can_review_risk, can_take_over_review
from app.auth.deps import deny, get_auth, require
from app.auth.models import Principal
from app.auth.ports import IdentityUnavailable
from app.domain.action import Action
from app.domain.approval import ApproverRole, invalid_reason
from app.domain.risk_review import (
    ACTIVE_REVIEW_STATUSES,
    HANDOFF_STATUS,
    ClaimOutcome,
    ClaimReview,
    ItemState,
    ReviewBinding,
    ReviewRow,
    check_bindings,
    verified_payload,
)
from app.domain.states import S_ASSESSING
from app.graph.late_event import record_late, start_event

log = logging.getLogger(__name__)
router = APIRouter()

LIST_LIMIT_DEFAULT = 50
LIST_LIMIT_MAX = 100
WAIT_NODE = "risk_review_wait"
_PK = re.compile(r"[0-9]{1,18}")
_PERM = "risk:review"


class RiskReviewStore(Protocol):
    async def manual_candidates(self, limit: int, *, viewer_id: str) -> list[tuple[str, str, str]]: ...

    async def list_active(self, limit: int, *, viewer_id: str) -> list[ReviewRow]: ...

    async def get(self, review_id: int) -> ReviewRow | None: ...

    async def claim(self, req: ClaimReview) -> ClaimOutcome: ...


def get_reviews(request: Request) -> RiskReviewStore:
    settings = getattr(request.app.state, "settings", None)
    if settings is None or not settings.enable_risk_review:
        raise HTTPException(404, "not_found")
    store: RiskReviewStore | None = getattr(request.app.state, "risk_reviews", None)
    if store is None:
        raise HTTPException(503, "risk_reviews_unavailable")
    return store


class RiskReviewItemOut(BaseModel):
    id: str
    kind: Literal["fact", "note"]
    source: Literal["backend", "l1"]
    state: ItemState
    expires_at: datetime | None


class RiskReviewOut(BaseModel):
    review_id: int
    ticket_id: str
    status: Literal["open", "claimed", "verified"]
    handoff_status: Literal["REVIEW_REQUIRED"]
    reason: str
    version: int
    dossier_version: int
    dossier_hash: str
    policy_version: str | None
    targets: list[str]
    items: list[RiskReviewItemOut]
    calls: int
    votes_approval: int | None
    votes_escalate_l2: int | None
    suggested_route: Literal["APPROVAL", "ESCALATE_L2"] | None  # gợi ý, không quyết định
    no_assignee: bool
    deadline: datetime
    overdue: bool
    claimed_at: datetime | None
    created_at: datetime
    can_claim: bool
    can_verify: bool


class ManualReview(BaseModel):
    ticket_id: str
    reason: Literal["POLICY_GAP", "MISSING_CONTEXT", "INVALID_DATA"] | None


class RiskReviewPage(BaseModel):
    manual: list[ManualReview]
    items: list[RiskReviewOut]
    has_more: bool


class RiskReviewClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)


class RiskReviewVerifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    dossier_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    bindings: list[ReviewBinding] = Field(min_length=1, max_length=50)


class RiskReviewAccepted(BaseModel):
    review_id: int
    ticket_id: str
    status: Literal["accepted"] = "accepted"


ERRORS: dict[int | str, dict[str, Any]] = {code: {"model": ErrorDetail} for code in (401, 403, 404, 409, 503)}
ERRORS[422] = {"model": InvalidRequestBody}


def _body(model: type[BaseModel]) -> dict[str, Any]:
    # parse_body preserves the authorization and closed-review checks before validation.
    schema = model.model_json_schema()
    if model is RiskReviewVerifyIn:
        schema["properties"]["bindings"]["items"] = schema.pop("$defs")["ReviewBinding"]
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


def _view(row: ReviewRow, p: Principal, now: datetime) -> RiskReviewOut:
    allowed = can_review_risk(p, requester_id=row.requester_id, requested_for=row.requested_for)
    mine = row.claimed_by == p.user_id
    free = row.claimed_by is None or (not mine and can_take_over_review(p))
    return RiskReviewOut.model_validate({
        **{name: getattr(row, name) for name in RiskReviewOut.model_fields if hasattr(row, name)},
        "handoff_status": HANDOFF_STATUS,
        "targets": list(row.case.targets),
        "items": [
            {"id": i.id, "kind": i.kind, "source": i.source, "state": i.state(now), "expires_at": i.expires_at} for i in row.case.items
        ],
        "overdue": row.overdue_at is not None or row.deadline <= now,
        "can_claim": allowed and free and row.status in ACTIVE_REVIEW_STATUSES,
        "can_verify": allowed and mine and row.status == "claimed" and any(i.state(now) == "known" for i in row.case.items),
    })  # fmt: skip


async def _account_problem(request: Request, p: Principal) -> str | None:
    """Tài khoản còn hợp lệ trong AD với ĐÚNG vai trò ghi trong token không. Chặt hơn route duyệt (nhận l1 hoặc manager): quyền nhận đè
    lấy từ vai trò của token, nên Trưởng IT đã bị hạ xuống L1 phải đăng nhập lại chứ không dùng tiếp token cũ. AD lỗi → 503."""
    role: ApproverRole = "manager" if p.role == "manager" else "l1"
    try:
        ad = await get_auth(request).idp.get_user(p.user_id)
    except IdentityUnavailable:
        log.warning("xác minh dữ kiện: AD không trả lời khi kiểm người xác minh — 503")
        raise HTTPException(503, "identity_unavailable") from None
    return invalid_reason(ad, role)


async def _load(request: Request, p: Principal, store: RiskReviewStore, review_id: str) -> ReviewRow:
    row = await store.get(int(review_id)) if _PK.fullmatch(review_id) else None
    if row is None:
        raise HTTPException(404, "not_found")
    if not can_review_risk(p, requester_id=row.requester_id, requested_for=row.requested_for):
        await deny(request, p, _PERM, review_id=row.review_id)
        raise HTTPException(403, "forbidden")
    if (problem := await _account_problem(request, p)) is not None:
        await deny(request, p, _PERM, review_id=row.review_id, reason=f"reviewer_{problem}")
        raise HTTPException(403, "forbidden")
    return row


async def _closed(desk: Desk, row: ReviewRow, p: Principal, kind: str) -> HTTPException:
    snap = await desk.runner.snapshot(row.ticket_id)
    actual = snap.values.get("status") if snap.values else await desk.runner.final_state(row.ticket_id)
    await record_late(
        desk.runner, row.ticket_id, expected_status=S_ASSESSING, actual_status=actual, event_kind=kind, source="user",
        extra={"review_id": row.review_id, "clicked_by": p.user_id, "reason": "review_closed"},
    )  # fmt: skip
    return HTTPException(409, "review_closed")


def _is_closed(row: ReviewRow) -> bool:
    return row.ticket_closed or row.status not in ACTIVE_REVIEW_STATUSES


@router.get("/api/risk-reviews", response_model=RiskReviewPage, responses=ERRORS)
async def list_risk_reviews(
    p: Annotated[Principal, Depends(require(_PERM))],
    store: Annotated[RiskReviewStore, Depends(get_reviews)],
    request: Request,
    limit: Annotated[int, Query(ge=1, le=LIST_LIMIT_MAX)] = LIST_LIMIT_DEFAULT,
) -> RiskReviewPage:
    if (problem := await _account_problem(request, p)) is not None:
        await deny(request, p, _PERM, reason=f"reviewer_{problem}")
        raise HTTPException(403, "forbidden")
    rows = await store.list_active(limit + 1, viewer_id=p.user_id)
    manual: dict[str, ManualReview] = {}
    # Ticket has no requested_for. Require the current waiting checkpoint as well as audit.
    for ticket, requester, reason in await store.manual_candidates(limit, viewer_id=p.user_id):
        if ticket in manual:
            continue
        snap = await get_desk(request).runner.snapshot(ticket)
        values = snap.values
        if not values or snap.next[:1] != (WAIT_NODE,) or values.get("status") != S_ASSESSING:
            continue
        action = values.get("intended_action")
        if isinstance(action, Action):
            action = action.model_dump()
        affected = action.get("requested_for") if isinstance(action, dict) else None
        if values.get("risk_review_id", "missing") is not None or not isinstance(affected, str) or not affected:
            continue
        if can_review_risk(p, requester_id=requester, requested_for=affected):
            manual[ticket] = ManualReview.model_validate({
                "ticket_id": ticket, "reason": reason if reason in ("POLICY_GAP", "MISSING_CONTEXT", "INVALID_DATA") else None,
            })
    now = get_auth(request).clock.now()
    return RiskReviewPage(items=[_view(r, p, now) for r in rows[:limit]], manual=list(manual.values()), has_more=len(rows) > limit)


@router.post("/api/risk-reviews/{review_id}/claim", response_model=RiskReviewOut, responses=ERRORS, openapi_extra=_body(RiskReviewClaimIn))
async def claim_risk_review(
    review_id: str,
    p: Annotated[Principal, Depends(require(_PERM))],
    store: Annotated[RiskReviewStore, Depends(get_reviews)],
    desk: Annotated[Desk, Depends(get_desk)],
    request: Request,
) -> RiskReviewOut:
    row = await _load(request, p, store, review_id)
    if _is_closed(row):
        raise await _closed(desk, row, p, "claim")
    body = await parse_body(request, RiskReviewClaimIn)
    now = desk.clock.now()
    outcome = await store.claim(ClaimReview(row.review_id, p.user_id, can_take_over_review(p), body.version, now))
    if outcome == "closed":
        raise await _closed(desk, row, p, "claim")
    if outcome == "self_review":
        await deny(request, p, _PERM, review_id=row.review_id)
        raise HTTPException(403, "forbidden")
    if outcome == "taken":
        raise HTTPException(409, "already_claimed")
    if outcome == "stale":
        raise HTTPException(409, "review_changed")
    fresh = await store.get(row.review_id)
    if outcome == "not_found" or fresh is None:
        raise HTTPException(404, "not_found")
    return _view(fresh, p, now)


@router.post("/api/risk-reviews/{review_id}/verify", response_model=RiskReviewAccepted, responses=ERRORS, status_code=202, openapi_extra=_body(RiskReviewVerifyIn))
async def verify_risk_review(
    review_id: str,
    p: Annotated[Principal, Depends(require(_PERM))],
    store: Annotated[RiskReviewStore, Depends(get_reviews)],
    desk: Annotated[Desk, Depends(get_desk)],
    request: Request,
) -> RiskReviewAccepted:
    row = await _load(request, p, store, review_id)
    if _is_closed(row):
        raise await _closed(desk, row, p, "review_verified")
    body = await parse_body(request, RiskReviewVerifyIn)
    now = desk.clock.now()
    if row.claimed_by != p.user_id:
        raise HTTPException(409, "not_claimed" if row.claimed_by is None else "already_claimed")
    if body.version != row.version or body.dossier_hash != row.dossier_hash:
        raise HTTPException(409, "review_changed")
    checked = check_bindings(row.case, body.bindings, now)
    if checked == "stale":
        raise HTTPException(409, "review_changed")
    if checked == "invalid":
        raise InvalidRequest(["bindings"])
    event = {"kind": "review_verified", "review": verified_payload(row, body.bindings, p.user_id, now), "at": now.isoformat()}
    # Route KHÔNG ghi hồ sơ: node `risk_review_wait` ghi có điều kiện khi đồ thị chạy (khuôn route duyệt).
    await start_event(
        desk.runner, row.ticket_id, S_ASSESSING, event, spawn=desk.background.spawn, session_id=p.session_id,
        late_extra={"review_id": row.review_id, "clicked_by": p.user_id, "reason": "review_closed"}, wait_node=WAIT_NODE,
    )  # fmt: skip
    return RiskReviewAccepted(review_id=row.review_id, ticket_id=row.ticket_id)
