"""Kiểu dữ liệu NỘI BỘ của bước rà soát M5 mới (R1) — PROVISIONAL. B12 dựng qua `graph/review_source.py` (R4b, chỉ dev/test).

- Nguồn: bộ tài liệu M5 24/12/2026. Chỗ tài liệu chưa chốt ghi "provisional" ngay tại dòng; hợp đồng đang chạy
  (`app.risk.models.RiskDecision`) giữ nguyên.
- Không kiểu nào ở đây có giá trị AUTO: chỉ luật mở đường tự động, 5/5 phiếu vẫn là `REVIEW_REQUIRED`.
- Vị trí trích dẫn: chỉ số ký tự Python (code point), nửa mở `[start, end)`, trên ghi chú ĐÃ che, không chuẩn hoá Unicode.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

K_SAMPLES = 5  # K và ngưỡng theo tài liệu M5; khi nối runtime thì chuyển về config (một nguồn)
VOTE_THRESHOLD = 4  # 5-0 và 4-1 có gợi ý, 3-2 là SPLIT

type ReviewRoute = Literal["APPROVAL", "ESCALATE_L2"]
type CallError = Literal["TIMEOUT", "NETWORK", "PROVIDER"]  # provisional
type BatchReason = Literal["STALE", "INVALID_DATA", "INCOMPLETE", "UNVERIFIED", "SPLIT", "PENDING_CONFIRMATION"]
type RuleStatus = Literal["DENY", "ALLOW", "APPROVAL_REQUIRED", "TECHNICAL_L2", "UNDETERMINED"]  # provisional: chờ chốt D01
type Known = Literal["YES", "NO", "UNKNOWN"]
type OpenPoint = Literal["NOTE_LINK", "MISSING_FACT", "OTHER"]  # provisional: chờ chốt D03
type GateReason = Literal["ELIGIBLE", "RULE_DECIDED", "INVALID_DATA", "POLICY_GAP", "MISSING_CONTEXT"]

ItemId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]  # provisional: độ dài, bộ ký tự
Name = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]  # provisional: tên người, tài nguyên, mã kết quả
NoteText = Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]  # provisional: trần độ dài
Quote = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]  # provisional: trần độ dài
Version = Annotated[int, Field(ge=1)]
SampleIdx = Annotated[int, Field(ge=1, le=K_SAMPLES)]
Attempt = Annotated[int, Field(ge=1, le=2)]  # mỗi mẫu thử lại tối đa một lần
VoteN = Annotated[int, Field(ge=0, le=K_SAMPLES)]


class _Strict(BaseModel):
    """Kiểu chặt, đóng băng, cấm trường thừa; lỗi không in giá trị đầu vào."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


# ---- phản hồi của model ----------------------------------------------------------------------------------------------


class QuoteSpan(_Strict):
    """`[start, end)`: `text[start:end]` phải bằng đúng trích dẫn."""

    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(ge=1)]

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if self.start >= self.end:
            raise ValueError("quote_span: start phải nhỏ hơn end")
        return self


class _Vote(_Strict):
    evidence_refs: tuple[ItemId, ItemId, ItemId]  # đúng thứ tự: ghi chú, dữ kiện, điều khoản
    quote: Quote
    quote_span: QuoteSpan | None = None  # provisional: JSON mẫu của tài liệu không có; cần khi trích dẫn lặp trong ghi chú


class ApprovalVote(_Vote):
    decision: Literal["APPROVAL"]
    reason_code: Literal["AUTH_REQUIRED"]


class EscalateVote(_Vote):
    decision: Literal["ESCALATE_L2"]
    reason_code: Literal["SPECIALIST_REQUIRED"]


class NullVote(_Strict):
    """Đúng schema nhưng KHÔNG phải phiếu: cả lô thành UNVERIFIED."""

    decision: None
    reason_code: Literal["INSUFFICIENT_EVIDENCE"]


type ReviewVote = ApprovalVote | EscalateVote


class ReviewReply(RootModel[ApprovalVote | EscalateVote | NullVote]):
    """Đúng một trong ba nhãn; nhãn khác (kể cả nhãn tự động) là lỗi schema."""

    model_config = ConfigDict(strict=True, hide_input_in_errors=True)


# ---- hồ sơ (phía backend) --------------------------------------------------------------------------------------------


class ReviewVersions(_Strict):
    ticket_version: Version
    policy_version: Version


class NoteItem(_Strict):
    id: ItemId
    text: NoteText  # đã che; bên gọi chịu trách nhiệm che trước khi dựng


class FactItem(_Strict):
    """`supports_route` (provisional) do backend gán và không đưa vào prompt; None = không làm căn cứ cho đường nào."""

    id: ItemId
    subject: Name
    target: Name | None  # None = dữ liệu không nói rõ tài nguyên nào; không được tự điền
    result: Name
    supports_route: ReviewRoute | None


class PolicyItem(_Strict):
    id: ItemId
    text: NoteText
    supports_route: ReviewRoute | None  # provisional, như FactItem


