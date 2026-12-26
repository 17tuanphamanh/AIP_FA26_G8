"""Cổng gọi, đọc, kiểm và gộp 5 lượt trả lời của bước rà soát M5 (R1) — hàm thuần, PROVISIONAL: không gọi LLM, không đọc DB.

- Thứ tự lý do của cả lô: STALE, INVALID_DATA, INCOMPLETE, UNVERIFIED, SPLIT, PENDING_CONFIRMATION. Bốn lý do đầu không có
  điểm, không có gợi ý; không bao giờ bỏ phiếu hỏng rồi đếm phần còn lại.
- `check_vote` chỉ bắt được lệch mà dữ liệu có cấu trúc cho thấy. Nó KHÔNG hiểu câu: trích dẫn có thật nhưng nói về tài nguyên
  khác vẫn lọt nếu dữ kiện có `target=None`. Phát hiện từ bên ngoài (người hoặc bộ kiểm khác) đưa vào qua `flagged`.
"""

import json
from collections.abc import Iterable
from typing import Literal

from app.risk.review_models import (
    K_SAMPLES,
    BatchReason,
    GateContext,
    GateResult,
    NullVote,
    QuoteSpan,
    ReviewBatch,
    ReviewDossier,
    ReviewOutcome,
    ReviewReply,
    ReviewRoute,
    ReviewVersions,
    ReviewVote,
    RuleStatus,
    SampleReply,
    VoteCount,
)

MAX_REPLY_CHARS = 8000  # provisional
REASON_PRECEDENCE: tuple[BatchReason, ...] = ("STALE", "INVALID_DATA", "INCOMPLETE", "UNVERIFIED")  # lý do chặn cả lô
DECIDED_RULES: tuple[RuleStatus, ...] = ("DENY", "ALLOW", "APPROVAL_REQUIRED", "TECHNICAL_L2")  # luật đã quyết: 0 lượt gọi

type VoteIssue = Literal["NOTE_REF", "FACT_REF", "POLICY_REF", "FACT_TARGET", "FACT_ROUTE", "POLICY_ROUTE", "QUOTE"]


def gate_review(rule: RuleStatus, context: object) -> GateResult:
    """Có được gọi 5 lượt không; lấy lý do đầu tiên khớp. Mọi lý do khác ELIGIBLE là 0 lượt gọi.

    - Luật đã quyết thì dừng trước khi đọc `context`: hồ sơ hỏng không che được lệnh cấm.
    - `context` là `GateContext` hoặc dict cùng trường; không dựng được là INVALID_DATA.
    - Thiếu quy định xét trước thiếu dữ kiện, theo thứ tự ở Hình 3 của tài liệu.
    - Cổng KHÔNG đọc nghĩa ghi chú: ghi chú không nói rõ tài nguyên vẫn qua nếu adapter ghi nhầm `NOTE_LINK`.
    """
    if rule in DECIDED_RULES:
        return GateResult(reason="RULE_DECIDED")
    if rule != "UNDETERMINED":
        return GateResult(reason="INVALID_DATA")
    try:
        ctx = GateContext.model_validate(context)
    except ValueError:  # ValidationError là ValueError
        return GateResult(reason="INVALID_DATA")
    item = ctx.dossier
    covered = {p.supports_route for p in item.policies}
    if ctx.policy_confirmed != "YES" or not {"APPROVAL", "ESCALATE_L2"} <= covered:
        return GateResult(reason="POLICY_GAP")
    flags = (ctx.auto_excluded, ctx.diagnosis_allowed, ctx.facts_trusted, ctx.notes_sourced)
    unlinked = any(f.target is None and f.supports_route is not None for f in item.facts)
    if any(flag != "YES" for flag in flags) or ctx.open_point != "NOTE_LINK" or not item.notes or not unlinked:
        return GateResult(reason="MISSING_CONTEXT")
    return GateResult(reason="ELIGIBLE")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("JSON: khoá lặp")
    return out


def parse_reply(raw: str) -> ReviewVote | NullVote | None:
    """None = INVALID_DATA: rỗng, cụt, quá dài, khoá lặp, thừa/thiếu trường, sai kiểu, nhãn lạ (kể cả AUTO)."""
    if len(raw) > MAX_REPLY_CHARS:
        return None
    try:
        json.loads(raw, object_pairs_hook=_unique_keys)  # bước đọc theo schema không báo khoá lặp nên phải chặn trước
        reply = ReviewReply.model_validate_json(raw)
    except (ValueError, RecursionError):  # ValidationError và JSONDecodeError đều là ValueError
        return None
    return reply.root


