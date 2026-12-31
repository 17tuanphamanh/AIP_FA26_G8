"""Explicit mode receipts and exact, code-owned clarification for opt-in Strict tickets.

A strict draft is never revised by a model extraction. The only accepted free
reply is an exact value for the single missing field; multiple fields use
explicit labels. Unknown fields, old fields, residual prose, cancellation or
ambiguous values stop the draft. Existing validators still run per value.
"""
import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from app.domain.direct_action import parse_direct_action
from app.domain.requester_choice import (
    DirectActionModeReceipt,
    NeedChoice,
    read_direct_action_mode,
    read_need_choice,
)
from app.domain.slots import (
    IntentSlots,
    canonical_device_id,
    is_device_code,
    sanitize_slots,
)
from app.domain.target import requester_id_of

READ_ACTIONS = frozenset({"view_permissions", "check_vpn_status"})
_READ_BY_INTENT = {"access": "view_permissions", "vpn": "check_vpn_status"}
_ACTION_CAPABLE = frozenset({"account", "vpn", "software", "access"})
_LABELS = {
    "action": "Thao tác",
    "account_type": "Loại tài khoản",
    "target_user": "Mã nhân viên",
    "device_id": "Mã máy",
    "software_name": "Tên phần mềm",
    "resource_path": "Đường dẫn",
    "permission_level": "Mức quyền",
    "duration": "Số ngày",
}
_ACTIONS = {
    "reset_password": ("đặt lại mật khẩu", "reset mật khẩu"),
    "unlock_account": ("mở khóa tài khoản", "mở khoá tài khoản", "mở khóa", "mở khoá"),
    "renew_vpn_cert": ("gia hạn chứng chỉ VPN", "gia hạn"),
    "reissue_vpn_access": ("cấp lại quyền VPN", "cấp lại"),
    "check_vpn_status": ("kiểm tra tình trạng VPN", "kiểm tra VPN"),
    "install_software": ("cài phần mềm", "cài đặt"),
    "view_permissions": ("xem quyền đang có",),
    "grant_permission": ("xin quyền mới", "cấp quyền mới"),
    "extend_permission": ("gia hạn quyền đã có", "gia hạn quyền"),
}
_ENUMS = {
    "account_type": {"ad": ("AD", "Windows"), "email": ("email", "mail"), "erp": ("ERP",)},
    "permission_level": {"read": ("chỉ đọc", "đọc", "read"), "write": ("chỉnh sửa", "ghi", "write"),
                         "full": ("toàn quyền", "full")},
    "action": _ACTIONS,
}
_EXAMPLES = {
    "target_user": "nv123",
    "device_id": "LAP-1234",
    "software_name": "tên chính xác của phần mềm",
    "resource_path": "phong-ban/thu-muc",
    "duration": "30",
}
_STOP_WORDS = frozenset({"cancel", "stop", "no", "không", "khong", "hủy", "huỷ", "huy", "thôi", "thoi", "bỏ", "bo",
                         "nhầm", "nham", "none", "unknown"})
_LABELLED = re.compile(r"([^:=\n;]+)\s*[:=]\s*([^:=\n;]+)")
_TARGET_BARE = re.compile(r"(?:nv[0-9]{3,5}|[a-z0-9]+(?:_[a-z0-9]+)+)", re.IGNORECASE)
_PRODUCT_BARE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+#-]{0,63}")


def _key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def strict_enabled(state: Mapping[str, Any], configured: bool) -> bool:
    """Sticky ticket choice: disabling the process flag cannot undo a pending transaction."""
    return configured or state.get("strict_transaction_required") is True


def foreign_personal_account_read_blocked(state: Mapping[str, Any], slots: Mapping[str, Any]) -> bool:
    """Ordinary requester has no authority to read a coworker's private account facts.

    Service-account workflows (R03) remain separate. IT/manager role policies and
    the legacy branch are unchanged; this function only gates Strict callers.
    """
    if state.get("intent") != "account":
        return False
    requester = state.get("requester_context")
    role = requester.get("role") if isinstance(requester, Mapping) else getattr(requester, "role", None)
    target = slots.get("target_user")
    owner = requester_id_of(state)
    return bool(role == "employee" and owner and isinstance(target, str) and target != owner
                and (re.fullmatch(r"nv[0-9]{3,5}", target, re.IGNORECASE) is not None
                     or slots.get("action") not in {"reset_password", "unlock_account"}))


def potential_write(intent: str, slots: Mapping[str, Any]) -> bool:
    read_action = _READ_BY_INTENT.get(intent)
    return intent in _ACTION_CAPABLE and (read_action is None or slots.get("action") != read_action)


