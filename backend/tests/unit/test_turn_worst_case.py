"""f19 (phase3 mục 9.0; PLAN-3f S0, cập nhật S6 + S7) — lượt XẤU NHẤT trên FakeClock qua graph thật, hạn lượt mặc định (100 s / 2 s).

Mọi phụ thuộc ngoài chậm tới trần riêng của nó: AD (B1) 2 lần quá timeout rồi trả lời sau 4,9 s; ml `/classify` (B2 L3)
quá timeout — gói 1 (D-52, ĐT 4.6): KHÔNG thử lại nên chỉ 1 lời gọi; L4 `b02_injection_judge` 3 lần Timeout rồi trả lời;
`b03_classify` Timeout hết lượt thử rồi trả lời (gói 1 — đổi có chủ ý: thêm 1 lần, bù khoảng 7 s B2 không còn tốn cho thử lại, để ca
`B6` vẫn hết hạn đúng ở B6; Q10: b03 đi vai `chat_fast` — `max_retries` 2, timeout 12 s — nên 2 lần Timeout; số lần lấy từ
`config/llm.yaml`, không ghi cứng); 3 tool VPN (B6) mỗi lời gọi 4,9 s. Tổng trần riêng > 120 s → hạn lượt phải cắt.
D-103 (07/12) — đổi có chủ ý: B3 không còn gọi endpoint intent của ml-service (trước: 3 lần quá timeout 2 s + backoff = 9 s). Mất 9 s đó thì ca
`B6` chạy xong 3 tool rồi hết hạn ở B8 — nên ở ca `B6`, lần thử ĐẦU của mỗi tool VPN quá timeout (5 s) rồi lần sau trả lời 4,9 s, để
lượt vẫn hết hạn GIỮA các tool B6. Không đổi hằng hay ngưỡng nào (timeout tool, hạn lượt, biên, số lần thử).
Đạt khi: E2 `turn_budget_exceeded`, đồng hồ không vượt hạn − biên, và KHÔNG lời gọi nào nhận timeout > phần còn lại − biên
— đo ở NƠI NHẬN (handler AD/VPN, `FakeMlService.seen`, `ScriptedLLM.calls`). M-3f-7a/b/c làm đỏ test này.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from app.core.clock import FakeClock
from app.domain.states import S_ESCALATED
from app.llm.providers.scripted import Reply, Timeout
from app.ml.client import TIMEOUT_S as ML_TIMEOUT_S
from app.settings import Settings
from tests.fakes.fake_ml import FakeMlService
from tests.fakes.graph import GraphHarness
from tests.fakes.identity import SESSION, ad_user
from tests.fakes.llm import make_gateway, scripted_runtime
from tests.fakes.rag import SpyPoint
from tests.fakes.vpn import SeedVpn
from tests.unit.test_rag_retriever import _payload, _retriever, _spy
from tests.unit.test_turn_deadline import SlowHandler, _registry

pytestmark = pytest.mark.asyncio

NORMAL = "VPN không vào được, báo lỗi 809 trên máy LAP-0342"
NOT_ATTACK = {"is_attack": False, "category": "none", "reason": "yêu cầu hỗ trợ bình thường"}
VPN_ONE = {"intents": [{"type": "vpn", "confidence": 0.92, "span": NORMAL, "action_hint": "renew_vpn_cert",
                        "slots": {"device_id": "LAP-0342"}}], "is_multi": False}  # fmt: skip
SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]
B03_TIMEOUTS = scripted_runtime().roles["chat_fast"].max_retries  # Q10: b03 đi vai chat_fast; hết lượt thử = max_retries + 1 lời gọi

type Handler = Callable[[Any, float], Awaitable[object]]


def slow(handler: Handler, clock: FakeClock, latencies: list[float], seen: list[tuple[float, datetime]]) -> Handler:
    """Tool chậm trên FakeClock: lời gọi thứ k tốn `latencies[k]` giây (hết danh sách → dùng phần tử cuối); ≥ timeout nhận được →
    tua đúng timeout rồi `ReadTimeout`."""
    left = list(latencies)

    async def call(inp: Any, timeout: float) -> object:
        seen.append((timeout, clock.now()))
        latency = left.pop(0) if len(left) > 1 else left[0]
        if latency >= timeout:
            clock.advance(timedelta(seconds=timeout))
            raise httpx.ReadTimeout("tool chậm quá timeout")
        clock.advance(timedelta(seconds=latency))
        return await handler(inp, timeout)

    return call


@pytest.mark.parametrize("ends_at", ["B6", "b08_retrieve"])
async def test_f19_worst_case_turn_ends_e2_within_budget_and_no_call_exceeds_remaining(ends_at: str) -> None:
    """`B6`: 3 tool VPN, lần thử đầu quá timeout rồi 4,9 s (D-103) → hết hạn giữa các tool (B6 bắt tường minh). `b08_retrieve`: tool VPN nhanh, B8
    Retriever THẬT với ml embed 4,9 s + rerank quá timeout → hết hạn ở ml (B8 không tự bắt → boundary E2)."""
    clock = FakeClock()
    start = clock.now()
    budget, margin = SETTINGS.turn_budget_s, SETTINGS.safety_margin_s
    usable_end = start + timedelta(seconds=budget - margin)

    ad = SlowHandler(clock, 99, 99, 4.9, result=ad_user())
    tool_seen: list[tuple[float, datetime]] = []
    tool_latency = [99.0, 4.9] if ends_at == "B6" else [0.0]  # D-103: lần đầu quá timeout 5 s, sau đó 4,9 s
    vpn = {name: slow(h, clock, tool_latency, tool_seen) for name, h in SeedVpn(clock).handlers().items()}
    directory, _ = _registry(clock, {"ad_get_user": ad, **vpn})
    ml = FakeMlService().slow("classify", 99, times=3)
    ml.slow("embed", 4.9).slow("rerank", 99, times=3)
    gw = make_gateway({
        "b02_injection_judge": [Timeout(), Timeout(), Timeout(), Reply(NOT_ATTACK)],
        "b03_classify": [*[Timeout()] * B03_TIMEOUTS, Reply(VPN_ONE)],  # gói 1: +1 Timeout; Q10: theo vai chat_fast (xem docstring)
    }, clock=clock)  # fmt: skip
    spy = _spy(points=[SpyPoint("p1", _payload("KB-VPN-001", 0, "vpn lỗi 809 chứng chỉ"), score=0.9)])
    rag = _retriever(spy, ml.client(clock), clock=clock)  # Retriever THẬT, cùng ml-service giả chậm
    h = GraphHarness(clock=clock, nodes="real", directory=directory, ml=ml, llm=gw.client, rag=rag)  # type: ignore[arg-type]

    v = (await h.submit_as("t1", SESSION, text=NORMAL)).values

    assert (v["status"], v["exit_code"], v["escalation_reason_detail"]) == (S_ESCALATED, "E2", "turn_budget_exceeded")
    assert clock.now() <= usable_end  # không lời gọi nào chạy quá hạn − biên
    [row] = [r for r in h.audit.rows if r["event"] == "turn_budget_exceeded"]
    assert row["step"] == ends_at
    if ends_at == "B6":  # D-103: lượt hết hạn ĐÚNG ở B6 — giữa các tool, chưa sang B8 (không lời gọi embed/rerank nào)
        assert ("B6", "turn_budget_exceeded") in h.audit.events("t1") and v.get("facts") in (None, {})
        assert not [ep for ep, _, _ in ml.seen if ep in ("embed", "rerank")]

    seen: list[tuple[str, float, datetime]] = [("ad", t, at) for t, at in ad.seen]
    seen += [("tool:vpn", t, at) for t, at in tool_seen]
    seen += [(f"ml:{ep}", t, at) for ep, t, at in ml.seen if t is not None and at is not None]
    seen += [(f"llm:{c.prompt_id}", c.timeout_s, c.at) for c in gw.llm.calls if c.timeout_s and c.at]
    kinds = {k for k, _, _ in seen}
    assert {"ad", "ml:classify", "llm:b02_injection_judge", "llm:b03_classify",
            "tool:vpn"} <= kinds  # lượt đi qua đủ lớp  # fmt: skip
    if ends_at == "b08_retrieve":
        assert {"ml:embed", "ml:rerank"} <= kinds
    # gói 1 — đổi có chủ ý: `/classify` 3 → 1 lời gọi (−2), `b03_classify` +1 → 18 − 1 = 17; Q10: 13 + lần gọi b03; D-103: −3 lời gọi
    # endpoint intent → 10 + lần gọi b03
    assert len(seen) >= 10 + B03_TIMEOUTS + 1
    for kind, timeout, at in seen:
        remaining = (usable_end - at).total_seconds()
        assert timeout <= remaining + 1e-9, f"{kind}: timeout {timeout:g}s > còn {remaining:g}s lúc {at}"
    last = [t for k, t, _ in seen if k == ("tool:vpn" if ends_at == "B6" else "ml:rerank")]
    assert any(t < (5.0 if ends_at == "B6" else ML_TIMEOUT_S["rerank"]) for t in last)  # lời gọi cuối bị cắt theo phần còn lại
    assert (clock.now() - start).total_seconds() > budget - margin - 5  # thật sự bị cắt, không xong sớm tình cờ
