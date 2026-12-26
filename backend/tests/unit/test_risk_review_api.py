"""D-104 R2: `/api/risk-reviews` qua HTTP — quyền xem danh sách, nhận, xác minh. Node giả, kho giả, không LLM, không Postgres.

Người dùng (`seed_ad_users`): ha.lt = l1_01, duc.pv = l1_02, long.nh = l2_01, quan.tm = it_mgr01 (Trưởng IT), an.nv = nv001.
Hồ sơ giả (`fake_review_case`): F1 và N1 gắn được vào `FAKE_ACTION.target`, F2 nguồn không trả lời.
"""

from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import timedelta
from typing import Any

import httpx
import pytest
from app.db.risk_reviews import CLAIM_EVENT
from app.domain.risk_review import ReviewRow
from app.domain.states import S_ASSESSING, S_PENDING_APPROVAL
from app.graph.fakes import FAKE_ACTION
from tests.fakes.desk import DeskEnv, desk_env
from tests.unit.test_approvals_view import _login, _resumes

pytestmark = pytest.mark.asyncio

URL = "/api/risk-reviews"
TEXT = "VPN không vào được"
BINDINGS = [{"item_id": "F1", "target": FAKE_ACTION.target}, {"item_id": "N1", "target": FAKE_ACTION.target}]


def review_env() -> AbstractAsyncContextManager[DeskEnv]:
    return desk_env(
        plan={"b12_assess": ["review", "hitl"]}, harness={"risk_review": True}, app_env="test", enable_risk_review=True,
    )  # fmt: skip


async def _open(env: DeskEnv, requester: str = "an.nv") -> str:
    headers = await _login(env, requester)
    ticket = await env.create(headers, TEXT)
    await env.drain()
    assert (await env.ticket(ticket, headers))["status"] == S_ASSESSING
    assert _row(env, ticket).status == "open"
    return ticket


def _row(env: DeskEnv, ticket: str) -> ReviewRow:
    [row] = env.h.risk_reviews.of(ticket)
    return row


async def _list(env: DeskEnv, headers: dict[str, str], **params: Any) -> httpx.Response:
    return await env.client.get(URL, headers=headers, params=params)


async def _claim(env: DeskEnv, row: ReviewRow, headers: dict[str, str], **over: Any) -> httpx.Response:
    return await env.client.post(f"{URL}/{row.review_id}/claim", json={"version": row.version, **over}, headers=headers)


async def _verify(env: DeskEnv, row: ReviewRow, headers: dict[str, str], **over: Any) -> httpx.Response:
    body = {"version": row.version, "dossier_hash": row.dossier_hash, "bindings": BINDINGS, **over}
    return await env.client.post(f"{URL}/{row.review_id}/verify", json=body, headers=headers)


async def _claimed(env: DeskEnv) -> tuple[str, dict[str, str]]:
    """Ticket của an.nv, hồ sơ do ha.lt đang giữ."""
    ticket = await _open(env)
    headers = await _login(env, "ha.lt")
    r = await _claim(env, _row(env, ticket), headers)
    assert r.status_code == 200, r.text
    return ticket, headers


# ---- danh sách -------------------------------------------------------------------------------------------------------


async def test_flag_off_hides_every_route() -> None:
    async with desk_env() as env:
        headers = await _login(env, "ha.lt")
        assert (await _list(env, headers)).status_code == 404
        for action in ("claim", "verify"):
            r = await env.client.post(f"{URL}/1/{action}", json={"version": 1}, headers=headers)
            assert r.status_code == 404, r.text


async def test_list_shows_the_dossier_without_user_text() -> None:
    async with review_env() as env:
        ticket = await _open(env)
        r = await _list(env, await _login(env, "ha.lt"))
        assert r.status_code == 200, r.text
        [item] = r.json()["items"]
        row = _row(env, ticket)
        assert (item["ticket_id"], item["version"], item["dossier_hash"]) == (ticket, 1, row.dossier_hash)
        assert (item["can_claim"], item["can_verify"], item["handoff_status"]) == (True, False, "REVIEW_REQUIRED")
        assert [(i["id"], i["state"]) for i in item["items"]] == [("F1", "known"), ("N1", "known"), ("F2", "unknown")]
        assert TEXT not in r.text and "claimed_by" not in item


