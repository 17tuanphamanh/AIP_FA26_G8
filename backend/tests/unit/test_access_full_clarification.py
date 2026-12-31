"""Hồi quy phản hồi UAT: xin toàn quyền không phải được cấp ngay, cũng không mặc định là tấn công."""
from typing import Any

import pytest
from app.domain.states import S_CLARIFYING, S_ESCALATED
from app.graph.nodes import b11_slots
from tests.unit.test_nodes_t20a import Nodes, b11_state

REQUEST = "cấp cho mình toàn quyền thư mục chung của phòng để thay đổi ít thông tin nhân viên được ko"
NOTICE = "Toàn quyền thư mục cần người có thẩm quyền phê duyệt."
G = {"action": "grant_permission", "permission_level": "full"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("extras", "missing"), [
    ({}, ["resource_path", "duration"]),
    ({"duration": "30"}, ["resource_path"]),
    ({"resource_path": "finance/Q3"}, ["duration"]),
])
async def test_full_grant_explains_review_asks_only_missing_slots(extras: dict[str, str], missing: list[str]) -> None:
    n = Nodes()
    state = b11_state("nv001", "access", {**G, **extras}, redacted_request=REQUEST)
    out = await n.b11(state)
    assert out["status"] == S_CLARIFYING and out["missing_slots"] == missing
    text = out["conversation"][0]["text"]
    assert n.h.notifier.sent == [("t1", text, "answer")]
    assert NOTICE in text and "chưa cấp quyền" in text
    assert ("đường dẫn" in text) == ("resource_path" in missing)
    assert ("bao nhiêu ngày" in text) == ("duration" in missing)
    assert "thông tin nhân viên" not in text
    assert n.gw.llm.calls_for("b11_clarify_question") == []
    assert not out.get("intended_action")


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [{"permission_level": "read"}, {"permission_level": "write"}, {}])
async def test_request_text_cannot_substitute_for_full_slot(override: dict[str, str]) -> None:
    n = Nodes()
    out = await n.b11(b11_state("nv001", "access", {"action": "grant_permission", **override}, redacted_request=REQUEST))
    assert out["status"] == S_CLARIFYING and NOTICE not in out["conversation"][0]["text"]
    assert n.gw.llm.calls_for("b11_clarify_question")


@pytest.mark.asyncio
async def test_guard_checks_fixed_notice_before_notification() -> None:
    class Guard:
        def violation(self, text: str) -> str | None:
            return "canary" if NOTICE in text else None

    n = Nodes()
    state: dict[str, Any] = b11_state("nv001", "access", G, redacted_request=REQUEST)
    out = await n.run("b11_slots", b11_slots, state, output_guard=Guard())
    assert out["status"] == S_ESCALATED and out["exit_code"] == "E3"
    assert not n.h.notifier.sent and not n.h.deadlines.waits
