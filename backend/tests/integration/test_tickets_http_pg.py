"""Route ticket / duyệt trên Postgres 16 thật (2b-3): `create_app` + auth SQL + runtime SQL
(`AsyncPostgresSaver`, `pg_advisory_lock`), AD giả, FakeClock. Kiểm dữ liệu ghi xuống bảng.

Cổng 2 qua HTTP: tạo → chờ duyệt → ĐÓNG app, mở app mới cùng DB → quyết định → xác nhận → S_RESOLVED.
Database riêng (dòng audit/security_events append-only, không xoá được giữa các test).
"""

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from alembic import command
from app.core.clock import FakeClock
from app.db.runtime import SqlDeadlineStore, SqlTurnStore
from app.db.tickets import NewTicket, SqlTicketStore, TicketRow
from app.domain.states import (
    S_CLARIFYING,
    S_CONFIRMING,
    S_ESCALATED,
    S_PENDING_APPROVAL,
    S_RESOLVED,
)
from app.graph.fakes import FakeScenario
from app.graph.worker_jobs import WorkerJobs
from app.main import create_app
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from tests.fakes.auth import EPOCH, FakeIdentityProvider, seed_ad_users
from tests.fakes.desk import MASK, SECRET, MaskingGuard, ad_directory
from tests.fakes.graph import Crash
from tests.fakes.identity import FakeAd, ad_user
from tests.integration import _crash_after_ticket_create
from tests.integration.graph_pg import (
    REQUESTER,
    SESSION,
    open_pg_runtime,
    pg_runtime_factory,
    scalar,
    seed_users,
)
from tests.integration.pg import PgUrls, alembic_config, fresh_database
from tests.integration.scan import scannable_columns, tables_containing
from tests.unit.auth_helpers import BASE_URL, auth_settings

SLA = timedelta(minutes=30)
CANARY = "CANARY-khong-bi-che"  # chuỗi KHÔNG phải bí mật: phép quét phải thấy nó (đối chứng)


@pytest.fixture(scope="module")
def db(pg: PgUrls) -> Iterator[PgUrls]:
    with fresh_database(pg) as fresh:
        command.upgrade(alembic_config(fresh), "head")
        yield fresh


@pytest_asyncio.fixture
async def rw(db: PgUrls) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(db.role("app_rw"))
    yield engine
    await engine.dispose()


@dataclass
class PgDesk:
    app: FastAPI
    client: httpx.AsyncClient
    clock: FakeClock

    async def token(self, username: str) -> dict[str, str]:
        r = await self.client.post("/api/auth/login", json={"username": username, "password": "Demo@2026!"})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    async def drain(self) -> None:
        await self.app.state.background.drain()

    async def create(self, headers: dict[str, str], text_: str = "VPN lỗi") -> str:
        r = await self.client.post("/api/tickets", json={"text": text_}, headers=headers)
        assert r.status_code == 202, r.text
        await self.drain()
        return str(r.json()["ticket_id"])

    async def status(self, ticket: str, headers: dict[str, str]) -> Any:
        r = await self.client.get(f"/api/tickets/{ticket}", headers=headers)
        assert r.status_code == 200, r.text
        return r.json()

    def worker(self, engine: AsyncEngine) -> WorkerJobs:
        runner = self.app.state.desk.runner
        return WorkerJobs(runner, SqlDeadlineStore(engine), SqlTurnStore(engine))


@asynccontextmanager
async def pg_desk(
    db: PgUrls, clock: FakeClock, *, scenario: FakeScenario | None = None,
    approver_id: str | None = "l1_01",
) -> AsyncIterator[PgDesk]:  # fmt: skip
    url = db.role("app_rw")
    settings = auth_settings(database_url=url, fake_approver_id=approver_id)
    ad = ad_directory(seed_ad_users())
    app = create_app(
        settings, health_checks={}, idp=FakeIdentityProvider(), clock=clock, guard=MaskingGuard(),
        runtime=pg_runtime_factory(url, clock=clock, ad=ad, scenario=scenario, approver_id=approver_id),
    )  # fmt: skip
    transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 50000))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        assert app.state.runtime_status == "up"
        yield PgDesk(app, client, clock)
        await app.state.background.drain()


