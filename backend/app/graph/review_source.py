"""Nguồn hồ sơ của bước rà soát M5 (rework R4b, D-104): nối B12 với cổng R1, 5 mẫu R4a và hồ sơ chờ L1 R2. Không ghi gì ra ngoài.

- Dữ kiện chắc chắn duy nhất hiện có là `action.facts` (B6/B11 đọc từ tool). Slot, câu người dùng, đoạn KB KHÔNG được đọc ở đây.
- Ghi chú L1, dữ kiện chưa gắn tài nguyên, điều khoản và các cờ xác nhận đến từ `EvidenceSource`. Repo CHƯA có nơi nào lưu chúng trước khi
  mở hồ sơ, nên runtime để None: cổng đóng `MISSING_CONTEXT`, 0 lần gọi model, ca vẫn sang L1. Không tự dựng thứ còn thiếu.
- Mọi chữ qua privacy guard TRƯỚC khi dựng hồ sơ. Trường gửi model mà guard phải che (kể cả quyền đang xin) → không gọi model.
- Tài nguyên và người bị tác động được LƯU vào hồ sơ L1 nên soát riêng, kể cả khi không có bằng chứng: phải che, hoặc guard đang tắt → không
  mở hồ sơ (`case_block`), B12 dừng cho người xem. Không thay bằng tên giả: L1 không thể xác minh một tài nguyên bịa.
- Không có bằng chứng (nguồn trả None) khác với bằng chứng hỏng (không đọc được, phải che, trùng mã, quá giới hạn). Không có → hồ sơ chỉ gồm
  dữ kiện backend. Hỏng → 0 lần gọi, không phiên bản, không hồ sơ: KHÔNG âm thầm lui về hồ sơ rút gọn (26/12). Mọi lần đọc qua một chỗ, `_check`.
- Phiên bản = mã băm nội dung (hành động, dữ kiện, người gửi, bằng chứng đã che), không phải số đếm tự đặt. Giờ hành chính không nằm trong
  đó: luật luôn được xét lại bằng giờ hiện tại, và ca chờ qua đêm không được tính là đổi hồ sơ.
- `ReviewVersions` chỉ giữ 48 bit của mã băm nên có thể trùng. Phiếu còn dùng được hay không quyết bằng mã băm ĐỦ (`_Seal`), giữ trong bộ nhớ.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol, cast

from app.core.hashing import hash_action
from app.domain.action import Action
from app.domain.risk_review import (
    ACTIVE_REVIEW_STATUSES,
    ReviewBinding,
    ReviewCase,
    ReviewItem,
    ReviewReason,
    ReviewRow,
    check_bindings,
)
from app.guard.privacy import NotRedactingGuard, TextRedactor
from app.risk.models import RiskContext, RuleVerdict
from app.risk.review_models import (
    FactItem,
    GateContext,
    Known,
    NoteItem,
    OpenPoint,
    PolicyItem,
    ReviewDossier,
    ReviewVersions,
    RuleStatus,
    VoteCount,
)
from app.risk.review_sampler import ReviewRun, ReviewSampler, ReviewSnapshot
from app.risk.review_vote import gate_review
from app.settings import policy_sha256

log = logging.getLogger(__name__)

EVIDENCE_TIMEOUT_S = 5.0
MAX_DOSSIERS = 2  # mỗi ticket: hồ sơ đầu + một lần mở lại khi hồ sơ đã xác minh bị cũ; hết thì dừng, không lặp
POLICY_VERSION_CHARS = 16  # cột `risk_reviews.policy_version`

type Reading = tuple[RuleVerdict | None, RiskContext, str]  # luật + ngữ cảnh + chế độ giờ, đọc cùng lúc
type ReadRule = Callable[[], Awaitable[Reading]]
type Standing = Literal["current", "waiting", "stale", "invalid"]
type _Seal = tuple[str, str]  # mã băm đủ của nội dung hồ sơ + của policy, lấy cùng lúc
# Chỉ ghi audit; không phải trạng thái hay mã thoát. `rule_decided`: luật vừa khớp nên không đọc bằng chứng, B12 đi đường của luật.
type CaseBlock = Literal["guard_disabled", "unsafe_identifier", "no_verifiable_item", "invalid_evidence", "rule_decided"]

_RULE_STATUS: Mapping[str | None, RuleStatus] = {
    "deny": "DENY", "allow": "ALLOW", "approval_required": "APPROVAL_REQUIRED", "technical_l2": "TECHNICAL_L2",
}  # fmt: skip


@dataclass(frozen=True, repr=False)  # không repr: ghi chú có thể chưa che
class ReviewEvidence:
    """Bằng chứng do backend hoặc L1 cung cấp. Cờ mặc định = chưa biết → cổng đóng."""

    notes: tuple[tuple[str, str], ...] = ()  # (mã, chữ) ghi chú của L1
    facts: tuple[FactItem, ...] = ()  # `target=None` = nguồn không nói rõ tài nguyên nào
    policies: tuple[PolicyItem, ...] = ()
    other_targets: tuple[str, ...] = ()  # tài nguyên khác mà L1 được phép gắn dữ kiện vào
    policy_confirmed: Known = "UNKNOWN"
    auto_excluded: Known = "UNKNOWN"
    diagnosis_allowed: Known = "UNKNOWN"
    facts_trusted: Known = "UNKNOWN"
    notes_sourced: Known = "UNKNOWN"
    open_point: OpenPoint = "OTHER"

    def flags(self) -> dict[str, str]:
        return {
            "policy_confirmed": self.policy_confirmed, "auto_excluded": self.auto_excluded, "diagnosis_allowed": self.diagnosis_allowed,
            "facts_trusted": self.facts_trusted, "notes_sourced": self.notes_sourced, "open_point": self.open_point,
        }  # fmt: skip


class EvidenceSource(Protocol):
    """None = chưa có bằng chứng nào cho ticket này. Không đọc được thì ném, không trả bản thiếu."""

    async def load(self, ticket_id: str, action: Action) -> ReviewEvidence | None: ...


class ScriptedReviewSource(ABC):
    """Chỉ harness giả tiêm nguồn này. Luật demo và dữ kiện phải đến từ cùng một fixture."""

    @property
    @abstractmethod
    def has_policy(self) -> bool: ...

    @property
    @abstractmethod
    def missing_link(self) -> bool: ...

    @abstractmethod
    async def load(self, ticket_id: str, action: Action) -> ReviewEvidence | None: ...

    @abstractmethod
    def rule(self, ticket_id: str, action: Action, ctx: RiskContext, bindings: tuple[ReviewBinding, ...]) -> RuleVerdict | None: ...


def policy_version() -> str:
    return policy_sha256()[:POLICY_VERSION_CHARS]


def _number(digest: str) -> int:
    """`ReviewVersions` của R1 dùng số nguyên ≥ 1: lấy 48 bit đầu của mã băm."""
    return int(digest[:12], 16) + 1


def _versions(snapshot: str) -> ReviewVersions:
    return ReviewVersions(ticket_version=_number(snapshot), policy_version=_number(policy_sha256()))


def _seal(snapshot: str) -> _Seal:
    return snapshot, policy_sha256()


def rule_status(verdict: RuleVerdict | None) -> RuleStatus:
    return "UNDETERMINED" if verdict is None or not verdict.matched else _RULE_STATUS[verdict.decision]


def requested_permission(action: Action) -> str:
    """Quyền đang xin, gửi cho model. MỘT nguồn cho lúc soát (`clean_evidence`) và lúc dựng hồ sơ."""
    level = action.params.get("permission_level")
    return level if isinstance(level, str) else action.type


def _must_mask(privacy: TextRedactor, values: Iterable[str]) -> bool:
    results = (privacy.redact_text(value) for value in values)
    return any(r.secrets_found or r.pii_found for r in results)


def case_block(action: Action, privacy: TextRedactor) -> CaseBlock | None:
    """Vì sao không được lưu `target`, `requested_for` vào hồ sơ L1; None = được. Không phụ thuộc có bằng chứng hay không."""
    if isinstance(privacy, NotRedactingGuard):
        return "guard_disabled"
    return "unsafe_identifier" if _must_mask(privacy, (action.target, action.requested_for)) else None


def clean_evidence(raw: ReviewEvidence, action: Action, privacy: TextRedactor) -> ReviewEvidence:
    """Che chữ của ghi chú, điều khoản; xếp theo mã. Guard không che → `TypeError`; trường không được che mà guard đụng tới → `ValueError`.
    Thông điệp không mang giá trị. Danh sách `plain` + ghi chú + điều khoản phải phủ mọi trường `review_vars` gửi đi. Dữ kiện được dựng lại vì
    `model_copy`/`model_construct` bỏ qua kiểm tra và pydantic không kiểm lại đối tượng lồng nhau."""
    if isinstance(privacy, NotRedactingGuard):
        raise TypeError("review: privacy guard đang tắt")
    plain = [action.target, action.requested_for, requested_permission(action), *raw.other_targets]
    plain += [*(i for i, _ in raw.notes), *(p.id for p in raw.policies)]
    for f in raw.facts:
        plain += [f.id, f.subject, f.result, *([] if f.target is None else [f.target])]
    if _must_mask(privacy, plain):
        raise ValueError("review: trường định danh chứa dữ liệu phải che")
    return replace(
        raw,
        notes=tuple(sorted((i, privacy.redact_text(text).text) for i, text in raw.notes)),
        facts=tuple(FactItem.model_validate(dict(f)) for f in sorted(raw.facts, key=lambda f: f.id)),
        policies=tuple(
            PolicyItem(id=p.id, text=privacy.redact_text(p.text).text, supports_route=p.supports_route)
            for p in sorted(raw.policies, key=lambda p: p.id)
        ),
        other_targets=tuple(sorted(raw.other_targets)),
    )


def _case(action: Action, found: ReviewEvidence | None) -> ReviewCase:
    """Hồ sơ L1 đọc: chỉ mã mục và tên tài nguyên. Trùng mã, quá giới hạn hoặc không có mục nào → `ValueError`."""
    items = [ReviewItem(id=key, kind="fact", source="backend", known=True) for key in sorted(action.facts)]
    targets = [action.target]
    if found is not None:
        items += [ReviewItem(id=f.id, kind="fact", source="backend", known=True) for f in found.facts]
        items += [ReviewItem(id=i, kind="note", source="l1", known=True) for i, _ in found.notes]
        targets += [*(f.target for f in found.facts if f.target is not None), *found.other_targets]
    return ReviewCase(targets=tuple(dict.fromkeys(targets)), items=tuple(items))


@dataclass(frozen=True)
class CaseSnapshot:
    """`case` None khi và chỉ khi `version` None và `blocked` khác None: không có hồ sơ thì không có phiên bản để so."""

    version: str | None
    case: ReviewCase | None
    blocked: CaseBlock | None = None


@dataclass(frozen=True, repr=False)  # không repr: `context` có chữ ghi chú
class _Checked:
    """Một lần đọc bằng chứng. `context` None = không có bằng chứng (`absent`) hoặc bằng chứng hỏng; khi đó `seal` cũng None."""

    snapshot: CaseSnapshot
    context: GateContext | None = None
    absent: bool = False
    seal: _Seal | None = None


@dataclass(frozen=True)
class ReviewDraft:
    """Thứ B12 sắp lưu. Phiếu và gợi ý chỉ là thông tin cho L1: không trường nào ở đây chọn tuyến."""

    reason: ReviewReason
    snapshot: CaseSnapshot
    run: ReviewRun | None = None

    @property
    def votes(self) -> VoteCount | None:
        if self.run is None or self.run.outcome is None or self.reason != self.run.outcome.reason:
            return None  # không có lô nào, hoặc hồ sơ đổi sau khi gộp
        return self.run.outcome.votes

    @property
    def calls(self) -> int:
        return 0 if self.run is None else self.run.calls

    def audit(self) -> dict[str, Any]:
        """Mã, số đếm, tên model — không ghi chú, không phản hồi."""
        detail: dict[str, Any] = {"reason": self.reason, "calls": self.calls}
        if self.run is not None:
            detail |= {"gate": self.run.gate, "total_calls": self.run.total_calls}
            if self.run.batch_id is not None:
                detail |= {"batch_id": self.run.batch_id, "prompt_version": self.run.prompt_version, "models": list(self.run.models)}
        return detail


class TicketReviewSource:
    """`ReviewSource` của R4a cho MỘT ticket. `read_rule` do B12 đưa vào: cùng `evaluate(action, ctx)`, đọc lại giờ mỗi lần gọi."""

    def __init__(self, *, ticket_id: str, action: Action, read_rule: ReadRule, evidence: EvidenceSource | None,
                 privacy: TextRedactor) -> None:  # fmt: skip
        self._ticket_id = ticket_id
        self._action = action
        self._read_rule = read_rule
        self._evidence = evidence
        self._privacy = privacy

    async def _load(self) -> ReviewEvidence | None:
        if self._evidence is None:
            return None
        async with asyncio.timeout(EVIDENCE_TIMEOUT_S):
            raw = await self._evidence.load(self._ticket_id, self._action)
        return None if raw is None else clean_evidence(raw, self._action, self._privacy)

    def _digest(self, ctx: RiskContext, found: ReviewEvidence | None) -> str:
        evidence = None if found is None else {
            "notes": found.notes, "facts": [f.model_dump(mode="json") for f in found.facts],
            "policies": [p.model_dump(mode="json") for p in found.policies], "other_targets": found.other_targets, "flags": found.flags(),
        }  # fmt: skip
        return hash_action({
            "ticket_id": self._ticket_id, "action": self._action.model_dump(mode="json"),
            "requester": ctx.requester.model_dump(mode="json"), "target_is_other": ctx.target_is_other, "evidence": evidence,
        })  # fmt: skip

    def _bind(self, ctx: RiskContext, found: ReviewEvidence) -> _Checked:
        """Hồ sơ L1, hồ sơ gửi model và phiên bản dựng từ CÙNG một nội dung, nên phiếu không bao giờ đi với một hồ sơ khác. Sai bất kỳ kiểu
        nào → ném. Mã phải khác nhau trên cả bốn loại: `ReviewCase` soát dữ kiện backend + dữ kiện + ghi chú, `ReviewDossier` soát ghi chú +
        dữ kiện + điều khoản, còn điều khoản với dữ kiện backend thì soát ở đây."""
        if any(p.id in self._action.facts for p in found.policies):
            raise ValueError("review: mã điều khoản trùng dữ kiện backend")
        case = _case(self._action, found)
        version = self._digest(ctx, found)
        dossier = ReviewDossier(
            versions=_versions(version), target=self._action.target, requested_permission=requested_permission(self._action),
            notes=tuple(NoteItem(id=i, text=text) for i, text in found.notes), facts=found.facts, policies=found.policies,
        )  # fmt: skip
        context = GateContext.model_validate({"dossier": dossier, **found.flags()})
        return _Checked(CaseSnapshot(version, case), context, seal=_seal(version))

    async def _check(self, ctx: RiskContext) -> _Checked:
        """Chỗ DUY NHẤT đọc bằng chứng. Không ném vì bằng chứng hỏng: lỗi đọc, hết giờ, phải che và sai kiểu đều ra `invalid_evidence`."""
        blocked = case_block(self._action, self._privacy)
        try:
            found = await self._load()
            if found is not None:
                return self._bind(ctx, found)
        except Exception as exc:  # noqa: BLE001 — thông điệp lỗi có thể mang dữ liệu nên chỉ log tên lớp
            log.warning("risk_review %s: bằng chứng không dùng được (%s)", self._ticket_id, type(exc).__name__)
            return _Checked(CaseSnapshot(None, None, blocked or "invalid_evidence"))
        if blocked is not None:
            return _Checked(CaseSnapshot(None, None, blocked), absent=True)
        try:
            case = _case(self._action, None)
        except ValueError:  # không có mục nào L1 xác minh được: mở hồ sơ như vậy thì không ai đóng nổi
            return _Checked(CaseSnapshot(None, None, "no_verifiable_item"), absent=True)
        return _Checked(CaseSnapshot(self._digest(ctx, None), case), absent=True)

    async def snapshot(self) -> ReviewSnapshot:
        return (await self._sealed_snapshot())[0]

    async def _sealed_snapshot(self) -> tuple[ReviewSnapshot, _Seal | None]:
        """Hồ sơ và mã băm đủ từ CÙNG một lần đọc. Luật đã quyết → không đọc bằng chứng. Bằng chứng hỏng → ném, `ReviewSampler` giữ kết quả
        và số lần gọi của lô trước."""
        verdict, ctx, _ = await self._read_rule()
        rule = rule_status(verdict)
        if rule != "UNDETERMINED":
            return ReviewSnapshot(rule, None), None
        checked = await self._check(ctx)
        if checked.context is None and not checked.absent:
            raise ValueError("review: bằng chứng không hợp lệ")
        # `context` None = bằng chứng vừa biến mất giữa hai lần đọc → cổng ra INVALID_DATA
        return ReviewSnapshot(rule, checked.context), checked.seal

    async def versions(self) -> ReviewVersions | None:
        version = (await self.current()).version
        return None if version is None else _versions(version)

    async def rule_decided(self) -> bool:
        return rule_status((await self._read_rule())[0]) != "UNDETERMINED"

    async def current(self) -> CaseSnapshot:
        """Đọc lại lúc gộp phiếu, ngay trước khi lưu, và khi xét hồ sơ đã xác minh."""
        _, ctx, _ = await self._read_rule()
        return (await self._check(ctx)).snapshot

    async def prepare(self, sampler: ReviewSampler | None) -> ReviewDraft:
        """`sampler` None = không gọi model. Cổng mở mà không có 5 mẫu → `INCOMPLETE`, 0 lần gọi. Bằng chứng được đọc trước khi gửi; có gọi
        model thì đọc thêm lúc gộp phiếu và ngay trước khi lưu."""
        verdict, ctx, _ = await self._read_rule()
        rule = rule_status(verdict)
        if rule != "UNDETERMINED":
            return _rule_draft(ReviewRun(gate="RULE_DECIDED"))
        first = await self._check(ctx)
        sent: _Seal | None = None  # của lô cuối đã gửi
        if first.context is None:
            run = ReviewRun(gate="MISSING_CONTEXT" if first.absent else "INVALID_DATA")
        elif sampler is None:  # `rule_only`, hoặc chưa cấu hình bước rà soát: chỉ xét cổng để ghi đúng lý do
            run = ReviewRun(gate=gate_review(rule, first.context).reason)
        else:
            primed = _Primed(self, (ReviewSnapshot(rule, first.context), first.seal))
            run = await sampler.assess(primed)
            sent = primed.seal
        if run.gate == "RULE_DECIDED":
            return _rule_draft(run)
        now = first.snapshot if run.batches == 0 else await self.current()  # chưa gửi gì thì `first` vừa đọc xong
        reason = "INCOMPLETE" if run.reason == "ELIGIBLE" else run.reason
        if now.blocked == "invalid_evidence":
            reason = "INVALID_DATA"
        elif run.dossier is not None and (now.version is None or _seal(now.version) != sent):
            reason = "STALE"  # hồ sơ đổi sau khi gộp phiếu: phiếu không còn nói về hồ sơ sắp lưu
        return ReviewDraft(cast(ReviewReason, reason), now, run)


def _rule_draft(run: ReviewRun) -> ReviewDraft:
    """Luật vừa khớp: không hồ sơ. B12 xét lại luật ngay sau đó và đi đường của luật; `run` giữ số lần đã gọi."""
    return ReviewDraft("STALE", CaseSnapshot(None, None, "rule_decided"), run)


@dataclass(repr=False)
class _Primed:
    """`ReviewSource` cho sampler: lần đọc đầu dùng lại hồ sơ `prepare` vừa kiểm, các lần sau đọc mới. `seal` là của hồ sơ giao gần nhất;
    đọc lại mà ném thì giữ nguyên, vì sampler cũng giữ kết quả của lô trước."""

    source: TicketReviewSource
    first: tuple[ReviewSnapshot, _Seal | None] | None
    seal: _Seal | None = None
    wire_version: ReviewVersions | None = None

    async def snapshot(self) -> ReviewSnapshot:
        first, self.first = self.first, None
        snap, self.seal = await self.source._sealed_snapshot() if first is None else first
        self.wire_version = snap.context.dossier.versions if isinstance(snap.context, GateContext) else None
        return snap

    async def versions(self) -> ReviewVersions | None:
        """Không đọc được → None (INVALID_DATA); phiên bản hợp lệ khác → STALE, được xét lại một lần."""
        now = (await self.source.current()).version
        if now is None:
            return None
        current = _versions(now)
        if _seal(now) != self.seal and current == self.wire_version:
            # Va chạm phiên bản rút gọn: chỉ trả tín hiệu KHÁC phiên bản để reducer ra STALE.
            # Không gửi model, ghi audit hay lưu phiên bản tín hiệu này.
            return ReviewVersions(ticket_version=current.ticket_version + 1, policy_version=current.policy_version)
        return current


def review_standing(row: ReviewRow | None, now: CaseSnapshot, *, ticket_id: str, opened_version: str | None, at: datetime) -> Standing:
    """Hồ sơ trong BẢNG còn dùng được cho lần xét lại này không. `current` chỉ nghĩa là dữ kiện đã được L1 xác minh và chưa đổi — không
    phải duyệt, không chọn tuyến. `opened_version` None (chết giữa lúc mở hồ sơ) = không biết phiên bản lúc mở → `stale`."""
    if row is None or row.ticket_id != ticket_id or hash_action(row.case) != row.dossier_hash:
        return "invalid"
    if row.status in ACTIVE_REVIEW_STATUSES:
        return "waiting"
    if row.bindings is None or row.verified_by in (None, row.requester_id, row.requested_for):
        return "invalid"
    same = (opened_version, row.policy_version, row.case) == (now.version, policy_version(), now.case)
    return "current" if same and check_bindings(row.case, row.bindings, at) == "ok" else "stale"
