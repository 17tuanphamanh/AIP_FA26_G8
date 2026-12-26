"""Real API/graph with in-memory stores; no model or external system calls."""

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest
from app.db.escalations import HandlingRow
from app.domain.final import FinalSummary
from app.domain.ticket_display import DisplayRow, family_status
from tests.fakes.desk import DeskEnv, desk_env
from tests.unit.test_graph_worker import jobs
from tests.unit.test_risk_review_api import review_env

pytestmark = pytest.mark.asyncio


async def _both(env: DeskEnv, headers: dict[str, str], ticket: str, phase: str | None, settled: bool) -> dict[str, Any]:
    detail = await env.ticket(ticket, headers)
    response = await env.client.get("/api/tickets", headers=headers)
    assert response.status_code == 200, response.text
    [recent] = [item for item in response.json()["items"] if item["ticket_id"] == ticket]
    assert recent["display_status"] == detail["display_status"] == phase
    assert recent["settled"] is detail["settled"] is settled
    assert recent["final_state"] == detail["final_state"]
    return detail


async def test_b20_final_row_before_notice_and_checkpoint_does_not_finish_ui() -> None:
    async with desk_env(plan={"b03_classify": "out_of_scope"}, enable_session_memory=True) as env:
        env.app.state.escalations = env.h.escalations
        owner = await env.token("an.nv")
        reached, release = asyncio.Event(), asyncio.Event()
        finalize = env.h.tickets.finalize_once

        async def paused(ticket_id: str, summary: FinalSummary) -> FinalSummary:
            result = await finalize(ticket_id, summary)
            reached.set()
            await release.wait()
            return result

        env.h.tickets.finalize_once = paused  # type: ignore[method-assign]
        try:
            ticket = await env.create(owner)
            await asyncio.wait_for(reached.wait(), 5)
            detail = await _both(env, owner, ticket, "processing", False)
            assert detail["final_state"] == "S_ESCALATED"
            assert not detail["can_follow_up"]
            assert not env.h.escalations.of(ticket)
        finally:
            release.set()
        await env.drain()
        detail = await _both(env, owner, ticket, "it_waiting", True)
        assert detail["final_state"] == "S_ESCALATED"
        assert detail["conversation"]
        assert len(env.h.escalations.of(ticket)) == 1
        assert env.h.executor.calls[ticket] == 0


@pytest.mark.parametrize(("result", "phase"), [("completed", "it_completed"), ("confirmed_denial", "it_closed")])
async def test_it_lifecycle_is_not_graph_outcome(result: str, phase: str) -> None:
    async with desk_env(plan={"b03_classify": "out_of_scope"}) as env:
        env.app.state.escalations = env.h.escalations
        owner, staff = await env.token("an.nv"), await env.token("long.nh")
        ticket = await env.create(owner)
        await env.drain()
        await _both(env, owner, ticket, "it_waiting", True)
        [escalation] = env.h.escalations.of(ticket)
        url = f"/api/escalations/{escalation['escalation_id']}"
        claim = await env.client.post(f"{url}/claim", headers=staff)
        assert claim.status_code == 200, claim.text
        await _both(env, owner, ticket, "it_processing", True)
        closed = await env.client.post(f"{url}/close", headers=staff, json={"close_result": result, "note": "Đã kiểm tra."})
        assert closed.status_code == 200, closed.text
        detail = await _both(env, owner, ticket, phase, True)
        assert detail["final_state"] == "S_ESCALATED"  # historical graph outcome remains immutable
        assert env.h.executor.calls[ticket] == 0

        async def unavailable(ticket_ids: Sequence[str]) -> list[HandlingRow]:
            raise RuntimeError("temporary detail failure")

        env.h.escalations.handling_of = unavailable  # type: ignore[method-assign]
        detail = await _both(env, owner, ticket, phase, True)
        assert detail["handling"] is None  # no fabricated notes, same actual stored business outcome