class ReviewDossier(_Strict):
    versions: ReviewVersions
    target: Name
    requested_permission: Name
    notes: tuple[NoteItem, ...]
    facts: tuple[FactItem, ...]
    policies: tuple[PolicyItem, ...]

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [*(n.id for n in self.notes), *(f.id for f in self.facts), *(p.id for p in self.policies)]
        if len(set(ids)) != len(ids):
            raise ValueError("dossier: id bị trùng")
        return self


# ---- cổng trước khi gọi ----------------------------------------------------------------------------------------------


class GateContext(_Strict):
    """Dữ kiện ĐÃ phân loại để xét có được gọi 5 lượt không. PROVISIONAL: adapter là `graph/review_source.py`, nguồn thật của từng cờ CHƯA có.

    Mọi cờ do adapter tin cậy gán và đều bắt buộc; chưa xác định được thì ghi UNKNOWN. Không nhận chữ người gửi.
    """

    dossier: ReviewDossier  # phiên bản nằm trong hồ sơ; thiếu phiên bản thì không dựng được hồ sơ
    policy_confirmed: Known  # các điều khoản còn hiệu lực, đúng phạm vi, không mâu thuẫn
    auto_excluded: Known
    diagnosis_allowed: Known  # L1 được phép kiểm tra; khác với quyền của người dùng trên tài nguyên
    facts_trusted: Known
    notes_sourced: Known
    open_point: OpenPoint  # điều DUY NHẤT còn chưa rõ

    @model_validator(mode="after")
    def _link_is_open(self) -> Self:
        bound = any(f.target == self.dossier.target and f.supports_route is not None for f in self.dossier.facts)
        if self.open_point == "NOTE_LINK" and bound:
            raise ValueError("gate: đã có dữ kiện gắn đúng tài nguyên, phải xét lại luật chứ không gọi model")
        return self


class GateResult(_Strict):
    """Chỉ trả lời có gọi hay không; không chọn tuyến và không thay kết quả luật."""

    reason: GateReason

    @property
    def calls(self) -> int:
        """Số mẫu được gọi: 5 hoặc 0 (chưa tính gọi bù)."""
        return K_SAMPLES if self.reason == "ELIGIBLE" else 0


# ---- lô 5 lượt -------------------------------------------------------------------------------------------------------


class ReviewBatch(_Strict):
    """`active_attempts[i]` = lần gọi đang có hiệu lực của mẫu i+1; trả lời của lần gọi khác bị bỏ."""

    batch_id: ItemId
    dossier: ReviewDossier
    active_attempts: tuple[Attempt, Attempt, Attempt, Attempt, Attempt] = (1, 1, 1, 1, 1)


class SampleReply(_Strict):
    """Kết quả một lần gọi: đúng một trong `raw` (chữ model trả) và `error`. `versions` None = thiếu phiên bản."""

    batch_id: ItemId
    sample_idx: SampleIdx
    attempt: Attempt
    versions: ReviewVersions | None
    raw: str | None = None
    error: CallError | None = None

    @model_validator(mode="after")
    def _one_result(self) -> Self:
        if (self.raw is None) == (self.error is None):
            raise ValueError("reply: phải có đúng một trong raw, error")
        return self


class VoteCount(_Strict):
    """Đủ 5 phiếu. Điểm = số phiếu / 5: mức đồng thuận, KHÔNG phải xác suất đúng."""

    approval: VoteN
    escalate_l2: VoteN

    @model_validator(mode="after")
    def _full_batch(self) -> Self:
        if self.approval + self.escalate_l2 != K_SAMPLES:
            raise ValueError("votes: tổng phải đúng 5 phiếu")
        return self

    @property
    def scores(self) -> dict[ReviewRoute, float]:
        return {"APPROVAL": self.approval / K_SAMPLES, "ESCALATE_L2": self.escalate_l2 / K_SAMPLES}

    @property
    def leader(self) -> ReviewRoute | None:
        if self.approval >= VOTE_THRESHOLD:
            return "APPROVAL"
        return "ESCALATE_L2" if self.escalate_l2 >= VOTE_THRESHOLD else None


class ReviewOutcome(_Strict):
    """Kết quả gộp để L1 xem. `handoff_status` chỉ có một giá trị: mọi lô, kể cả 5-0, đều chờ người."""

    reason: BatchReason
    votes: VoteCount | None = None
    suggested_route: ReviewRoute | None = None
    ignored_replies: Annotated[int, Field(ge=0)] = 0
    handoff_status: Literal["REVIEW_REQUIRED"] = "REVIEW_REQUIRED"

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        leader = self.votes.leader if self.votes is not None else None
        if (self.votes is not None) != (self.reason in ("SPLIT", "PENDING_CONFIRMATION")):
            raise ValueError("outcome: chỉ SPLIT và PENDING_CONFIRMATION có điểm")
        if self.suggested_route != leader or (leader is not None) != (self.reason == "PENDING_CONFIRMATION"):
            raise ValueError("outcome: gợi ý phải khớp số phiếu")
        return self