@pytest.mark.parametrize("username", ["an.nv", "long.nh"])
async def test_list_needs_the_review_permission(username: str) -> None:
    async with review_env() as env:
        await _open(env)
        headers = await _login(env, username)
        denied = env.denied()
        assert (await _list(env, headers)).status_code == 403
        assert env.denied() == denied + 1


async def test_list_drops_own_cases_before_the_limit() -> None:
    async with review_env() as env:
        own = await _open(env, "ha.lt")
        other = await _open(env)
        assert _row(env, own).review_id < _row(env, other).review_id  # ca của mình đứng trước nếu không bị loại
        r = await _list(env, await _login(env, "ha.lt"), limit=1)
        assert [i["ticket_id"] for i in r.json()["items"]] == [other]
        assert r.json()["has_more"] is False


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"employment_status": "terminated"}, "reviewer_inactive"),
        ({"employment_status": "disabled"}, "reviewer_inactive"),
        ({"groups": ["IT-Users"]}, "reviewer_wrong_group"),
        (None, "reviewer_not_found"),
    ],
)
async def test_old_token_of_an_invalid_account_is_refused(change: dict[str, Any] | None, reason: str) -> None:
    """Token còn hạn, AD đã đổi: cả ba route từ chối, hồ sơ giữ nguyên."""
    async with review_env() as env:
        ticket, headers = await _claimed(env)
        before = _row(env, ticket)
        if change is None:
            del env.idp.users["l1_01"]
        else:
            env.idp.set(replace(env.idp.users["l1_01"], **change))
        for r in (await _list(env, headers), await _claim(env, before, headers), await _verify(env, before, headers)):
            assert r.status_code == 403, r.text
            assert ticket not in r.text
            assert env.sink.of("permission_denied")[-1].detail["reason"] == reason
        await env.drain()
        assert _row(env, ticket) == before and _resumes(env, ticket) == 0


async def test_demoted_manager_cannot_keep_using_the_old_token() -> None:
    async with review_env() as env:
        ticket, _ = await _claimed(env)
        headers = await _login(env, "quan.tm")
        env.idp.set(replace(env.idp.users["it_mgr01"], groups=["IT-Users", "IT-L1"]))
        assert (await _list(env, headers)).status_code == 403
        assert (await _claim(env, _row(env, ticket), headers)).status_code == 403
        assert _row(env, ticket).claimed_by == "l1_01"


async def test_ad_down_is_503_on_every_route() -> None:
    async with review_env() as env:
        ticket, headers = await _claimed(env)
        before = _row(env, ticket)
        env.idp.down = True
        for r in (await _list(env, headers), await _claim(env, before, headers), await _verify(env, before, headers)):
            assert (r.status_code, r.json()["detail"]) == (503, "identity_unavailable")
        await env.drain()
        assert _row(env, ticket) == before


# ---- nhận ------------------------------------------------------------------------------------------------------------


async def test_claim_twice_changes_nothing_the_second_time() -> None:
    async with review_env() as env:
        ticket = await _open(env)
        headers = await _login(env, "ha.lt")
        first = _row(env, ticket)
        for _ in range(2):
            r = await _claim(env, first, headers)
            assert r.status_code == 200, r.text
            body = r.json()
            assert (body["version"], body["can_verify"]) == (2, True)
        assert len(env.h.audit.of(ticket, CLAIM_EVENT)) == 1