async def _late_rows(rw: AsyncEngine, ticket: str) -> list[Any]:
    async with rw.connect() as conn:
        rows = await conn.execute(
            text("SELECT detail FROM audit_logs WHERE ticket_id=:t AND event='late_event'"), {"t": ticket}
        )
        return [r.detail for r in rows]


# ---- Cổng 2 qua HTTP + created_at từ Clock (S2) ----------------------------------------------


@pytest.mark.asyncio
async def test_full_flow_restart_duration_300s_pg(db: PgUrls, rw: AsyncEngine) -> None:
    clock = FakeClock(EPOCH)
    async with pg_desk(db, clock) as d:
        l1 = await d.token("ha.lt")  # người duyệt giả phải có dòng users (Q4)
        an = await d.token("an.nv")
        ticket = await d.create(an)
        assert (await d.status(ticket, an))["status"] == S_PENDING_APPROVAL
    assert await scalar(rw, "SELECT created_at = :e FROM tickets WHERE ticket_id=:t", t=ticket, e=EPOCH)

    clock.advance(timedelta(seconds=300))
    async with pg_desk(db, clock) as d:  # "khởi động lại backend": app + runtime mới, cùng DB
        l1, an = await d.token("ha.lt"), await d.token("an.nv")
        aid = await scalar(rw, "SELECT approval_id FROM approvals WHERE ticket_id=:t", t=ticket)
        r = await d.client.post(f"/api/approvals/{aid}/decision", json={"decision": "approved"}, headers=l1)
        assert r.status_code == 202
        await d.drain()
        assert (await d.status(ticket, an))["status"] == S_CONFIRMING
        r = await d.client.post(f"/api/tickets/{ticket}/confirm", json={"confirmed": True}, headers=an)
        assert r.status_code == 202
        await d.drain()
        assert (await d.status(ticket, an))["status"] == S_RESOLVED
    async with rw.connect() as conn:
        row = (await conn.execute(text(
            "SELECT final_state, close_reason, total_duration_seconds FROM tickets WHERE ticket_id=:t"),
            {"t": ticket})).one()  # fmt: skip
        approval = (await conn.execute(text(
            "SELECT status, decided_by FROM approvals WHERE ticket_id=:t"), {"t": ticket})).one()  # fmt: skip
        point8 = await conn.execute(text(
            "SELECT total_duration_seconds FROM audit_logs WHERE ticket_id=:t AND event='closed'"),
            {"t": ticket})  # fmt: skip
    assert tuple(row) == (S_RESOLVED, "resolved_user_confirmed", 300)
    assert tuple(approval) == ("approved", "l1_01")
    assert [p[0] for p in point8] == [300]


# ---- Sự kiện muộn ở 3 trạng thái chờ ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("plan", "route", "body", "status"), [
    ({}, "messages", {"text": "x"}, S_PENDING_APPROVAL),
    ({"b11_slots": "missing"}, "confirm", {"confirmed": True}, S_CLARIFYING),
    ({"b12_assess": "auto"}, "messages", {"text": "x"}, S_CONFIRMING),
])  # fmt: skip
async def test_late_events_pg(
    db: PgUrls, rw: AsyncEngine, plan: dict[str, str], route: str, body: Any, status: str
) -> None:
    clock = FakeClock(EPOCH)
    async with pg_desk(db, clock, scenario=FakeScenario().plan_all(**plan)) as d:
        await d.token("ha.lt")
        an = await d.token("an.nv")
        ticket = await d.create(an)
        assert (await d.status(ticket, an))["status"] == status
        r = await d.client.post(f"/api/tickets/{ticket}/{route}", json=body, headers=an)
        assert r.status_code == 409
        assert (await d.status(ticket, an))["status"] == status
    [late] = await _late_rows(rw, ticket)
    assert (late["actual_status"], late["source"]) == (status, "user")


# ---- Bấm muộn trước chu kỳ quét (Q2, S5) ----------------------------------------------------


