"""Điều phối 5 mẫu của bước rà soát B14 mới (M5 rework R4a, D07–D08). B12 gọi qua `graph/review_source.py` (R4b).

- Cổng, đọc phiếu, kiểm căn cứ và gộp là của R1 (`review_vote.py`); ở đây chỉ có gọi song song, hạn giờ, gọi bù và phiên bản.
- Kết quả KHÔNG có quyền chọn tuyến: mọi `ReviewRun` là `REVIEW_REQUIRED`, `suggested_route` chỉ để L1 xem.
- MỘT tầng gọi bù, nằm ở `_sample`: mỗi mẫu tối đa 2 lần gọi, chỉ bù lỗi đường truyền mà gateway báo `retry_in`. Phiếu null, JSON hỏng,
  sai căn cứ, bất đồng: không gọi lại. `LLMClient.sample_once` và SDK đều không tự gọi lại.
- Hạn cả bước tính từ lúc `assess` bắt đầu, gồm đọc hồ sơ, gọi bù và một lần xét lại; bị hạn của lượt chặn thêm. Lần gọi phải xong sớm
  hơn `WRAP_UP_S` để còn giờ ghi trace và đọc lại phiên bản.
- Lỗi nào cũng về L1. Riêng lệnh huỷ từ bên ngoài thì huỷ mọi lần gọi đang bay rồi ném tiếp.
- Log chỉ có mã lô, số đếm, lý do và tên lớp lỗi.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import uuid4

from app.core.clock import Clock
from app.core.logging import REDACTED, redact
from app.core.turn_budget import TurnBudgetExceeded, usable_s
from app.llm.errors import LLMBudgetExceeded, LLMSampleError
from app.llm.ports import SampleLlmPort
from app.llm.registry import Prompt, load_prompt
from app.risk.review_models import (
    K_SAMPLES,
    CallError,
    GateContext,
    GateReason,
    ReviewBatch,
    ReviewDossier,
    ReviewOutcome,
    ReviewReply,
    ReviewVersions,
    RuleStatus,
    SampleReply,
)
from app.risk.review_vote import gate_review, reduce_batch

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 2  # mỗi mẫu; 5 mẫu × 2 = tối đa 10 lần gọi mỗi lô (D08)
MAX_BATCHES = 2  # lô đầu + một lần xét lại khi hồ sơ đổi phiên bản
WRAP_UP_S = 1.0
PROMPT_PATH = Path("prompts") / "review" / "b14_review_sample.yaml"
# = `secret_mask` của config/privacy_patterns.json: risk không được import guard nên chép ở đây, test giữ hai bên khớp.
GUARD_MASK = "[BÍ_MẬT_ĐÃ_ẨN]"
# Mặt nạ + chỉ dấu câu = đã che; mặt nạ dính liền chữ/số thì KHÔNG tính là đã che.
_MASKED = re.compile(rf"(?:{re.escape(GUARD_MASK)}|{re.escape(REDACTED)})[.,;:!?)\]}}\"']*(?=\s|$)")


def load_review_prompt(config_dir: Path) -> Prompt:
    return load_prompt(config_dir / PROMPT_PATH, {ReviewReply.__name__: ReviewReply})


@dataclass(frozen=True)
class ReviewSnapshot:
    """Đầu vào của `gate_review`, đọc cùng một lúc. `context` là `GateContext` hoặc dict cùng trường."""

    rule: RuleStatus
    context: object


class ReviewSource(Protocol):
    """Nguồn hồ sơ phía backend (`graph/review_source.TicketReviewSource`). `versions` = phiên bản đang có hiệu lực, None = không đọc được."""

    async def snapshot(self) -> ReviewSnapshot: ...

    async def versions(self) -> ReviewVersions | None: ...


@dataclass(frozen=True)
class ReviewRun:
    """Kết quả cả bước. `outcome` None = cổng đóng, lô này không gọi model. `gate` = RULE_DECIDED nghĩa là bên gọi phải xét lại luật,
    không phải được phép làm."""

    gate: GateReason
    outcome: ReviewOutcome | None = None
    dossier: ReviewDossier | None = None
    batch_id: str | None = None
    calls: int = 0  # request của lô cuối, ≤ 10
    total_calls: int = 0  # cộng cả lô bị bỏ vì đổi phiên bản
    batches: int = 0
    prompt_version: str | None = None
    models: tuple[str, ...] = ()  # tên model và phiên bản provider báo, không trùng

    @property
    def handoff_status(self) -> Literal["REVIEW_REQUIRED"]:
        return "REVIEW_REQUIRED"

    @property
    def reason(self) -> str:
        return self.gate if self.outcome is None else self.outcome.reason


@dataclass
class _Batch:
    dossier: ReviewDossier
    variables: dict[str, Any]
    batch_id: str = field(default_factory=lambda: uuid4().hex)
    active: list[int] = field(default_factory=lambda: [1] * K_SAMPLES)
    replies: list[SampleReply] = field(default_factory=list)
    calls: int = 0
    models: set[str] = field(default_factory=set)


def review_vars(dossier: ReviewDossier) -> dict[str, Any]:
    """Biến prompt — hàm thuần, chỉ từ hồ sơ. Không gửi `supports_route` (đáp án phía backend), không gửi phiên bản; tên người thay bằng
    bí danh theo thứ tự xuất hiện."""
    alias: dict[str, str] = {}
    for f in dossier.facts:
        alias.setdefault(f.subject, f"subject_{len(alias) + 1}")
    return {
        "request": {"target": dossier.target, "requested_permission": dossier.requested_permission},
        "notes": [{"id": n.id, "text": n.text} for n in dossier.notes],
        "facts": [{"id": f.id, "subject": alias[f.subject], "target": f.target, "result": f.result} for f in dossier.facts],
        "policies": [{"id": p.id, "text": p.text} for p in dossier.policies],
    }


def _has_unmasked_secret(value: Any) -> bool:
    """Soát mọi chuỗi trong biến prompt bằng lưới `core.logging.redact`. Lưới này hẹp hơn guard B02: nguồn hồ sơ vẫn phải che
    trước."""
    if isinstance(value, dict):
        return any(_has_unmasked_secret(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_unmasked_secret(v) for v in value)
    if not isinstance(value, str):
        return False
    text = _MASKED.sub(REDACTED, value)
    return redact(text) != text


class ReviewSampler:
    """`timeout_s`, `deadline_s` lấy từ `llm.yaml` mục `b14_review` (một nguồn)."""

    def __init__(self, llm: SampleLlmPort, prompt: Prompt, *, timeout_s: float, deadline_s: float, clock: Clock) -> None:
        self._llm = llm
        self._prompt = prompt
        self._timeout_s = timeout_s
        self._deadline_s = deadline_s
        self._clock = clock

    async def assess(self, source: ReviewSource) -> ReviewRun:
        usable = usable_s(self._clock)
        budget = self._deadline_s if usable is None else min(self._deadline_s, usable)
        deadline = self._clock.now() + timedelta(seconds=budget)
        run = ReviewRun(gate="INVALID_DATA")  # chưa đọc được hồ sơ
        for _ in range(MAX_BATCHES):
            snap = await self._read(source.snapshot, deadline)
            if snap is None:
                return run  # lần xét lại không đọc được hồ sơ: giữ kết quả STALE của lô trước
            run = await self._run_batch(snap, source, deadline, run)
            if run.outcome is None or run.outcome.reason != "STALE":
                return run
        return run

    async def _run_batch(self, snap: ReviewSnapshot, source: ReviewSource, deadline: datetime, before: ReviewRun) -> ReviewRun:
        gate = gate_review(snap.rule, snap.context).reason
        dossier = GateContext.model_validate(snap.context).dossier if gate == "ELIGIBLE" else None
        variables = review_vars(dossier) if dossier is not None else {}
        if _has_unmasked_secret(variables):
            gate, dossier = "INVALID_DATA", None  # có trường còn bí mật chưa che: không gửi, không tự sửa căn cứ
        if dossier is None:
            return ReviewRun(gate=gate, total_calls=before.total_calls, batches=before.batches)
        b = _Batch(dossier, variables)
        call_by = deadline - timedelta(seconds=WRAP_UP_S)
        try:
            async with asyncio.timeout(max(self._left(deadline), 0.0)), asyncio.TaskGroup() as tg:
                for idx in range(1, K_SAMPLES + 1):
                    tg.create_task(self._sample(b, idx, call_by))
        except TimeoutError:
            log.warning("b14_review %s: hết hạn cả bước", b.batch_id)  # mẫu thiếu → INCOMPLETE
        current = await self._read(source.versions, deadline)
        a = b.active
        batch = ReviewBatch(batch_id=b.batch_id, dossier=dossier, active_attempts=(a[0], a[1], a[2], a[3], a[4]))
        outcome = reduce_batch(batch, b.replies, current=current)
        log.info("b14_review %s: %s, %d lần gọi, prompt v%s", b.batch_id, outcome.reason, b.calls, self._prompt.version)
        return ReviewRun(
            gate=gate, outcome=outcome, dossier=dossier, batch_id=b.batch_id, calls=b.calls,
            total_calls=before.total_calls + b.calls, batches=before.batches + 1,
            prompt_version=self._prompt.version, models=tuple(sorted(b.models)),
        )  # fmt: skip

    async def _sample(self, b: _Batch, idx: int, call_by: datetime) -> None:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            left = self._left(call_by)
            if left <= 0:
                return
            b.active[idx - 1] = attempt
            b.calls += 1
            raw: str | None = None
            error: CallError | None = None
            retry_in: float | None = None
            try:
                raw, meta = await self._llm.sample_once(
                    self._prompt, b.variables, timeout_s=min(self._timeout_s, left),
                    tags={"batch_id": b.batch_id, "sample_idx": idx, "attempt": attempt},
                )  # fmt: skip
                b.models |= {meta.model, meta.model_version or meta.model}
            except LLMSampleError as e:
                error, retry_in = e.error, e.retry_in
                b.calls -= not e.sent
            except (LLMBudgetExceeded, TurnBudgetExceeded):  # hồ sơ quá dài hoặc lượt hết giờ: chưa gửi gì
                error = "PROVIDER"
                b.calls -= 1
            except Exception as e:  # noqa: BLE001 — bug của gateway cũng chỉ được đưa ca về L1, không được chọn tuyến
                log.error("b14_review %s mẫu %d: %s", b.batch_id, idx, type(e).__name__)
                error = "PROVIDER"
            b.replies.append(SampleReply(batch_id=b.batch_id, sample_idx=idx, attempt=attempt, versions=b.dossier.versions,
                                         raw=raw, error=error))  # fmt: skip
            if attempt == MAX_ATTEMPTS or retry_in is None or retry_in >= self._left(call_by):
                return  # lần cuối thì không chờ: không còn lần gọi nào phía sau
            await self._clock.sleep(retry_in)

    def _left(self, until: datetime) -> float:
        return (until - self._clock.now()).total_seconds()

    async def _read[T](self, call: Callable[[], Awaitable[T]], deadline: datetime) -> T | None:
        """Đọc từ backend trong phần giờ còn lại. Lỗi hoặc hết giờ → None."""
        left = self._left(deadline)
        if left <= 0:
            return None
        try:
            async with asyncio.timeout(left):
                return await call()
        except Exception as e:  # noqa: BLE001 — không đọc được thì đóng lại; thông điệp lỗi có thể mang dữ liệu nên không log
            log.warning("b14_review: không đọc được hồ sơ (%s)", type(e).__name__)
            return None