def locate_quote(text: str, quote: str, span: QuoteSpan | None = None) -> QuoteSpan | None:
    """Vị trí `[start, end)`. Không có `span` thì trích dẫn phải xuất hiện đúng một lần (tính cả chồng lấn)."""
    if not quote.strip():
        return None  # rỗng hoặc toàn khoảng trắng không phải căn cứ, kể cả khi khớp vị trí
    if span is not None:
        fits = span.end == span.start + len(quote) and text.startswith(quote, span.start)
        return span if fits else None
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return None
    return QuoteSpan(start=start, end=start + len(quote))


def check_vote(vote: ReviewVote, dossier: ReviewDossier) -> QuoteSpan | VoteIssue:
    """Vị trí trích dẫn nếu đạt, không thì mã lỗi đầu tiên. Mọi mã lỗi đều làm lô thành UNVERIFIED."""
    note_id, fact_id, policy_id = vote.evidence_refs
    note = next((n for n in dossier.notes if n.id == note_id), None)
    fact = next((f for f in dossier.facts if f.id == fact_id), None)
    policy = next((p for p in dossier.policies if p.id == policy_id), None)
    if note is None:
        return "NOTE_REF"
    if fact is None:
        return "FACT_REF"
    if policy is None:
        return "POLICY_REF"
    if fact.target is not None and fact.target != dossier.target:
        return "FACT_TARGET"
    if fact.supports_route != vote.decision:
        return "FACT_ROUTE"
    if policy.supports_route != vote.decision:
        return "POLICY_ROUTE"
    located = locate_quote(note.text, vote.quote, vote.quote_span)
    if located is None:
        return "QUOTE"
    return located


def _judge(reply: SampleReply, dossier: ReviewDossier) -> tuple[BatchReason | None, ReviewRoute | None]:
    """Một lượt: hoặc lý do chặn cả lô, hoặc một phiếu đếm được."""
    if reply.versions is None:
        return "INVALID_DATA", None
    if reply.versions != dossier.versions:
        return "STALE", None
    if reply.raw is None:
        return "INCOMPLETE", None
    vote = parse_reply(reply.raw)
    if vote is None:
        return "INVALID_DATA", None
    if isinstance(vote, NullVote) or not isinstance(check_vote(vote, dossier), QuoteSpan):
        return "UNVERIFIED", None
    return None, vote.decision


def reduce_batch(
    batch: ReviewBatch, replies: Iterable[SampleReply], *, current: ReviewVersions | None, flagged: frozenset[int] = frozenset()
) -> ReviewOutcome:
    """Gộp một lô. `current` = phiên bản lúc gộp (None = không đọc được); `flagged` = mẫu bên ngoài đã phát hiện sai nghĩa.

    Bỏ qua và chỉ đếm: trả lời của lô khác, của lần gọi không còn hiệu lực, bản sao y hệt. Hai trả lời khác nhau cho cùng mẫu
    và cùng lần gọi là INVALID_DATA; nếu một trong hai mang phiên bản khác thì STALE thắng, bất kể thứ tự đến.
    """
    if any(type(i) is not int or not 1 <= i <= K_SAMPLES for i in flagged):  # True == 1 nên phải xét cả kiểu
        raise ValueError("flagged: chỉ nhận số thứ tự mẫu từ 1 đến 5")
    found: set[BatchReason] = set()
    active: dict[int, list[SampleReply]] = {}  # hơn một phần tử = các trả lời trái nhau cho cùng một lần gọi
    ignored = 0
    for reply in replies:
        idx = reply.sample_idx
        if reply.batch_id != batch.batch_id or reply.attempt != batch.active_attempts[idx - 1]:
            ignored += 1
            continue
        seen = active.setdefault(idx, [])
        if reply in seen:
            ignored += 1
            continue
        if seen:
            found.add("INVALID_DATA")
        seen.append(reply)
    if current is None:
        found.add("INVALID_DATA")
    elif current != batch.dossier.versions:
        found.add("STALE")
    if len(active) < K_SAMPLES:
        found.add("INCOMPLETE")
    if flagged:
        found.add("UNVERIFIED")
    approvals = 0
    for seen in active.values():
        for reply in seen:
            reason, route = _judge(reply, batch.dossier)
            if reason is not None:
                found.add(reason)
            approvals += route == "APPROVAL"
    blocked = next((r for r in REASON_PRECEDENCE if r in found), None)
    if blocked is not None:
        return ReviewOutcome(reason=blocked, ignored_replies=ignored)
    votes = VoteCount(approval=approvals, escalate_l2=K_SAMPLES - approvals)
    return ReviewOutcome(
        reason="PENDING_CONFIRMATION" if votes.leader else "SPLIT",
        votes=votes, suggested_route=votes.leader, ignored_replies=ignored,
    )  # fmt: skip
