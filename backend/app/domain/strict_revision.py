"""Explicit revision of a verified pending proposal, never implicit consent.

Only a complete, bounded replacement of known scope is accepted. The caller
invalidates all old authority and re-screens/reclassifies a new canonical
request; all policies and a new exact confirmation still apply.
"""
import re
from collections.abc import Mapping
from typing import Any

from app.domain.direct_action import parse_direct_action
from app.domain.requester_choice import StrictActionConsent
from app.domain.slot_evidence import whole_relative_integer

_READ_REDUCE = re.compile(
    r"(?:khoan|đổi lại|sửa lại|chỉ cần),? (?:chỉ )?(?:đọc|xem) "
    r"(?P<days>[1-9][0-9]{0,2}|[^\W\d_]+(?: [^\W\d_]+){0,5}) ngày(?: thôi)?"
    r"(?:,? (?:không|ko) (?:sửa|ghi|chỉnh sửa|lấy toàn quyền))?[.!]?",
    re.IGNORECASE,
)
_CANCEL_SCOPE = re.compile(r"(?:thôi,? )?(?:không|ko) (?:xin|cấp|gia hạn) (?:folder|thư mục|quyền) nữa[.!]?", re.IGNORECASE)
_PRODUCT = r"[A-Za-z0-9][A-Za-z0-9 .+#_-]{0,63}"
_SOFTWARE_REPLACE = re.compile(
    rf"(?:chỉ|chuyển sang|đổi sang) (?P<product>{_PRODUCT}?)(?: xem file thôi)?"
    rf"(?:,? (?:không|ko) phải (?P<other>{_PRODUCT}))?[.!]?", re.IGNORECASE,
)


def explicit_cancel(receipt: StrictActionConsent, text: str) -> bool:
    return receipt.operation.intent == "access" and _CANCEL_SCOPE.fullmatch(text.strip()) is not None


def replacement_request(state: Mapping[str, Any], receipt: StrictActionConsent, text: str) -> str | None:
    op = receipt.operation
    if state.get("strict_multi_choice") is not None or state.get("parent_ticket_id"):
        return None
    params = {p.name: p.value for p in op.parameters}
    value = " ".join(text.strip().split())
    if (op.action_type == "grant_permission" and op.intent == "access"
            and params.get("permission_level") in {"write", "full"}
            and (m := _READ_REDUCE.fullmatch(value)) is not None):
        days = whole_relative_integer(m["days"], "ngày")
        path = params.get("resource_path")
        old_days = params.get("duration_days")
        if isinstance(path, str) and isinstance(old_days, int) and days is not None and 1 <= days <= old_days:
            revised = f"Xin quyền đọc {path} {days} ngày"
            proof = parse_direct_action(revised)
            if proof and proof.slots() == {"action": "grant_permission", "resource_path": path, "permission_level": "read", "duration": str(days)}:
                return revised
    if op.action_type == "install_software" and op.intent == "software" and (m := _SOFTWARE_REPLACE.fullmatch(value)) is not None:
        product = m["product"].strip()
        alternative = m["other"]
        if alternative and alternative.casefold().strip() == product.casefold():
            return None
        # Device is not silently copied; it must be freshly selected or
        # independently verified sole eligible candidate in the new draft.
        revised = f"Cài {product} giúp tôi"
        proof = parse_direct_action(revised)
        if proof and proof.slots() == {"action": "install_software", "software_name": product}:
            return revised
    return None