def action_mode_receipt(state: Mapping[str, Any], now: datetime) -> NeedChoice | DirectActionModeReceipt | None:
    """Validate either original clicked mode or bounded direct intent, never scope consent."""
    raw = state.get("strict_mode_receipt")
    receipt = (read_direct_action_mode(raw) if isinstance(raw, dict) and raw.get("source") == "direct_request"
               else read_need_choice(raw))
    if (receipt is None or receipt.selected != "action" or receipt.ticket_id != state.get("ticket_id")
            or receipt.requester_id != requester_id_of(state) or state.get("strict_mode_selected") != "action"
            or now >= receipt.expires_at):
        return None
    if isinstance(receipt, DirectActionModeReceipt):
        request = state.get("redacted_request")
        if not isinstance(request, str):
            return None
        proof = parse_direct_action(request)
        slots = state.get("slots") or {}
        if (not receipt.requester_id or proof is None or not receipt.binds_request(request) or receipt.intent != proof.intent
                or receipt.action_type != proof.action or receipt.fields != proof.fields
                or state.get("intent") != proof.intent or slots.get("action") != proof.action
                or state.get("parent_ticket_id") or state.get("triage") or state.get("followup_round")
                or (state.get("ctx_flags") or {}).get("target_is_other") is True
                or slots.get("target_user") not in (None, receipt.requester_id)
                or any(slots.get(k) != v for k, v in receipt.fields)):
            return None
    return receipt


def valid_action_mode(state: Mapping[str, Any], now: datetime) -> bool:
    return action_mode_receipt(state, now) is not None


def strict_question(spec: IntentSlots, missing: Sequence[str]) -> str | None:
    if not missing or any(slot not in _LABELS for slot in missing):
        return None
    lines = ["Chỉ bổ sung thông tin còn thiếu theo mẫu; không đổi thông tin cũ."]
    for slot in missing:
        if slot in _ENUMS:
            enums = _ENUMS[slot]
            allowed = spec.action_types if slot == "action" else tuple(enums)
            choices = " | ".join(enums[value][0] for value in allowed if value in enums)
            lines.append(f"{_LABELS[slot]}: {choices}")
        else:
            lines.append(f"{_LABELS[slot]}: {_EXAMPLES[slot]}")
    if len(missing) == 1:
        lines.append("Có thể chỉ nhập một giá trị đúng.")
    else:
        lines.append("Mỗi thông tin một dòng có nhãn.")
    lines.append("Muốn đổi yêu cầu: tạo yêu cầu mới.")
    return "\n".join(lines)


def _literal(slot: str, value: str, *, labelled: bool, prefixes: frozenset[str]) -> str | None:
    """Exact, finite slot grammar; never interpret mixed natural language."""
    lowered = _key(value)
    if lowered in _STOP_WORDS or not value.strip():
        return None
    if slot in _ENUMS:
        return next((canonical for canonical, names in _ENUMS[slot].items()
                     if lowered in {_key(name) for name in names}), None)
    if slot == "device_id":
        canonical = canonical_device_id(value.strip().upper(), prefixes)
        return canonical if is_device_code(canonical, prefixes) else None
    if slot == "duration":
        return value if re.fullmatch(r"[1-9][0-9]{0,2}", value) else None
    if slot == "target_user":
        # Unlabelled free words are not assumed to be user IDs.
        return value if labelled or _TARGET_BARE.fullmatch(value) else None
    if slot == "software_name":
        # Multiword products need the explicit field label; never silently
        # treat prose as a product name based on LLM extraction.
        return value if labelled or _PRODUCT_BARE.fullmatch(value) else None
    if slot == "resource_path":
        return value if labelled or "/" in value else None
    return None


def strict_slot_reply(spec: IntentSlots, missing: Sequence[str], text: str, *,
                      prefixes: frozenset[str]) -> dict[str, str] | None:
    """Decode only the explicit fields currently requested, atomically.

    No partial acceptance: stale/extra/duplicate/invalid fields invalidate the
    reply. Each literal is checked by the normal slot specification and evidence
    sanitizer against its exact source text.
    """
    allowed = set(missing)
    if not allowed or any(slot not in _LABELS for slot in allowed):
        return None
    source = unicodedata.normalize("NFC", text).strip()
    if not source:
        return None
    aliases = {_key(label): slot for slot, label in _LABELS.items()} | {slot: slot for slot in _LABELS}
    if ":" in source or "=" in source or "\n" in source or ";" in source:
        fields: list[tuple[str, str, bool]] = []
        for raw_line in re.split(r"[\n;]", source):
            match = _LABELLED.fullmatch(raw_line.strip())
            if match is None or (slot := aliases.get(_key(match[1]))) is None:
                return None
            fields.append((slot, match[2].strip(), True))
    elif len(allowed) == 1:
        fields = [(next(iter(allowed)), source, False)]
    else:
        return None
    result: dict[str, str] = {}
    for slot, value, labelled in fields:
        if slot not in allowed or slot in result:
            return None
        canonical = _literal(slot, value, labelled=labelled, prefixes=prefixes)
        if canonical is None:
            return None
        clean, dropped = sanitize_slots(spec, {slot: canonical}, text=value, allowed=frozenset({slot}),
                                       device_prefixes=prefixes)
        if dropped or clean != {slot: canonical}:
            return None
        result.update(clean)
    return result or None