@pytest.mark.asyncio
async def test_late_click_before_scan_pg(db: PgUrls, rw: AsyncEngine) -> None:
    clock = FakeClock(EPOCH)
    async with pg_desk(db, clock) as d:
        await d.token("ha.lt")
        an = await d.token("an.nv")
        ticket = await d.create(an)
        aid = await scalar(rw, "SELECT approval_id FROM approvals WHERE ticket_id=:t", t=ticket)
        clock.advance(SLA + timedelta(seconds=1))
        l1 = await d.token("ha.lt")
        r = await d.client.post(f"/api/approvals/{aid}/decision", json={"decision": "approved"}, headers=l1)
        assert r.status_code == 409
        [late] = await _late_rows(rw, ticket)
        assert (late["reason"], late["approval_id"], late["clicked_by"]) == ("expired", str(aid), "l1_01")
        assert await scalar(rw, "SELECT status FROM approvals WHERE approval_id=:a", a=aid) == "pending"
        report = await d.worker(rw).scan_deadlines()
        # DB dùng chung cả module: phiếu pending của test khác cũng quá hạn → không đếm tổng, kiểm
        # đúng ticket/phiếu của test này ở dưới
        assert report.delivered >= 1 and report.failed == 0
    assert await scalar(rw, "SELECT status FROM approvals WHERE approval_id=:a", a=aid) == "timeout"
    assert await scalar(rw, "SELECT exit_code FROM tickets WHERE ticket_id=:t", t=ticket) == "E6"


# ---- IDOR (S6) -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_idor_pg(db: PgUrls) -> None:
    async with pg_desk(db, FakeClock(EPOCH)) as d:
        await d.token("ha.lt")
        an, binh = await d.token("an.nv"), await d.token("binh.tt")
        ticket = await d.create(an)
        own = await d.create(binh)
        other = await d.client.get(f"/api/tickets/{ticket}", headers=binh)
        missing = await d.client.get(f"/api/tickets/{uuid4()}", headers=binh)
        assert (other.status_code, other.json()) == (missing.status_code, missing.json()) == (
            404, {"detail": "not_found"})  # fmt: skip
        # mỗi người đọc được ĐÚNG ticket của mình (bắt cả `get` trả nhầm dòng)
        for who, tid in ((an, ticket), (binh, own)):
            r = await d.client.get(f"/api/tickets/{tid}", headers=who)
            assert (r.status_code, r.json()["ticket_id"]) == (200, tid)


# ---- P3 "Gần đây": GET /api/tickets — danh sách ticket CỦA CHÍNH người gọi ----------------------
# DB dùng chung cả module (ticket của test khác còn đó) → không đòi danh sách ĐÚNG bằng, mà: ticket vừa tạo đứng đầu đúng thứ tự,
# và MỌI dòng trả về đều thuộc người gọi + là ticket gốc (đối chiếu bảng `tickets`).


async def _owner_rows(rw: AsyncEngine, ids: list[str]) -> set[tuple[str, str | None]]:
    async with rw.connect() as conn:
        rows = await conn.execute(
            text("SELECT requester_id, parent_ticket_id FROM tickets WHERE ticket_id = ANY(:ids)"), {"ids": ids}
        )
        return {(r.requester_id, r.parent_ticket_id) for r in rows}