async def test_b14_wait_is_not_approval_or_user_action() -> None:
    async with review_env() as env:
        env.app.state.escalations = env.h.escalations
        owner = await env.token("an.nv")
        ticket = await env.create(owner)
        await env.drain()
        detail = await _both(env, owner, ticket, "risk_review", False)
        assert (detail["status"], detail["waiting_for"]) == ("S_ASSESSING", "risk_review")
        assert not detail["can_follow_up"]
        assert env.h.executor.calls[ticket] == 0
        assert (await env.client.post(f"/api/tickets/{ticket}/confirm", headers=owner, json={"confirmed": True})).status_code == 409


async def test_worker_auto_close_has_no_requester_confirmation_claim() -> None:
    async with desk_env(plan={"b12_assess": "auto"}) as env:
        env.app.state.escalations = env.h.escalations
        owner = await env.token("an.nv")
        ticket = await env.create(owner)
        await env.drain()
        await _both(env, owner, ticket, "result_confirmation", False)
        env.clock.advance(timedelta(hours=49))
        assert (await jobs(env.h).scan_deadlines()).delivered == 1
        owner = await env.token("an.nv")  # old access token expired while 49 hours elapsed
        detail = await _both(env, owner, ticket, "auto_closed", True)
        assert detail["close_reason"] == "resolved_auto_timeout_48h"
        assert detail["final_state"] == "S_RESOLVED"


async def test_batch_once_for_owned_roots_only() -> None:
    async with desk_env() as env:
        owner = await env.token("an.nv")
        for i in range(21):
            env.h.tickets.register(f"own-{i:02d}", env.clock.now(), requester_id="nv001")
        env.h.tickets.register("other", env.clock.now(), requester_id="nv002")
        # A damaged/mismatched family link must not disclose even another requester's display phase.
        env.h.tickets.register("foreign-child", env.clock.now(), requester_id="nv002")
        env.h.tickets.rows["foreign-child"]["parent_ticket_id"] = "own-20"
        original = env.h.tickets.display_rows
        seen = []

        async def record(root_ids: Sequence[str]) -> list[DisplayRow]:
            seen.append(root_ids)
            projected = await original(root_ids)
            assert all(row.ticket_id != "foreign-child" for row in projected)
            return projected

        env.h.tickets.display_rows = record  # type: ignore[method-assign]
        response = await env.client.get("/api/tickets", headers=owner)
        assert response.status_code == 200
        assert len(seen) == 1 and len(seen[0]) == 20
        assert "other" not in seen[0]


async def test_family_projection_never_converts_mixed_or_own_escalation_to_success() -> None:
    assert family_status(None, ["resolved", "it_completed"], final=True, escalated_parent=True) == "it_completed"
    assert family_status("it_waiting", ["resolved", "it_completed"], final=True, own_handling=True) == "it_waiting"
    assert family_status(None, ["resolved", "it_closed"], final=True, escalated_parent=True) == "it_closed"
    assert family_status(None, ["resolved", "cancelled"], final=True, escalated_parent=True) == "mixed"
    assert family_status(None, ["resolved", None], final=True, escalated_parent=True) is None
    assert family_status("processing", ["risk_review", "processing"], final=False) == "processing"
    assert family_status("processing", ["risk_review", "resolved"], final=False) == "risk_review"

async def test_settled_missing_handling_row_is_unknown_not_waiting() -> None:
    async with desk_env(plan={"b03_classify": "out_of_scope"}) as env:
        env.app.state.escalations = env.h.escalations
        owner = await env.token("an.nv")
        ticket = await env.create(owner)
        await env.drain()
        await _both(env, owner, ticket, "it_waiting", True)
        env.h.escalations.rows.clear()  # damaged/missing handling row; do not claim it exists
        detail = await _both(env, owner, ticket, None, True)
        assert detail["handling"] is None and detail["final_state"] == "S_ESCALATED"