async def test_claim_conflicts_and_manager_takeover() -> None:
    async with review_env() as env:
        ticket = await _open(env)
        r = await _claim(env, _row(env, ticket), await _login(env, "ha.lt"), version=9)
        assert (r.status_code, r.json()["detail"]) == (409, "review_changed")
        await _claim(env, _row(env, ticket), await _login(env, "ha.lt"))
        r = await _claim(env, _row(env, ticket), await _login(env, "duc.pv"))
        assert (r.status_code, r.json()["detail"]) == (409, "already_claimed")
        r = await _claim(env, _row(env, ticket), await _login(env, "quan.tm"))
        assert r.status_code == 200, r.text
        assert _row(env, ticket).claimed_by == "it_mgr01"
        assert [a["detail"]["takeover"] for a in env.h.audit.of(ticket, CLAIM_EVENT)] == [False, True]


@pytest.mark.parametrize("own", ["requester", "requested_for"])
async def test_own_case_is_refused(own: str) -> None:
    async with review_env() as env:
        ticket = await _open(env, "ha.lt" if own == "requester" else "an.nv")
        if own == "requested_for":
            env.h.risk_reviews.rows[1] = replace(_row(env, ticket), requested_for="l1_01")
        before = _row(env, ticket)
        headers = await _login(env, "ha.lt")
        assert (await _list(env, headers)).json()["items"] == []
        for r in (await _claim(env, before, headers), await _verify(env, before, headers)):
            assert r.status_code == 403, r.text
        assert _row(env, ticket) == before


@pytest.mark.parametrize("review_id", ["0", "999", "abc", "-1", "1" * 19])
async def test_unknown_id_is_404(review_id: str) -> None:
    async with review_env() as env:
        await _open(env)
        headers = await _login(env, "ha.lt")
        r = await env.client.post(f"{URL}/{review_id}/claim", json={"version": 1}, headers=headers)
        assert r.status_code == 404, r.text


# ---- xác minh --------------------------------------------------------------------------------------------------------


async def test_verify_reassesses_and_approves_nothing() -> None:
    async with review_env() as env:
        ticket, headers = await _claimed(env)
        r = await _verify(env, _row(env, ticket), headers)
        assert r.status_code == 202, r.text
        await env.drain()
        row = _row(env, ticket)
        assert (row.status, row.verified_by, row.version) == ("verified", "l1_01", 3)
        assert row.bindings is not None and [b.model_dump() for b in row.bindings] == BINDINGS
        # B12 giả xét lại từ đầu → chờ duyệt như thường: phiếu còn `pending`, chưa thực thi gì
        assert (await env.ticket(ticket, await _login(env, "an.nv")))["status"] == S_PENDING_APPROVAL
        assert env.h.approvals._table[env.approval_of(ticket)]["status"] == "pending"
        assert env.h.executor.calls[ticket] == 0
        r = await _verify(env, row, headers)
        assert (r.status_code, r.json()["detail"]) == (409, "review_closed")
        assert len(env.late(ticket)) == 1 and _resumes(env, ticket) == 1


async def test_verify_needs_the_current_holder() -> None:
    async with review_env() as env:
        ticket = await _open(env)
        headers = await _login(env, "ha.lt")
        r = await _verify(env, _row(env, ticket), headers)
        assert (r.status_code, r.json()["detail"]) == (409, "not_claimed")
        await _claim(env, _row(env, ticket), headers)
        r = await _verify(env, _row(env, ticket), await _login(env, "duc.pv"))
        assert (r.status_code, r.json()["detail"]) == (409, "already_claimed")
        assert _row(env, ticket).status == "claimed" and _resumes(env, ticket) == 0