@pytest.mark.asyncio
async def test_list_own_tickets_http_pg(db: PgUrls, rw: AsyncEngine) -> None:
    clock = FakeClock(EPOCH + timedelta(days=400))  # mới hơn mọi ticket của test khác trong module
    async with pg_desk(db, clock) as d:
        await d.token("ha.lt")
        an, binh, l1 = await d.token("an.nv"), await d.token("binh.tt"), await d.token("ha.lt")
        a1 = await d.create(an, "VPN lỗi của An")
        clock.advance(timedelta(minutes=1))
        b1 = await d.create(binh, "Outlook lỗi của Bình")
        clock.advance(timedelta(minutes=1))
        a2 = await d.create(an, f"Zoom lỗi, mật khẩu là {SECRET}")
        clock.advance(timedelta(minutes=1))
        # con mới nhất nhưng KHÔNG được vào danh sách
        await SqlTicketStore(rw).create_child(
            f"{a2}-1", parent_id=a2, redacted_request="cài Zoom", created_at=clock.now(), intents=2, intent_type="software",
        )  # fmt: skip

        r = await d.client.get("/api/tickets", headers=an)
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        ids = [i["ticket_id"] for i in items]
        assert ids[:2] == [a2, a1] and b1 not in ids and f"{a2}-1" not in ids
        assert await _owner_rows(rw, ids) == {("nv001", None)}
        assert SECRET not in r.text and MASK in items[0]["request_text"]
        assert set(items[0]) == {"ticket_id", "request_text", "final_state", "exit_code", "created_at", "closed_at", "settled", "display_status"}

        for who, owner, mine in ((binh, "nv002", b1), (l1, "l1_01", None)):  # l1 có ticket:read:any — vẫn chỉ của mình
            got = [i["ticket_id"] for i in (await d.client.get("/api/tickets", headers=who)).json()["items"]]
            assert a1 not in got and a2 not in got
            assert mine is None or got[0] == mine
            assert got == [] or await _owner_rows(rw, got) == {(owner, None)}

        assert [i["ticket_id"] for i in (await d.client.get("/api/tickets?limit=1", headers=an)).json()["items"]] == [a2]
        bad = await d.client.get("/api/tickets?limit=51", headers=an)
        assert (bad.status_code, bad.json()) == (422, {"error": "invalid_request", "fields": ["query.limit"]})
        assert (await d.client.get("/api/tickets")).status_code == 401


@pytest.mark.asyncio
async def test_list_own_store_order_limit_pg(rw: AsyncEngine) -> None:
    """`SqlTicketStore.list_own`: chỉ `requester_id`, chỉ gốc, `created_at DESC, ticket_id DESC`, `LIMIT`."""
    me, other = f"u-{uuid4().hex[:8]}", f"u-{uuid4().hex[:8]}"
    async with rw.begin() as conn:
        await conn.execute(text("INSERT INTO users (user_id, username, role) VALUES (:a, :a, 'employee'), (:b, :b, 'employee')"),
                           {"a": me, "b": other})  # fmt: skip
    store, at, sfx = SqlTicketStore(rw), EPOCH, uuid4().hex[:6]
    plan = [("tk-l-a", me, at), ("tk-l-c", me, at + SLA), ("tk-l-b", me, at + SLA), ("tk-l-o", other, at + 2 * SLA)]
    for tid, who, when in plan:
        await store.create(
            NewTicket(ticket_id=f"{tid}-{sfx}", requester_id=who, requester_role="employee", requester_dept=None,
                      session_id=None, redacted_request="VPN lỗi", created_at=when),
            turn_id=f"turn-{tid}-{sfx}",
        )  # fmt: skip
    await store.create_child(f"tk-l-a-{sfx}-1", parent_id=f"tk-l-a-{sfx}", redacted_request="con",
                             created_at=at + 3 * SLA, intents=2, intent_type="software")  # fmt: skip
    rows = await store.list_own(me, 50)
    assert [r.ticket_id for r in rows] == [f"tk-l-c-{sfx}", f"tk-l-b-{sfx}", f"tk-l-a-{sfx}"]  # cùng giờ → id lớn trước
    assert all(isinstance(r, TicketRow) and r.requester_id == me and r.parent_ticket_id is None for r in rows)
    assert rows[0].created_at.utcoffset() == timedelta(0)
    assert [r.ticket_id for r in await store.list_own(me, 2)] == [f"tk-l-c-{sfx}", f"tk-l-b-{sfx}"]
    assert await store.list_own(f"u-{uuid4().hex[:8]}", 20) == []


# ---- P3 menu ⋯ "Xóa" = ẩn khỏi "Gần đây" (POST /api/tickets/{id}/hide, bảng `ticket_hidden` — migration 0014) ----------------


async def _count(rw: AsyncEngine, sql: str, **params: Any) -> int:
    async with rw.connect() as conn:
        return int((await conn.execute(text(sql), params)).scalar_one())


KEEP_TABLES = ("approvals", "escalations", "turns", "transaction_log", "side_effects")  # ẩn không xoá/thêm dòng nào ở đây


