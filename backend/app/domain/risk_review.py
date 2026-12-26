"""Hồ sơ chờ L1 xác minh dữ kiện (M5 rework R2, D-104 — `docs/spec/build/M5-rework-R0-20261225.md`). Thuần: không DB, không LLM.

- Hồ sơ chỉ giữ MÃ mục, loại, nguồn, tên tài nguyên và hạn dùng. Không có chỗ cho câu người dùng, chữ ghi chú hay phản hồi model.
- L1 chỉ gửi cặp mục → tài nguyên. Không có trường nào mang tuyến xử lý hay quyết định duyệt (`extra="forbid"`).
- Mục chưa biết (`unknown`) hoặc hết hạn (`expired`) được nói rõ và KHÔNG gắn được vào tài nguyên nào.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# Trùng `BatchReason` + ba lý do trước khi gọi model của R1 (`risk/review_models.py`; domain không import risk → test so hai danh sách).
REVIEW_REASONS = (
    "POLICY_GAP", "MISSING_CONTEXT", "INVALID_DATA", "STALE", "INCOMPLETE", "UNVERIFIED", "SPLIT", "PENDING_CONFIRMATION",
)  # fmt: skip
REVIEW_STATUSES = ("open", "claimed", "verified")
ACTIVE_REVIEW_STATUSES = ("open", "claimed")
REVIEWER_ROLES = ("l1", "manager")  # vai trò có quyền `risk:review` (test so với `auth.permissions.PERMS`)
HANDOFF_STATUS = "REVIEW_REQUIRED"  # tài liệu M5 §3.6: giữ nguyên suốt lúc chờ, kể cả đủ 5 phiếu
MAX_REVIEW_CALLS = 10  # D08: tối đa 10 lần gọi mỗi lô

type ReviewReason = Literal[
    "POLICY_GAP", "MISSING_CONTEXT", "INVALID_DATA", "STALE", "INCOMPLETE", "UNVERIFIED", "SPLIT", "PENDING_CONFIRMATION"
]
type ItemState = Literal["known", "unknown", "expired"]
type BindingCheck = Literal["ok", "stale", "invalid"]
type ClaimOutcome = Literal["claimed", "not_found", "closed", "self_review", "taken", "stale"]
type ResolveOutcome = Literal["applied", "replayed", "stale"]

ItemId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
ResourceName = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


class ReviewItem(_Strict):
    """Một dữ kiện hoặc ghi chú, tham chiếu bằng mã. `source` ngoài hai giá trị này không dựng được (D06)."""

    id: ItemId
    kind: Literal["fact", "note"]
    source: Literal["backend", "l1"]
    known: bool  # False = nguồn không trả lời được; không suy đoán
    expires_at: AwareDatetime | None = None

    def state(self, now: datetime) -> ItemState:
        if not self.known:
            return "unknown"
        return "expired" if self.expires_at is not None and self.expires_at <= now else "known"


class ReviewCase(_Strict):
    """Hồ sơ L1 đọc: các mục cần gắn và những tài nguyên được phép gắn vào."""

    targets: Annotated[tuple[ResourceName, ...], Field(min_length=1, max_length=20)]
    items: Annotated[tuple[ReviewItem, ...], Field(min_length=1, max_length=50)]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        if len(set(self.targets)) != len(self.targets) or len({i.id for i in self.items}) != len(self.items):
            raise ValueError("review case: tài nguyên hoặc mã mục bị trùng")
        return self


class ReviewBinding(_Strict):
    item_id: ItemId
    target: ResourceName


def check_bindings(case: ReviewCase, bindings: Sequence[ReviewBinding], now: datetime) -> BindingCheck:
    """`ok` = gắn đủ và chỉ gắn mục còn dùng được, vào tài nguyên của hồ sơ. `stale` = có mục đã hết hạn kể từ lúc L1 đọc, hoặc hồ sơ
    không còn mục nào dùng được. Còn lại là `invalid`."""
    states = {i.id: i.state(now) for i in case.items}
    usable = {item_id for item_id, s in states.items() if s == "known"}
    bound = [b.item_id for b in bindings]
    if not usable or any(states.get(b) == "expired" for b in bound):
        return "stale"
    if len(set(bound)) != len(bound) or set(bound) != usable or any(b.target not in case.targets for b in bindings):
        return "invalid"
    return "ok"


@dataclass(frozen=True)
class NewReview:
    """Đầu vào khi mở hồ sơ. `requester_id` đọc từ `tickets` lúc dùng; `requested_for` chép vào hồ sơ để chặn tự xác minh."""

    ticket_id: str
    requested_for: str
    reason: ReviewReason
    case: ReviewCase
    deadline: datetime
    policy_version: str | None = None
    calls: int = 0
    votes_approval: int | None = None
    votes_escalate_l2: int | None = None
    suggested_route: Literal["APPROVAL", "ESCALATE_L2"] | None = None


@dataclass(frozen=True)
class ClaimReview:
    review_id: int
    user_id: str
    takeover: bool  # True = được nhận lại ca người khác đang giữ (Trưởng IT, R2-c)
    version: int
    at: datetime


@dataclass(frozen=True)
class VerifyReview:
    review_id: int
    version: int
    dossier_hash: str
    verifier_id: str
    bindings: tuple[ReviewBinding, ...]
    at: datetime


@dataclass(frozen=True)
class ReviewRow:
    review_id: int
    ticket_id: str
    requester_id: str | None
    requested_for: str
    status: str
    version: int  # khoá lạc quan: tăng mỗi lần dòng đổi
    dossier_version: int  # thứ tự hồ sơ trong ticket
    dossier_hash: str
    policy_version: str | None
    reason: str
    case: ReviewCase
    calls: int
    votes_approval: int | None
    votes_escalate_l2: int | None
    suggested_route: str | None
    no_assignee: bool
    deadline: datetime
    overdue_at: datetime | None
    claimed_by: str | None
    claimed_at: datetime | None
    verified_by: str | None
    verified_at: datetime | None
    bindings: tuple[ReviewBinding, ...] | None
    created_at: datetime
    ticket_closed: bool = False


def dump_bindings(bindings: Sequence[ReviewBinding]) -> list[dict[str, Any]]:
    """Dạng lưu trong bảng: xếp theo mã mục để hai lần gửi cùng nội dung cho cùng một giá trị."""
    return [b.model_dump() for b in sorted(bindings, key=lambda b: b.item_id)]


def verified_payload(row: ReviewRow, bindings: Sequence[ReviewBinding], verifier_id: str, now: datetime) -> dict[str, Any]:
    """Phần `review` của sự kiện `review_verified`. Sự kiện resume nằm lại trong checkpoint nên mọi giá trị chép từ HỒ SƠ đang lưu
    (mã mục, tài nguyên, phiên bản, mã băm), không chép chuỗi của người gửi. Cặp không khớp hồ sơ → `ValueError`."""
    if check_bindings(row.case, bindings, now) != "ok":
        raise ValueError("verified_payload: bindings chưa qua check_bindings")
    chosen = {b.item_id: b.target for b in bindings}
    return {
        "review_id": str(row.review_id), "version": row.version, "dossier_hash": row.dossier_hash, "verifier_id": verifier_id,
        "bindings": [
            {"item_id": item.id, "target": target}
            for item in row.case.items for target in row.case.targets if chosen.get(item.id) == target
        ],
    }  # fmt: skip