@pytest.mark.parametrize(
    ("over", "status"),
    [
        ({"version": 1}, 409),
        ({"dossier_hash": "0" * 64}, 409),
        ({"dossier_hash": "x"}, 422),
        ({"bindings": []}, 422),
        ({"bindings": BINDINGS[:1]}, 422),
        ({"bindings": [BINDINGS[0], {"item_id": "N1", "target": "ngoai-ho-so"}]}, 422),
        ({"bindings": [*BINDINGS, {"item_id": "F2", "target": FAKE_ACTION.target}]}, 422),
        ({"bindings": [{**BINDINGS[0], "route": "APPROVAL"}, BINDINGS[1]]}, 422),
        ({"decision": "approved"}, 422),
        ({"route": "AUTO"}, 422),
        ({"verifier_id": "l1_02"}, 422),
    ],
)
async def test_verify_refuses_stale_or_malformed_body(over: dict[str, Any], status: int) -> None:
    async with review_env() as env:
        ticket, headers = await _claimed(env)
        before = _row(env, ticket)
        r = await _verify(env, before, headers, **over)
        assert r.status_code == status, r.text
        if status == 409:
            assert r.json()["detail"] == "review_changed"
        await env.drain()
        assert _row(env, ticket) == before and _resumes(env, ticket) == 0


async def test_verify_after_an_item_expired_is_409() -> None:
    async with review_env() as env:
        ticket, headers = await _claimed(env)
        row = _row(env, ticket)
        fact, *rest = row.case.items
        expired = fact.model_copy(update={"expires_at": env.clock.now()})
        env.h.risk_reviews.rows[row.review_id] = replace(row, case=row.case.model_copy(update={"items": (expired, *rest)}))
        r = await _verify(env, row, headers)
        assert (r.status_code, r.json()["detail"]) == (409, "review_changed")
        assert _resumes(env, ticket) == 0


async def test_overdue_releases_the_holder_but_keeps_waiting() -> None:
    async with review_env() as env:
        ticket, headers = await _claimed(env)
        old = _row(env, ticket)
        assert await env.h.risk_reviews.mark_overdue(old.deadline + timedelta(seconds=1), 10) == [old.review_id]
        r = await _verify(env, old, headers)
        assert (r.status_code, r.json()["detail"]) == (409, "not_claimed")
        [item] = (await _list(env, headers)).json()["items"]
        assert (item["overdue"], item["can_claim"], item["can_verify"]) == (True, True, False)
        assert (await env.ticket(ticket, await _login(env, "an.nv")))["status"] == S_ASSESSING


async def test_manual_requires_current_wait_and_independent_reviewer(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    async with review_env() as env:
        headers = await _login(env, "ha.lt")
        state: dict[str, Any] = {"status": S_ASSESSING, "risk_review_id": None, "intended_action": FAKE_ACTION}
        snap = SimpleNamespace(values=state, next=("risk_review_wait",))

        async def snapshot(ticket: str) -> Any:
            return snap

        async def candidates(limit: int, *, viewer_id: str) -> list[tuple[str, str, str]]:
            return [("T1", "nv001", "POLICY_GAP"), ("T2", viewer_id, "secret")]

        monkeypatch.setattr(env.h.runner, "snapshot", snapshot)
        monkeypatch.setattr(env.h.risk_reviews, "manual_candidates", candidates)
        assert (await _list(env, headers)).json()["manual"] == [{"ticket_id": "T1", "reason": "POLICY_GAP"}]
        state["intended_action"] = {"requested_for": "l1_01"}
        assert not (await _list(env, headers)).json()["manual"]
        state["intended_action"] = {"requested_for": "nv001"}
        snap.next = ("b12_assess",)
        assert not (await _list(env, headers)).json()["manual"]


async def test_contract_bodies_are_closed_and_have_no_route() -> None:
    async with review_env() as env:
        paths = env.app.openapi()["paths"]
        for operation, fields in (("claim", {"version"}), ("verify", {"version", "dossier_hash", "bindings"})):
            post = paths[f"{URL}/{{review_id}}/{operation}"]["post"]
            schema = post["requestBody"]["content"]["application/json"]["schema"]
            assert schema["additionalProperties"] is False
            assert set(schema["properties"]) == set(schema["required"]) == fields
            if operation == "verify":
                assert "202" in post["responses"]
                assert set(schema["properties"]["bindings"]["items"]["properties"]) == {"item_id", "target"}