async def _row_json(rw: AsyncEngine, ticket_id: str) -> str | None:
    async with rw.connect() as conn:
        value = (await conn.execute(text("SELECT row_to_json(t)::text FROM tickets t WHERE ticket_id = :t"), {"t": ticket_id})).scalar()
        return None if value is None else str(value)


@pytest.mark.asyncio
async def test_hide_from_recent_http_pg(db: PgUrls, rw: AsyncEngine) -> None:
    clock = FakeClock(EPOCH + timedelta(days=500))  # mới hơn mọi ticket của test khác trong module
    async with pg_desk(db, clock) as d:
        an, binh, l1 = await d.token("an.nv"), await d.token("binh.tt"), await d.token("ha.lt")
        a1 = await d.create(an, "VPN lỗi của An")
        clock.advance(timedelta(minutes=1))
        a2 = await d.create(an, "Zoom lỗi của An")
        clock.advance(timedelta(minutes=1))
        a3 = await d.create(an, "Outlook lỗi của An")
        clock.advance(timedelta(minutes=1))
        b1 = await d.create(binh, "Máy in lỗi của Bình")
        detail_before = {k: v for k, v in (await d.status(a2, an)).items() if k != "server_now"}
        audit_before = await _count(rw, "SELECT count(*) FROM audit_logs WHERE ticket_id = :t", t=a2)
        others_before = [await _count(rw, f"SELECT count(*) FROM {t} WHERE ticket_id = :t", t=a2) for t in KEEP_TABLES]
        ticket_before = await _row_json(rw, a2)

        hide_at = clock.now()
        for _ in range(2):  # idempotent: lần 2 vẫn 204, vẫn 1 dòng
            r = await d.client.post(f"/api/tickets/{a2}/hide", headers=an)
            assert (r.status_code, r.content) == (204, b"")
        ids = [i["ticket_id"] for i in (await d.client.get("/api/tickets", headers=an)).json()["items"]]
        assert ids[:2] == [a3, a1] and a2 not in ids  # các mục còn lại giữ thứ tự
        async with rw.connect() as conn:
            rows = (await conn.execute(text("SELECT user_id, hidden_at FROM ticket_hidden WHERE ticket_id = :t"), {"t": a2})).all()
        assert [(r.user_id, r.hidden_at) for r in rows] == [("nv001", hide_at)]  # giờ từ Clock của app

        # không xoá gì: ticket + audit còn nguyên; chi tiết đọc được, KHÔNG đổi; IT vẫn xem được
        assert await _count(rw, "SELECT count(*) FROM audit_logs WHERE ticket_id = :t", t=a2) == audit_before
        assert ticket_before is not None and await _row_json(rw, a2) == ticket_before
        assert [await _count(rw, f"SELECT count(*) FROM {t} WHERE ticket_id = :t", t=a2) for t in KEEP_TABLES] == others_before
        assert {k: v for k, v in (await d.status(a2, an)).items() if k != "server_now"} == detail_before
        assert (await d.status(a2, l1))["ticket_id"] == a2

        # người khác: danh sách không đổi; ẩn hộ ticket người khác / id không có → cùng 404
        assert (await d.client.get("/api/tickets", headers=binh)).json()["items"][0]["ticket_id"] == b1
        for who in (binh, l1):
            foreign = await d.client.post(f"/api/tickets/{a1}/hide", headers=who)
            missing = await d.client.post(f"/api/tickets/{uuid4()}/hide", headers=who)
            assert (foreign.status_code, foreign.json()) == (missing.status_code, missing.json()) == (404, {"detail": "not_found"})
        assert a1 in [i["ticket_id"] for i in (await d.client.get("/api/tickets", headers=an)).json()["items"]]
        assert await _count(rw, "SELECT count(*) FROM ticket_hidden WHERE ticket_id = :t", t=a1) == 0

        # đăng nhập lại (phiên mới) → vẫn ẩn
        again = await d.token("an.nv")
        assert a2 not in [i["ticket_id"] for i in (await d.client.get("/api/tickets", headers=again)).json()["items"]]
        assert (await d.client.post(f"/api/tickets/{a1}/hide")).status_code == 401


