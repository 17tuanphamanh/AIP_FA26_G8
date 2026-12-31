"""Shared read-only fact derivation used by B15 and B17.

No tool dispatch, action execution or state update; both nodes enforce their own
existing authorization and read step before calling these helpers.
"""

from typing import Any

from app.domain.action import Action, build_action
from app.domain.context import RequesterContext
from app.settings import get_action_metadata, get_policy
from app.tools.diagnosis import DIAGNOSERS, vpn


def watched_action_facts() -> frozenset[str]:
    """N1 (soát 12/11): fact `action.facts.*` mà luật trong policy (lúc khởi động) tham chiếu, cộng `cert_status` (chứng chỉ bị an
    ninh thu hồi trong lúc chờ duyệt — luật hiện không xét nhưng người duyệt đã thấy trạng thái cũ)."""
    prefix = "action.facts."
    names = {f.removeprefix(prefix) for rule in get_policy().rules for f in rule.conditions.facts() if f.startswith(prefix)}
    return frozenset(names | {"cert_status"})


def same_recheck_target(state: Any, action: Action, requester: RequesterContext) -> bool:
    """B11 và B17 phải đọc cùng đích. Dựng lại CHỈ danh tính action từ slot chuẩn hoá, không dùng fact/LLM để cấp quyền."""
    intent, slots = state.get("intent"), state.get("slots")
    if not isinstance(intent, str) or not isinstance(slots, dict):
        return False
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in slots.items()):
        return False
    metadata = get_action_metadata().root.get(intent)
    if metadata is None:
        return False
    try:
        candidate = build_action(intent, slots, {}, requester, metadata)
    except (ValueError, TypeError):
        return False
    return (
        (candidate.type, candidate.target, candidate.requested_for) == (action.type, action.target, action.requested_for)
        and candidate.params == action.params
        and all(type(v) is type(action.params[k]) for k, v in candidate.params.items())
    )


def fact_recheck_calls(state: Any, requester_id: str) -> list[tuple[str, dict[str, str]]]:
    """Đúng bộ lời gọi B11 `_build` dùng để dựng `action.facts` (VPN: tool nhận `device_id`; intent khác: `module.target_calls`)."""
    intent = state.get("intent")
    slots = dict(state.get("slots") or {})
    if intent == "vpn":
        return vpn.target_calls(requester_id, slots["device_id"]) if slots.get("device_id") else []
    module = DIAGNOSERS.get(intent) if isinstance(intent, str) else None
    return [] if module is None else module.target_calls(requester_id, slots)


def fresh_facts(state: Any, results: list[Any], requester_id: str) -> dict[str, Any]:
    """Đúng hàm suy luận B11 `_build` trên kết quả đọc lại. VPN chỉ lấy `vpn.DEVICE_FACTS` (B11 chỉ làm mới phần máy)."""
    intent = state.get("intent")
    slots = dict(state.get("slots") or {})
    if intent == "vpn":
        diag = {t: None for t in vpn.TOOLS} | {r.tool: (None if r.empty else r.data) for r in results}
        _, facts = vpn.infer_vpn(diag, requester_id=requester_id, device_id=slots["device_id"])
        return {k: v for k, v in facts.items() if k in vpn.DEVICE_FACTS}
    module = DIAGNOSERS[intent]
    diag = {t: None for t in module.TOOLS} | {r.tool: r.data for r in results}
    _, facts = module.infer(diag, requester_id=requester_id, slots=slots)
    return dict(facts)
