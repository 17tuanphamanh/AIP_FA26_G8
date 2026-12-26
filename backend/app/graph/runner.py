"""Runner — submit / resume / recover (P1 mục 2, 7).

1. Khoá ticket (D-19) — `submit`/`resume`/`recover` tự lấy; `*_locked` dành cho `deliver_event` đã
   giữ khoá.
2. `Semaphore(GRAPH_CONCURRENCY)` mỗi process.
3. submit/resume: `turn_id` mới + dòng `turns`; recover GIỮ `turn_id` cũ (D-18) — khoá idempotent của
   audit/side effect trùng với lần chạy hỏng. `turn_id` là khoá chính của `turns` nên recover chỉ
   đóng dòng cũ (không dùng `event_type='recover'`).
4. `ainvoke(input | Command(resume=…) | None)`, `recursion_limit` (lưới cuối sau MAX_LOOPS), `durability="sync"`.

**Checkpoint lưu ĐỒNG BỘ** (`DURABILITY`, chốt DỪNG 2 — soát S12 NGHI-3): LangGraph mặc định `"async"` — checkpoint của bước
trước được lưu song song với bước sau, nên process chết giữa B17 (đã gửi lời gọi ghi) có thể để lại checkpoint cũ hơn node
đứng trước B17, và recover chạy lại cả node đó. `"sync"`: checkpoint của mỗi bước lưu xong rồi bước sau mới chạy. API và worker
cùng đi qua Runner này. Lớp khác vẫn giữ: B17 bước 0 đọc `transaction_log` (NGHI-2).

Đã kiểm với LangGraph 1.2: giá trị resume được ghi vào checkpoint trước khi node chạy, nên process
chết giữa lượt resume thì `ainvoke(None)` chạy lại node chờ với đúng giá trị đó. **Node còn dở** lấy theo `_pending` (Việc treo
21, 3h DỪNG 3b): node chờ vừa resume mà `Exception` nổi ra ngoài (boundary ném tiếp — `has_begun` lỗi, goto E9 lỗi) có
`snap.next == ()` (LangGraph bỏ task đã có write `__resume__` khỏi `next`) dù chưa chạy xong — trước đây recover coi là "thread đã
kết thúc", đóng lượt, ticket kẹt ở trạng thái chờ không ai xử lý.

**Hạn cho cả lượt** (phase3 9.0, PLAN-3f S0): `_run`/`_divert` — nơi DUY NHẤT mọi lượt (submit, run_new, resume, recover,
divert) đi qua — gắn `core.turn_budget.TurnDeadline(now + TURN_BUDGET_S, SAFETY_MARGIN_S)` TRƯỚC semaphore (thời gian chờ
hàng đợi tính vào hạn). Contextvar, không vào state/checkpoint: recover nhận hạn mới (khoá D-19 chặn chạy song song).

**Worker không có SVC_EXECUTOR_TOKEN** (quyết định 26/09/2026): `Runner(can_execute=False)` — recover
mà bước kế tiếp là `b17_execute` thì KHÔNG thực thi (không biết hệ thống ngoài đang ở trạng thái nào),
chuyển `S_ESCALATED` E7 "thực thi bị gián đoạn" rồi chạy B20.

**Giới hạn phục hồi** (2b-Q6, Q-B; migration 0005): `recover` tăng `turns.recover_attempts` TRƯỚC khi
chạy lại (dưới khoá ticket) — process chết giữa lượt vẫn bị tính. Vượt `max_recover_attempts` (3):
lượt kẹt ở B20 → audit `finalize_failed_permanent` + đóng lượt (M9 Phase 7 có luật cảnh báo); kẹt ở
node khác → `S_ESCALATED` E9 `recover_exhausted` rồi chạy B20 — TRỪ KHI ticket đã có `transaction_log` `begun` (xét theo
TICKET, mọi lượt — chốt FAIL mục 7 d, soát DỪNG 3b 3h): khi đó E7 `execution_interrupted` + câu "có thể đã gửi lệnh ghi — L2
kiểm trên hệ thống đích trước khi làm tay" (ticket đã có `begun` không bao giờ mang mẫu E9 "xử lý thủ công").

**Lượt `submit` của API chạy nền** (2b-3): API ghi dòng `tickets` + dòng `turns` trong một transaction
rồi giao `run_new(ticket_id, turn_id)` cho task nền. State đầu dựng từ dòng `tickets` (không truyền
qua tham số) nên worker dựng lại được y hệt: process chết giữa lúc commit và checkpoint đầu tiên →
lượt còn mở, snapshot rỗng → `recover` chạy state đầu với CÙNG `turn_id`. `run_new` tới sau khi thread
đã có state (recover chạy trước, hoặc lượt đầu chết giữa chừng) → không làm gì: không bao giờ chạy lại
từ START đè lên thread đang có.

**`wake_parent` sau khi nhả khoá** (2b-Q7, lệch mã giả B20): thread con kết thúc (Phase 5 T20b P6: hoặc dừng ở `clarify_wait`/
`confirm_wait`) → runner đánh thức cha
khi KHÔNG còn giữ khoá con (gọi trong B20 có thể deadlock: con giữ khoá con chờ khoá cha, cha chuyển sự
kiện xuống con). Chỉ là tín hiệu (D-17): lỗi thì log, cha tự đối soát ở `parent_wait` (Phase 5 thêm job
đối soát cha khi mọi con đã có `final_state`).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from langgraph.types import Command, Durability, StateSnapshot

from app.core.clock import Clock
from app.core.ids import new_trace_id, new_turn_id
from app.core.turn_budget import TurnDeadline, bind_turn_deadline
from app.domain.exit_codes import ExitCode
from app.domain.states import S_ESCALATED, S_NEW
from app.executor.txlog import MAY_HAVE_WRITTEN, TxLog
from app.graph.builder import Graph
from app.graph.context import RunContext, bind_run
from app.graph.goto import audit_key, goto
from app.graph.ports import (
    AuditSink,
    EffectStore,
    SpanSink,
    TicketLock,
    TicketReader,
    TicketRow,
    TurnStore,
)
from app.graph.routing import AUDIT, ENTRY

log = logging.getLogger(__name__)

EXECUTE_NODE = "b17_execute"
DURABILITY: Durability = "sync"  # NGHI-3 — xem docstring module
PARENT_WAIT = "parent_wait"
# T20b P6: con kết thúc (None) / dừng chờ người dùng → đánh thức cha. D-77: dừng chờ L1 duyệt cũng là điểm dừng (lượt con KHÔNG lồng
# tới `approval_wait` — vd worker phục hồi lượt con chết giữa B15 — phải đánh thức cha để vòng "chờ duyệt" đi ngay).
# D-104 R2: chờ L1 xác minh dữ kiện cũng vậy (node chỉ có trong đồ thị khi `ENABLE_RISK_REVIEW` bật).
CHILD_STOPS = frozenset({None, "clarify_wait", "confirm_wait", "approval_wait", "risk_review_wait"})
# Worker không biết lời gọi ghi đã tới hệ thống đích hay chưa (có thể có `begun`) → cùng câu chốt với B17 bước 0 (DỪNG 3 3h,
# h15b): L2 không được hiểu là "chưa làm". `reason_detail` giữ `execution_interrupted` (Q-3h-3).
INTERRUPTED_NOTE = f"Thực thi bị gián đoạn (worker không chạy lại B17): {MAY_HAVE_WRITTEN}."
# E11 (soát 12/11, agent 12 L1): `transaction_log` của ticket TRỐNG — chưa lời gọi ghi nào được gửi
NOT_SENT_NOTE = ("Thực thi bị gián đoạn (worker không chạy lại B17) TRƯỚC lời gọi ghi đầu tiên — transaction_log trống, chưa gửi lệnh "
                 "ghi nào; L2 làm tay nếu vẫn cần.")  # fmt: skip
FINALIZE_FAILED = "finalize_failed_permanent"
RECOVER_EXHAUSTED = "recover_exhausted"


@dataclass(frozen=True)
class RunResult:
    ticket_id: str
    turn_id: str
    status: str | None
    waiting_at: str | None  # node đang dừng chờ; None = thread đã kết thúc
    values: Mapping[str, Any]


class Runner:
    def __init__(
        self,
        graph: Graph,
        *,
        lock: TicketLock,
        turns: TurnStore,
        audit: AuditSink,
        effects: EffectStore,
        spans: SpanSink,
        clock: Clock,
        turn_budget_s: float,
        safety_margin_s: float,
        concurrency: int = 8,
        can_execute: bool = True,
        rediagnose_on_new_slot: bool = False,
        recursion_limit: int = 60,
        max_recover_attempts: int = 3,
        tickets: TicketReader | None = None,
        txlog: TxLog,  # BẮT BUỘC (không mặc định "chưa có gì" — fail-open): recover cạn lượt xét `begun` theo ticket
    ) -> None:
        self.graph = graph
        self.audit = audit
        self.clock = clock
        self._lock = lock
        self._turns = turns
        self._effects = effects
        self._spans = spans
        self._sem = asyncio.Semaphore(concurrency)
        self._can_execute = can_execute
        self._rediagnose = rediagnose_on_new_slot
        self._recursion_limit = recursion_limit
        self._max_recover = max_recover_attempts
        self._tickets = tickets
        self._txlog = txlog
        self._turn_budget = timedelta(seconds=turn_budget_s)
        self._margin_s = safety_margin_s
        from app.graph.children import (
            ChildOps,  # import cục bộ: children.py tham chiếu Runner (T20b P4)
        )

        self.children = ChildOps(self)

    # ---- tiện ích -----------------------------------------------------------------------------

    def config(self, ticket_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": ticket_id}, "recursion_limit": self._recursion_limit}

    def hold(self, ticket_id: str) -> Any:
        return self._lock.hold(ticket_id)

    async def terminal_settled(self, snap: StateSnapshot) -> bool:
        """B20 may have persisted final_state before conversation/checkpoint or turn close."""
        if snap.next or not snap.values:
            return False
        turn_id = snap.values.get("turn_id")
        return isinstance(turn_id, str) and bool(turn_id) and not await self._turns.is_open(turn_id)

    async def snapshot(self, ticket_id: str) -> StateSnapshot:
        return await self.graph.aget_state(self.config(ticket_id))

    def _context(self, turn_id: str) -> RunContext:
        return RunContext(
            turn_id=turn_id, trace_id=new_trace_id(), audit=self.audit, effects=self._effects,
            spans=self._spans, clock=self.clock, txlog=self._txlog, rediagnose_on_new_slot=self._rediagnose,
            children=self.children,
        )  # fmt: skip

    def _deadline(self) -> TurnDeadline:
        return TurnDeadline(self.clock.now() + self._turn_budget, self._margin_s)

    async def _result(self, ticket_id: str, turn_id: str) -> RunResult:
        snap = await self.snapshot(ticket_id)
        return RunResult(
            ticket_id=ticket_id, turn_id=turn_id, status=snap.values.get("status"),
            waiting_at=snap.next[0] if snap.next else None, values=snap.values,
        )  # fmt: skip

    # ---- API ----------------------------------------------------------------------------------

    async def submit(
        self,
        ticket_id: str,
        *,
        session_id: str | None,
        redacted_request: str,
        parent_ticket_id: str | None = None,
        raw_screen_hit: Mapping[str, str] | None = None,
    ) -> RunResult:
        async with self._lock.hold(ticket_id):
            turn_id = new_turn_id()
            await self._turns.start(
                turn_id=turn_id, ticket_id=ticket_id, session_id=session_id,
                event_type="submit", at=self.clock.now(),
            )  # fmt: skip
            initial = _initial_state(
                ticket_id, turn_id, session_id=session_id, redacted_request=redacted_request,
                parent_ticket_id=parent_ticket_id,
            )  # fmt: skip
            if raw_screen_hit is not None:  # D-92
                initial = {**initial, "raw_screen_hit": dict(raw_screen_hit)}
            result = await self._run(ticket_id, turn_id, initial)
        await self.after_turn(result)
        return result

    async def run_new(
        self, ticket_id: str, turn_id: str, *, follows_ticket_id: str | None = None, prior_hint: str | None = None,
        raw_screen_hit: Mapping[str, str] | None = None,
    ) -> RunResult | None:  # fmt: skip
        """Lượt `submit` mà API đã ghi (`tickets.create`): chạy state đầu dựng từ dòng `tickets`.
        Lượt đã đóng, hoặc thread đã có state → None (worker đã phục hồi / lượt đang dở).
        Q13b (D-79): `follows_ticket_id` + `prior_hint` (một dòng gợi ý dựng từ cột đóng của ticket cũ — `session_memory`) vào state đầu;
        worker phục hồi lượt chết TRƯỚC checkpoint đầu dựng lại từ dòng `tickets` → mất gợi ý (ticket chạy như ticket thường — giới hạn)."""
        async with self._lock.hold(ticket_id):
            if not await self._turns.is_open(turn_id):
                return None
            snap = await self.snapshot(ticket_id)
            if snap.values:
                return None  # không chạy lại từ START đè lên thread đang có
            if await self._unstarted_child(ticket_id, turn_id):
                return None
            extra: dict[str, Any] = {}
            if follows_ticket_id is not None:
                extra |= {"follows_ticket_id": follows_ticket_id, "prior_hint": prior_hint}
            if raw_screen_hit is not None:  # D-92: chỉ mã mẫu + nhóm; worker phục hồi lượt chết trước checkpoint đầu thì mất (B2 vẫn so bản che)
                extra["raw_screen_hit"] = dict(raw_screen_hit)
            result = await self._run_initial(ticket_id, turn_id, extra=extra or None)
        await self.after_turn(result)
        return result

    async def _row(self, ticket_id: str) -> TicketRow:
        if self._tickets is None:
            raise RuntimeError("Runner không có TicketReader — không dựng được state đầu")
        row = await self._tickets.get(ticket_id)
        if row is None:
            raise LookupError(f"không có dòng tickets {ticket_id}")
        return row

    async def final_state(self, ticket_id: str) -> str | None:
        """`tickets.final_state` trong DB (không có TicketReader / không có dòng → None). Dùng khi snapshot rỗng để phân biệt ticket
        CHƯA chạy lượt đầu với ticket ĐÃ kết thúc mà checkpoint bị job hạn giữ dọn (lô Q7, nợ 39)."""
        if self._tickets is None:
            return None
        row = await self._tickets.get(ticket_id)
        return row.final_state if row is not None else None

    async def _unstarted_child(self, ticket_id: str, turn_id: str) -> bool:
        """T20b P4: ticket CON chưa có thread → đóng lượt, không chạy gì (không bao giờ chạy con từ B1) — khởi động con là việc của
        cha (`parent_wait` → `ChildOps.start_missing`, một đường code). Gọi khi đang giữ khoá và snapshot rỗng."""
        if (await self._row(ticket_id)).parent_ticket_id is None:
            return False
        await self._turns.end(turn_id, self.clock.now())
        return True

    async def _run_initial(self, ticket_id: str, turn_id: str, extra: Mapping[str, Any] | None = None) -> RunResult:
        row = await self._row(ticket_id)
        return await self._run(ticket_id, turn_id, {**_state_from_row(row, turn_id), **(extra or {})})

    async def resume(
        self, ticket_id: str, event: Mapping[str, Any], *, session_id: str | None = None
    ) -> RunResult:
        async with self._lock.hold(ticket_id):
            result = await self.resume_locked(ticket_id, event, session_id=session_id)
        await self.after_turn(result)
        return result

    async def resume_locked(
        self, ticket_id: str, event: Mapping[str, Any], *, session_id: str | None = None
    ) -> RunResult:
        turn_id = new_turn_id()
        await self._turns.start(
            turn_id=turn_id, ticket_id=ticket_id, session_id=session_id, event_type="resume",
            at=self.clock.now(),
        )  # fmt: skip
        return await self._run(
            ticket_id, turn_id, Command(resume=dict(event), update={"turn_id": turn_id})
        )

    async def recover(self, ticket_id: str, turn_id: str) -> RunResult | None:
        """Chạy tiếp lượt dở dang từ checkpoint cuối, giữ `turn_id`. Lượt đã đóng → None.

        Tăng `recover_attempts` TRƯỚC khi chạy (dưới khoá) — vượt giới hạn thì `_give_up`."""
        async with self._lock.hold(ticket_id):
            if not await self._turns.is_open(turn_id):
                return None  # lượt kia đã xong trong lúc ta chờ khoá
            attempts = await self._turns.bump_recover_attempts(turn_id)
            if attempts is None:
                return None
            snap = await self.snapshot(ticket_id)
            node = _pending(snap)
            if not snap.values and await self.final_state(ticket_id) is not None:
                # Q7 / nợ 39: ticket ĐÃ kết thúc mà checkpoint đã bị dọn — đóng lượt, KHÔNG chạy graph từ START (sẽ dựng lại ticket
                # "mới" từ câu yêu cầu cũ và có thể làm lại việc).
                log.warning("ticket %s đã kết thúc, checkpoint đã dọn — đóng lượt %s, không chạy lại", ticket_id, turn_id)
                await self._turns.end(turn_id, self.clock.now())
                return await self._result(ticket_id, turn_id)
            if not snap.values and await self._unstarted_child(ticket_id, turn_id):
                return None
            if not snap.values and attempts <= self._max_recover:
                # chết sau `tickets.create`, trước checkpoint đầu: chạy state đầu, GIỮ turn_id
                result = await self._run_initial(ticket_id, turn_id)
            elif not snap.values:  # cạn lượt mà thread CHƯA từng có checkpoint (chết ở B1 mỗi lần)
                result = await self._give_up_before_checkpoint(ticket_id, turn_id, attempts)
            elif node is None:  # thread đã kết thúc, chỉ chưa kịp đóng turn
                await self._turns.end(turn_id, self.clock.now())
                result = await self._result(ticket_id, turn_id)
            elif attempts > self._max_recover:
                result = await self._give_up(ticket_id, turn_id, snap, node, attempts)
            elif not self._can_execute and node == EXECUTE_NODE:
                begun = await self._txlog.has_begun(ticket_id)  # E11 (soát 12/11): txlog trống → nói đúng "chưa gửi lệnh ghi"
                result = await self._divert(
                    ticket_id, turn_id, snap.values, as_node=EXECUTE_NODE, step="B17",
                    event="execution_interrupted", exit_code=ExitCode.E7.value,
                    escalation_note=INTERRUPTED_NOTE if begun else NOT_SENT_NOTE,
                    escalation_reason_detail="execution_interrupted",
                )  # fmt: skip
            else:
                result = await self._run(ticket_id, turn_id, None)
        await self.after_turn(result)
        return result

    async def _give_up_before_checkpoint(
        self, ticket_id: str, turn_id: str, attempts: int
    ) -> RunResult:
        """Không để ticket biến mất (2b-Q6): dựng state đầu từ dòng `tickets` rồi bẻ thẳng sang
        `S_ESCALATED` E9 `recover_exhausted` → B20 (`finalize_once`, escalation, tin người dùng) —
        cùng đường với E9 `recover_exhausted` ở node khác, chỉ khác là phải tự gieo state."""
        log.error("ticket %s: lượt %s chưa tạo được checkpoint sau %d lần phục hồi — E9",
                  ticket_id, turn_id, attempts - 1)  # fmt: skip
        values = _state_from_row(await self._row(ticket_id), turn_id)
        if await self._txlog.has_begun(ticket_id):  # không thể xảy ra (B17 chạy sau nhiều checkpoint) — vẫn chặn
            return await self._divert(
                ticket_id, turn_id, values, seed=True, as_node=ENTRY, step="runner",
                event=RECOVER_EXHAUSTED, exit_code=ExitCode.E7.value,
                escalation_reason_detail="execution_interrupted",
                escalation_note=f"Phục hồi lượt thất bại {attempts - 1} lần sau khi transaction_log đã có begun: "
                                f"{MAY_HAVE_WRITTEN}.",
                audit_detail={"recover_attempts": attempts - 1, "node": ENTRY, "no_checkpoint": True, "begun": True},
            )  # fmt: skip
        return await self._divert(
            ticket_id, turn_id, values, seed=True, as_node=ENTRY, step="runner",
            event=RECOVER_EXHAUSTED, exit_code=ExitCode.E9.value,
            escalation_reason_detail=RECOVER_EXHAUSTED,
            escalation_note=f"Phục hồi lượt thất bại {attempts - 1} lần trước checkpoint đầu tiên",
            audit_detail={"recover_attempts": attempts - 1, "node": ENTRY, "no_checkpoint": True},
        )  # fmt: skip

    async def _give_up(
        self, ticket_id: str, turn_id: str, snap: StateSnapshot, node: str, attempts: int
    ) -> RunResult:
        log.error("ticket %s: lượt %s kẹt ở %s sau %d lần phục hồi — ngừng thử",
                  ticket_id, turn_id, node, attempts - 1)  # fmt: skip
        if node != AUDIT and await self._txlog.has_begun(ticket_id):  # chốt FAIL mục 7 (d): theo ticket, mọi lượt
            return await self._divert(
                ticket_id, turn_id, snap.values, as_node=node, step="runner", event=RECOVER_EXHAUSTED,
                exit_code=ExitCode.E7.value, escalation_reason_detail="execution_interrupted",
                escalation_note=f"Phục hồi lượt thất bại {attempts - 1} lần tại {node} sau khi transaction_log đã có begun: "
                                f"{MAY_HAVE_WRITTEN}.",
                audit_detail={"recover_attempts": attempts - 1, "node": node, "begun": True},
            )  # fmt: skip
        if node != AUDIT:
            return await self._divert(
                ticket_id, turn_id, snap.values, as_node=node, step="runner", event=RECOVER_EXHAUSTED,
                exit_code=ExitCode.E9.value, escalation_reason_detail=RECOVER_EXHAUSTED,
                escalation_note=f"Phục hồi lượt thất bại {attempts - 1} lần tại {node}",
                audit_detail={"recover_attempts": attempts - 1, "node": node},
            )  # fmt: skip
        status = snap.values.get("status")
        loop_seq = int(snap.values.get("reasoning_loops", 0) or 0)
        await self.audit.record({
            "ticket_id": ticket_id, "turn_id": turn_id, "loop_seq": loop_seq,
            "idempotency_key": audit_key(ticket_id, "B20", FINALIZE_FAILED, turn_id, loop_seq),
            "step": "B20", "event": FINALIZE_FAILED, "from_status": status, "to_status": status,
            "exit_code": snap.values.get("exit_code"), "created_at": self.clock.now(),
            "detail": {
                "recover_attempts": attempts - 1, "max_recover_attempts": self._max_recover,
                "node": node, "hint": "xem audit unhandled_exception / span node:b20_audit cùng turn_id",
            },
        })  # fmt: skip
        await self._turns.end(turn_id, self.clock.now())
        return await self._result(ticket_id, turn_id)

    # ---- ticket con → cha (D-17) --------------------------------------------------------------

    async def after_turn(self, result: RunResult) -> None:
        """Gọi SAU khi nhả khoá ticket (2b-Q7). Thread con đã kết thúc, dừng chờ người dùng (`clarify_wait`/`confirm_wait` — T20b P6,
        P1 §6.1) HOẶC dừng chờ L1 duyệt (`approval_wait` — D-77) → đánh thức cha."""
        parent = result.values.get("parent_ticket_id")
        if result.waiting_at not in CHILD_STOPS or not parent:
            return
        try:
            await self.wake_parent(parent)
        except Exception:  # chỉ là tín hiệu — cha tự đối soát ở parent_wait
            log.exception("không đánh thức được ticket cha %s", parent)

    async def wake_parent(self, parent_id: str) -> RunResult | None:
        """Chỉ là tín hiệu (D-17): cha đang ở `parent_wait` → đánh thức; không thì không làm gì và
        KHÔNG ghi `late_event` — cha tự đối soát từ DB khi tới `parent_wait`."""
        async with self._lock.hold(parent_id):
            snap = await self.snapshot(parent_id)
            if snap.next != (PARENT_WAIT,):
                return None
            result = await self.resume_locked(parent_id, {"kind": "wake"})
        await self.after_turn(result)
        return result

    # ---- lõi ----------------------------------------------------------------------------------

    async def _run(self, ticket_id: str, turn_id: str, graph_input: Any) -> RunResult:
        cfg = self.config(ticket_id)
        with bind_turn_deadline(self._deadline()):  # trước semaphore: chờ hàng đợi cũng tính vào hạn
            await self._invoke(ticket_id, turn_id, graph_input, cfg)
        await self._turns.end(turn_id, self.clock.now())
        return await self._result(ticket_id, turn_id)

    async def _invoke(self, ticket_id: str, turn_id: str, graph_input: Any, cfg: RunnableConfig) -> None:
        async with self._sem:
            with bind_run(self._context(turn_id)):
                await self.invoke_bound(ticket_id, graph_input)

    async def invoke_bound(self, ticket_id: str, graph_input: Any) -> None:
        """`ainvoke` trong RunContext ĐÃ gắn (lượt thường qua `_invoke`; lượt con lồng qua `run_nested_locked`)."""
        cfg = self.config(ticket_id)
        try:
            await self.graph.ainvoke(graph_input, cfg, durability=DURABILITY)
        except GraphRecursionError:
            log.error("ticket %s vượt recursion_limit → E9", ticket_id)
            snap = await self.graph.aget_state(cfg)
            await self._divert_bound(
                ticket_id, snap.values, as_node=snap.next[0] if snap.next else AUDIT,
                step="runner", event="recursion_limit", exit_code=ExitCode.E9.value,
                escalation_note="Vượt giới hạn số bước của graph (recursion_limit)",
            )  # fmt: skip

    async def run_nested_locked(
        self, ticket_id: str, *, event_type: str, session_id: str | None, work: Callable[[str], Awaitable[None]]
    ) -> RunResult:
        """Lượt LỒNG của ticket con trong lượt của cha (T20b P4, P8; TQ-3) — gọi khi ĐANG giữ khoá CON (cha giữ khoá cha): dòng
        `turns` mới, `RunContext` + hạn lượt MỚI, KHÔNG lấy `Semaphore` (cha đang giữ một chỗ), KHÔNG `after_turn` (cha tự đối soát
        ngay sau — tránh deadlock 2b-Q7). `work(turn_id)` chạy graph của con. Lỗi nổi ra ngoài → lượt con để MỞ (worker phục hồi)."""
        turn_id = new_turn_id()
        await self._turns.start(
            turn_id=turn_id, ticket_id=ticket_id, session_id=session_id, event_type=event_type, at=self.clock.now()
        )
        with bind_turn_deadline(self._deadline()), bind_run(self._context(turn_id)):
            await work(turn_id)
        await self._turns.end(turn_id, self.clock.now())
        return await self._result(ticket_id, turn_id)

    async def _divert(
        self, ticket_id: str, turn_id: str, values: Mapping[str, Any], **kwargs: Any
    ) -> RunResult:
        with bind_turn_deadline(self._deadline()):
            async with self._sem:
                with bind_run(self._context(turn_id)):
                    await self._divert_bound(ticket_id, values, **kwargs)
        await self._turns.end(turn_id, self.clock.now())
        return await self._result(ticket_id, turn_id)

    async def _divert_bound(
        self, ticket_id: str, values: Mapping[str, Any], *, as_node: str, step: str, event: str,
        audit_detail: Mapping[str, Any] | None = None, seed: bool = False, **fields: Any,
    ) -> None:  # fmt: skip
        """Bẻ luồng sang S_ESCALATED → B20 mà không chạy node kế tiếp. Vẫn qua goto() (audit).
        `seed=True`: thread chưa có checkpoint — ghi cả state đầu (`values`) cùng phần cập nhật."""
        cfg = self.config(ticket_id)
        update = await goto(
            values, S_ESCALATED, next_node=AUDIT, step=step, event=event,
            audit_detail=audit_detail, **fields,
        )  # fmt: skip
        await self.graph.aupdate_state(cfg, {**values, **update} if seed else update, as_node=as_node)
        await self.graph.ainvoke(None, cfg, durability=DURABILITY)


def _pending(snap: StateSnapshot) -> str | None:
    """Node còn dở của lượt; None = thread đã kết thúc. `snap.next` bỏ task đã có write — node chờ vừa resume (write
    `__resume__`) mà `Exception` nổi ra ngoài không có trong `next` nhưng vẫn nằm trong `snap.tasks` (kèm `error`), và
    `ainvoke(None)` chạy lại nó với đúng giá trị resume (Việc treo 21 — xem docstring module)."""
    if snap.next:
        return snap.next[0]
    return snap.tasks[0].name if snap.tasks else None


def _initial_state(
    ticket_id: str,
    turn_id: str,
    *,
    session_id: str | None,
    redacted_request: str,
    parent_ticket_id: str | None,
) -> dict[str, Any]:
    return {
        "ticket_id": ticket_id, "parent_ticket_id": parent_ticket_id, "is_parent": False,
        "children": [], "session_id": session_id, "turn_id": turn_id,
        "redacted_request": redacted_request, "conversation": [], "status": S_NEW,
        "clarification_turns": 0, "reasoning_loops": 0, "off_topic_streak": 0,
    }  # fmt: skip


def _state_from_row(row: TicketRow, turn_id: str) -> dict[str, Any]:
    return _initial_state(
        row.ticket_id, turn_id, session_id=row.session_id, redacted_request=row.redacted_request,
        parent_ticket_id=row.parent_ticket_id,
    )  # fmt: skip