@pytest.mark.asyncio
async def test_hide_store_filters_before_limit_pg(rw: AsyncEngine) -> None:
    """`SqlTicketStore.hide` (INSERT … ON CONFLICT DO NOTHING) + `list_own` loại ticket người đó đã ẩn TRƯỚC `LIMIT`; ẩn của người
    khác (dòng `ticket_hidden` khác `user_id`) không ảnh hưởng."""
    me, other = f"u-{uuid4().hex[:8]}", f"u-{uuid4().hex[:8]}"
    async with rw.begin() as conn:
        await conn.execute(text("INSERT INTO users (user_id, username, role) VALUES (:a, :a, 'employee'), (:b, :b, 'employee')"),
                           {"a": me, "b": other})  # fmt: skip
    store, sfx = SqlTicketStore(rw), uuid4().hex[:6]
    ids = [f"tk-h-{i}-{sfx}" for i in range(3)]
    for i, tid in enumerate(ids):
        await store.create(
            NewTicket(ticket_id=tid, requester_id=me, requester_role="employee", requester_dept=None, session_id=None,
                      redacted_request="VPN lỗi", created_at=EPOCH + i * SLA),
            turn_id=f"turn-{tid}",
        )  # fmt: skip
    await store.hide(me, ids[2], EPOCH)
    await store.hide(me, ids[2], EPOCH + SLA)  # lần 2 không lỗi, không đổi `hidden_at`
    await store.hide(other, ids[1], EPOCH)  # dòng của người khác (không qua API) — không ảnh hưởng `me`
    assert [r.ticket_id for r in await store.list_own(me, 2)] == [ids[1], ids[0]]
    assert await _count(rw, "SELECT count(*) FROM ticket_hidden WHERE ticket_id = :t", t=ids[2]) == 1
    async with rw.connect() as conn:
        at: datetime = (await conn.execute(text("SELECT hidden_at FROM ticket_hidden WHERE ticket_id = :t"), {"t": ids[2]})).scalar_one()
    assert at == EPOCH


# ---- Guard: quét MỌI cột text/jsonb/bytea của MỌI bảng + checkpoint ---------------------------


@pytest.mark.asyncio
async def test_secret_nowhere_in_db_after_ticket_and_message_pg(db: PgUrls, rw: AsyncEngine) -> None:
    scenario = FakeScenario().plan_all(b11_slots=["missing", "complete"])
    async with pg_desk(db, FakeClock(EPOCH), scenario=scenario) as d:
        await d.token("ha.lt")
        an = await d.token("an.nv")
        ticket = await d.create(an, f"{CANARY} mật khẩu là {SECRET}")
        assert (await d.status(ticket, an))["status"] == S_CLARIFYING
        r = await d.client.post(f"/api/tickets/{ticket}/messages",
                                json={"text": f"máy LAP-1 {CANARY}-2 pass {SECRET}"}, headers=an)  # fmt: skip
        assert r.status_code == 202
        await d.drain()
    # không xanh oan vì danh sách quét rỗng / lọc sai schema: 22 bảng nghiệp vụ (P7) + 4 bảng checkpoint
    scanned = {table for table, _, _ in await scannable_columns(rw)}
    assert len(scanned) >= 22, sorted(scanned)
    assert {"tickets", "audit_logs", "turns", "side_effects", "checkpoints", "checkpoint_blobs",
            "checkpoint_writes"} <= scanned  # fmt: skip
    assert await tables_containing(rw, SECRET) == []
    # đối chứng: phép quét thấy chuỗi không bị che — cả ở tickets lẫn blob checkpoint
    seen = await tables_containing(rw, f"{CANARY}-2")
    assert any(h.startswith("checkpoint") for h in seen), seen
    assert "tickets.redacted_request" in await tables_containing(rw, CANARY)
    assert await tables_containing(rw, MASK)


# ---- Q4: người duyệt giả chưa có dòng users → E9 ---------------------------------------------


@pytest.mark.asyncio
async def test_fake_approver_without_users_row_goes_e9_pg(db: PgUrls, rw: AsyncEngine) -> None:
    async with pg_desk(db, FakeClock(EPOCH), approver_id="l1_chua_dang_nhap") as d:
        an = await d.token("an.nv")
        ticket = await d.create(an)
        view = await d.status(ticket, an)
    assert (view["status"], view["exit_code"]) == (S_ESCALATED, "E9")
    assert await scalar(rw, "SELECT count(*) FROM approvals WHERE ticket_id=:t", t=ticket) == 0


