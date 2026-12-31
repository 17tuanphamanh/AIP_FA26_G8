"""Real SQL deadline generations/locks and FastAPI against the read-only clarification."""
import os
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest
from alembic import command
from app.api import events
from app.db.runtime import SqlDeadlineStore, SqlTurnStore
from app.domain.states import S_CLARIFYING, S_ESCALATED
from app.graph.worker_jobs import WorkerJobs
from app.llm.providers.scripted import Reply
from app.main import create_app
from sqlalchemy.ext.asyncio import create_async_engine
from tests.fakes.auth import FakeIdentityProvider
from tests.fakes.desk import MaskingGuard
from tests.fakes.llm import make_gateway
from tests.integration.graph_pg import pg_runtime_factory, scalar
from tests.integration.pg import PgUrls, alembic_config, fresh_database
from tests.integration.test_tickets_http_pg import PgDesk
from tests.unit._t20a import Env
from tests.unit._t20b import NOT_ATTACK, classify, item, rag
from tests.unit._t20b import QUESTION as CLARIFY_QUESTION
from tests.unit.auth_helpers import BASE_URL, auth_settings
from tests.unit.test_access_sidequery import FOLDER, QUESTION, REQUEST
from tests.unit.test_sse_events import parse


@pytest.fixture(scope="module")
def access_db(request: pytest.FixtureRequest) -> Iterator[PgUrls]:
    # CI uses its standard Postgres:16 container; optional isolated local server.
    port = os.environ.get("AITHA_TEST_LOCAL_PG_PORT")
    parent = PgUrls("127.0.0.1", int(port)) if port else request.getfixturevalue("pg")
    with fresh_database(parent) as db:
        command.upgrade(alembic_config(db), "head")
        yield db


@pytest.mark.asyncio
async def test_real_sql_api_sse_and_worker_deadline(access_db, monkeypatch):
    env = Env()
    clock = env.clock
    url = access_db.role("app_rw")
    gw = make_gateway({
        "b02_injection_judge": lambda _: Reply(NOT_ATTACK),
        "b03_classify": [classify(item("access", REQUEST, action="extend_permission", slots={"duration": "91"}))],
        "b10_need_type": lambda _: Reply({"type": "action", "confidence": 0.9}),
        "b11_clarify_question": lambda _: Reply({"text": CLARIFY_QUESTION}),
        "b11_extract_slots": lambda _: Reply({"slots": {"resource_path": FOLDER}, "off_topic": False}),
    }, clock=clock)
    monkeypatch.setattr(events, "TOKEN_INTERVAL_S", 0)
    settings = auth_settings(database_url=url, enable_sse=True)
    app = create_app(settings, health_checks={}, idp=FakeIdentityProvider(), clock=clock, guard=MaskingGuard(),
                     runtime=pg_runtime_factory(url, clock=clock, ad=env.ad, nodes="real", llm=gw.client, rag=rag(),
                                                directory=env.directory(), enabled_intents=frozenset({"access"})))
    rw = create_async_engine(url)
    try:
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as client:
            desk = PgDesk(app, client, clock)
            owner, other = await desk.token("an.nv"), await desk.token("binh.tt")
            ticket = await desk.create(owner, text_=REQUEST)
            initial = await desk.status(ticket, owner)
            assert initial["status"] == S_CLARIFYING and initial["deadline"]
            uri = f"/api/tickets/{ticket}"
            assert (await client.get(uri, headers=other)).status_code == 404
            assert (await client.get(uri + "/events", headers=other)).status_code == 404
            count = env.tools.calls["check_current_permissions"]
            original_deadline = initial["deadline"]
            generation = await scalar(rw, "SELECT created_turn FROM wait_deadlines WHERE ticket_id=:t AND fired_at IS NULL", t=ticket)
            clock.advance(timedelta(minutes=2))
            r = await client.post(uri + "/messages", headers=owner, json={"text": QUESTION})
            assert r.status_code == 202
            await desk.drain()
            view = await desk.status(ticket, owner)
            assert view["status"] == S_CLARIFYING and view["deadline"] == original_deadline
            assert FOLDER in view["conversation"][-1]["text"]
            assert env.tools.calls["check_current_permissions"] == count + 1
            assert await scalar(rw, "SELECT count(*) FROM wait_deadlines WHERE ticket_id=:t AND kind='clarify' "
                                "AND fired_at IS NULL", t=ticket) == 1
            assert await scalar(rw, "SELECT count(*) FROM wait_deadlines WHERE ticket_id=:t AND kind='clarify'", t=ticket) == 2
            worker = WorkerJobs(app.state.desk.runner, SqlDeadlineStore(rw), SqlTurnStore(rw))
            assert (await worker.scan_deadlines()).delivered == 0
            clock.advance(timedelta(hours=24))
            # A worker holding the old generation cannot close the new wait even when both have expired.
            from app.graph.late_event import LateEvent, deliver_event
            with pytest.raises(LateEvent):
                await deliver_event(app.state.desk.runner, ticket, S_CLARIFYING, {"kind": "timeout"},
                                    source="worker", wait_generation=generation)
            report = await worker.scan_deadlines()
            assert report.delivered == 1 and report.failed == 0
            # Re-log in because the principal's original token expired with the fake clock.
            owner, other = await desk.token("an.nv"), await desk.token("binh.tt")
            final = await desk.status(ticket, owner)
            assert final["status"] == S_ESCALATED and final["exit_code"] == "E4"
            assert not await scalar(rw, "SELECT count(*) FROM transaction_log WHERE ticket_id=:t", t=ticket)
            # A fresh stream intentionally skips messages already in GET; replay by event id exercises delivery.
            stream = await client.get(uri + "/events", headers={**owner, "Last-Event-ID": "0"})
            assert stream.status_code == 200
            frames, _ = parse(stream.text)
            streamed_hint = "".join(frame.data["data"]["text"] for frame in frames if frame.event == "token"
                                    and frame.data["data"]["message_id"] == "question:2")
            assert streamed_hint == view["conversation"][-1]["text"]
            assert FOLDER in streamed_hint
            l1 = await desk.token("ha.lt")
            assert (await client.get(uri, headers=l1)).status_code == 200  # existing ticket:read:any permission
            assert (await client.post(uri + "/messages", headers=l1, json={"text": QUESTION})).status_code == 403
            assert (await client.get(uri + "/events", headers=other)).status_code == 404
    finally:
        await rw.dispose()