# ---- Giết process thật giữa commit INSERT và submit (chốt g, S8) ------------------------------


@pytest.mark.asyncio
async def test_kill_between_insert_and_submit(db: PgUrls, rw: AsyncEngine) -> None:
    await seed_users(rw)
    ticket, turn = f"tk-{uuid4().hex[:8]}", f"turn-{uuid4().hex[:8]}"
    env = {**os.environ, "APP_ENV_FILE": "", "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    proc = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, _crash_after_ticket_create.__file__, db.role("app_rw"), ticket, turn],
        env=env, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert proc.returncode == _crash_after_ticket_create.EXIT_CODE, proc.stderr[-2000:]
    assert await scalar(rw, "SELECT count(*) FROM checkpoints WHERE thread_id=:t", t=ticket) == 0
    assert await scalar(rw, "SELECT ended_at IS NULL FROM turns WHERE turn_id=:u", u=turn)

    clock = FakeClock()
    clock.advance(timedelta(minutes=3))
    scenario = FakeScenario().plan(ticket, b12_assess="deny")  # chạy tới đóng (E5) để có final_state
    async with open_pg_runtime(db.role("app_rw"), clock=clock, scenario=scenario, can_execute=False) as rt:
        assert await WorkerJobs(rt.runner, rt.deadlines, rt.turns).scan_stale_turns() >= 1
    assert await scalar(rw, "SELECT final_state FROM tickets WHERE ticket_id=:t", t=ticket) == S_ESCALATED
    assert await scalar(rw, "SELECT count(DISTINCT thread_id) FROM checkpoints WHERE thread_id=:t",
                        t=ticket) == 1  # fmt: skip
    assert await scalar(rw, "SELECT string_agg(turn_id, ',') FROM turns WHERE ticket_id=:t", t=ticket) == turn
    assert await scalar(rw, "SELECT ended_at IS NOT NULL FROM turns WHERE turn_id=:u", u=turn)
    assert await scalar(rw, "SELECT count(*) FROM audit_logs WHERE ticket_id=:t "
                            "AND event='identity_established'", t=ticket) == 1  # fmt: skip


# ---- Cạn lượt phục hồi: không bao giờ bỏ rơi ticket (2b-Q6, L27) ------------------------------


class DyingTickets(SqlTicketStore):
    """`get` "chết" N lần đầu — bước ngay trước khi runner chạy state đầu (chưa có checkpoint)."""

    def __init__(self, engine: AsyncEngine, deaths: int) -> None:
        super().__init__(engine)
        self.deaths = deaths

    async def get(self, ticket_id: str) -> TicketRow | None:
        if self.deaths > 0:
            self.deaths -= 1
            raise Crash("SIGKILL trước checkpoint đầu")
        return await super().get(ticket_id)


async def _die_four_times_pg(db: PgUrls, ticket: str, turn: str, **runtime: Any) -> None:
    """Lượt đầu + 3 lần worker phục hồi đều "chết"; mỗi lần là một runtime MỚI (process mới)."""
    url, clock = db.role("app_rw"), FakeClock()
    async with open_pg_runtime(url, clock=clock, **runtime) as rt:
        with pytest.raises(Crash):
            await rt.runner.run_new(ticket, turn)
    for _ in range(3):
        clock.advance(timedelta(minutes=3))
        async with open_pg_runtime(url, clock=clock, can_execute=False, **runtime) as rt:
            with pytest.raises(Crash):
                await WorkerJobs(rt.runner, rt.deadlines, rt.turns).scan_stale_turns()
    clock.advance(timedelta(minutes=3))
    async with open_pg_runtime(url, clock=clock, can_execute=False, **runtime) as rt:
        assert await WorkerJobs(rt.runner, rt.deadlines, rt.turns).scan_stale_turns() >= 1


async def _assert_e9_once_pg(rw: AsyncEngine, ticket: str, turn: str) -> Any:
    async with rw.connect() as conn:
        final = (await conn.execute(text(
            "SELECT final_state, exit_code FROM tickets WHERE ticket_id=:t"), {"t": ticket})).one()  # fmt: skip
        escs = (await conn.execute(text(
            "SELECT exit_code, reason_detail FROM escalations WHERE ticket_id=:t"), {"t": ticket})).all()  # fmt: skip
        turns = (await conn.execute(text(
            "SELECT turn_id, recover_attempts, ended_at IS NOT NULL FROM turns WHERE ticket_id=:t"),
            {"t": ticket})).all()  # fmt: skip
        [detail] = cast(list[Any], (await conn.execute(text(
            "SELECT detail FROM audit_logs WHERE ticket_id=:t AND event='recover_exhausted'"),
            {"t": ticket})).scalars().all())  # fmt: skip
    assert tuple(final) == (S_ESCALATED, "E9")
    assert [tuple(e) for e in escs] == [("E9", "recover_exhausted")]
    assert [tuple(t) for t in turns] == [(turn, 4, True)]
    return detail


async def _new_ticket(rw: AsyncEngine) -> tuple[str, str]:
    await seed_users(rw)
    ticket, turn = f"tk-{uuid4().hex[:8]}", f"turn-{uuid4().hex[:8]}"
    await SqlTicketStore(rw).create(
        NewTicket(ticket_id=ticket, requester_id=REQUESTER, requester_role="employee",
                  requester_dept="it", session_id=SESSION, redacted_request="VPN lỗi",
                  created_at=FakeClock().now()),
        turn_id=turn,
    )  # fmt: skip
    return ticket, turn


@pytest.mark.asyncio
async def test_killed_in_b1_every_time_goes_e9_pg(db: PgUrls, rw: AsyncEngine) -> None:
    ticket, turn = await _new_ticket(rw)
    ad = FakeAd(ad_user(REQUESTER))
    ad.crash = Crash("SIGKILL giữa B1")
    await _die_four_times_pg(db, ticket, turn, ad=ad)
    detail = await _assert_e9_once_pg(rw, ticket, turn)
    assert detail["node"] == "b01_identity" and "no_checkpoint" not in detail


@pytest.mark.asyncio
async def test_killed_before_first_checkpoint_every_time_goes_e9_pg(db: PgUrls, rw: AsyncEngine) -> None:
    ticket, turn = await _new_ticket(rw)
    dying = DyingTickets(rw, deaths=4)
    await _die_four_times_pg(db, ticket, turn, tickets=dying)
    detail = await _assert_e9_once_pg(rw, ticket, turn)
    assert detail["no_checkpoint"] is True and detail["recover_attempts"] == 3


@pytest.mark.asyncio
async def test_business_status_matches_list_detail_during_it_lifecycle_pg(db: PgUrls, rw: AsyncEngine) -> None:
    clock = FakeClock(EPOCH + timedelta(days=401))
    scenario = FakeScenario().plan_all(b03_classify="out_of_scope")
    async with pg_desk(db, clock, scenario=scenario) as d:
        owner, staff = await d.token("an.nv"), await d.token("long.nh")
        ticket = await d.create(owner, "Yêu cầu ngoài phạm vi hỗ trợ tự động")
        eid = await scalar(rw, "SELECT escalation_id FROM escalations WHERE ticket_id=:t", t=ticket)
        url = f"/api/escalations/{eid}"

        async def both(phase: str) -> None:
            detail = await d.status(ticket, owner)
            response = await d.client.get("/api/tickets", headers=owner)
            assert response.status_code == 200, response.text
            [row] = [item for item in response.json()["items"] if item["ticket_id"] == ticket]
            assert row["display_status"] == detail["display_status"] == phase
            assert row["settled"] is detail["settled"] is True
            assert row["final_state"] == detail["final_state"] == S_ESCALATED

        await both("it_waiting")
        claim = await d.client.post(f"{url}/claim", headers=staff)
        assert claim.status_code == 200, claim.text
        await both("it_processing")
        close = await d.client.post(f"{url}/close", headers=staff, json={"close_result": "completed", "note": "Đã kiểm tra."})
        assert close.status_code == 200, close.text
        await both("it_completed")
