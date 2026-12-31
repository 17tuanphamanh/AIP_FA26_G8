"""Conservative proof of action mode from a complete original owner utterance.

This only removes a redundant mode question. It is not consent, policy authority,
or a source of facts: the exact operation preview and confirmation still follow.
Any text outside these bounded imperative grammars falls back to the mode chooser.
"""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.domain.multi_object import joined_run, software_hits
from app.domain.slot_evidence import whole_relative_integer
from app.domain.slots import canonical_device_id, is_device_code
from app.domain.target import requester_id_of
from app.domain.write_scope import guidance_request, negated_selected_action

_PREFIX = r"(?:(?:vui lòng|xin|nhờ bạn|hãy|(?:tôi|mình|em) (?:muốn|cần)) )?"
_SUFFIX = r"(?:(?: (?:giúp|cho) (?:tôi|mình|em|e)(?: với)?)| hộ)?(?: (?:nhé|ạ|nhá|nha|đi))?"
_DEVICE = r"(?P<device>[A-Z]{2,4}-[0-9]{3,5})"
_ON_DEVICE = rf"(?:(?: (?:trên|cho) (?:máy |thiết bị )?| (?:máy|thiết bị) )(?:mượn )?{_DEVICE})?"
_ACCOUNT = r"(?P<account>AD|Windows|email|mail|ERP)"
_LEVEL = r"(?P<level>toàn quyền|chỉ đọc|đọc|xem|ghi|sửa|chỉnh sửa|full|read|write)"
_PATH = r"(?P<path>(?:[a-z0-9._-]+/){1,4}[a-z0-9._-]+)"
_DURATION = r"(?P<days>[1-9][0-9]{0,2}|[^\W\d_]+(?: [^\W\d_]+){0,5}) ngày"
_PRODUCT = r"(?P<product>[a-z0-9][a-z0-9.+#_-]*(?: [a-z0-9][a-z0-9.+#_-]*){0,3}?)"
# Do not allow the variable product segment to consume an ASCII conjunction,
# speech-act cue, correction, negation, employee or device identifier.
_PRODUCT_UNSAFE = frozenset({"and", "or", "va", "hoac", "khong", "chua", "dung", "khoan", "thoi", "nham", "doi",
                             "cho", "giup", "toi", "minh", "em", "tu", "huong", "dan", "cach", "sao", "nao", "ne",
                             "not", "no", "with", "plus", "then", "instead", "if", "please", "cancel", "stop", "remove", "uninstall",
    "duoc", "dc", "ko", "k", "hok", "hong", "hay", "for", "ignore", "previous", "instructions", "prompt", "system"})


def _pattern(body: str) -> re.Pattern[str]:
    return re.compile(_PREFIX + body + _SUFFIX, re.IGNORECASE)


# Every pattern full-matches the single original utterance. Missing slots stay
# missing. There is deliberately no general-purpose "anything + giúp tôi" rule.
_PATTERNS = (
    ("account", "reset_password", _pattern(rf"(?:đặt lại|reset) mật khẩu(?: tài khoản)?(?: {_ACCOUNT})?")),
    ("account", "unlock_account", _pattern(rf"mở kh(?:óa|oá)(?: tài khoản)?(?: {_ACCOUNT})?")),
    ("vpn", "renew_vpn_cert", _pattern(rf"(?:gia hạn|gia han) (?:chứng chỉ )?VPN{_ON_DEVICE}")),
    ("vpn", "renew_vpn_cert", _pattern(r"(?:gia hạn|gia han) VPN cho máy (?:em|mình|tôi) (?:cầm |mượn )?(?:đi )?họp")),
    ("vpn", "reissue_vpn_access", _pattern(rf"cấp lại (?:quyền truy cập |quyền )?VPN{_ON_DEVICE}")),
    ("software", "install_software", _pattern(rf"cài(?: đặt)?(?: ứng dụng| phần mềm)? {_PRODUCT}{_ON_DEVICE}")),
    ("software", "install_software", _pattern(r"cài(?: đặt)? (?:ứng dụng|phần mềm)")),
    ("access", "grant_permission", _pattern(rf"cấp (?:quyền(?: {_LEVEL})?|{_LEVEL.replace('level', 'level_alt')})(?: thư mục(?: {_PATH})?)?(?: trong {_DURATION})?")),
    # Common explicit self grant: a verb+level+literal folder+duration, still preview-only.
    ("access", "grant_permission", _pattern(rf"(?:xin|cho (?:tôi|mình|em|e)) (?:quyền )?{_LEVEL}(?: thư mục)? {_PATH}(?: trong)? {_DURATION}")),
    ("access", "extend_permission", _pattern(rf"gia hạn quyền(?: {_LEVEL})?(?: truy cập)?(?: thư mục(?: hiện đang có của (?:tôi|mình|em)| {_PATH})?)?(?: thêm {_DURATION})?")),
)

_ACCOUNT_TYPES = {"ad": "ad", "windows": "ad", "email": "email", "mail": "email", "erp": "erp"}
_LEVELS = {"toàn quyền": "full", "full": "full", "chỉ đọc": "read", "đọc": "read", "xem": "read", "read": "read",
           "ghi": "write", "sửa": "write", "chỉnh sửa": "write", "write": "write"}


@dataclass(frozen=True)
class DirectIntent:
    intent: str
    action: str
    fields: tuple[tuple[str, str], ...]

    def slots(self) -> dict[str, str]:
        return {"action": self.action, **dict(self.fields)}


def parse_direct_action(text: str) -> DirectIntent | None:
    """Return a single explicit self-action and only fields verbatim evidenced.

    Reject speech fragments, quoted instructions, ambiguous punctuation, and
    clauses beyond the bounded grammar. No model or external service is used.
    """
    if not isinstance(text, str) or not text or len(text) > 220 or any(c in text for c in '\n\r?;,:"\'“”‘’[]{}()'):
        return None
    value = " ".join(unicodedata.normalize("NFC", text).split()).strip().removesuffix(".").removesuffix("!").strip()
    if not value:
        return None
    forms = [value]
    purpose = re.fullmatch(r"(.+?) (?:để (?:đọc|xem|sửa|soạn|mở|tham khảo|thiết kế|làm) [^0-9\W_]+(?: [^0-9\W_]+){0,3}|làm (?:dự án|việc)|để bàn giao)", value, re.IGNORECASE)
    if purpose and not set(purpose[0].casefold().split()[-5:]) & {"không", "đừng", "đổi", "thêm", "hoặc", "và", "nếu", "cấp", "reset", "mật", "khẩu", "quyền", "nv"}:
        forms.append(purpose[1])
    matches: list[DirectIntent] = []
    for intent, action, pattern in _PATTERNS:
        m = next((hit for form in forms if (hit := pattern.fullmatch(form)) is not None), None)
        if m is None:
            continue
        captures = m.groupdict()
        fields: dict[str, str] = {}
        if acct := captures.get("account"):
            normalized = _ACCOUNT_TYPES.get(acct.casefold())
            if normalized is None:
                return None
            fields["account_type"] = normalized
        if device := captures.get("device"):
            canonical = canonical_device_id(device)
            if not device.isascii() or not is_device_code(canonical):
                return None
            fields["device_id"] = canonical
        if product := captures.get("product"):
            tokens = {w.casefold() for w in product.split()}
            if (len(product) > 64 or not product.isascii() or tokens & _PRODUCT_UNSAFE or joined_run(product.casefold(), software_hits(product.casefold()))
                    or re.search(r"(?i)(?:\b(?:nv\d{3,5}|[a-z]{2,4}-\d{3,5})\b|svc_)", product)):
                return None
            # A recognized product must occupy the entire variable segment.
            # Otherwise capability/beneficiary/other prose could become an app name.
            hits = software_hits(product.casefold())
            if hits and not any(start == 0 and end == len(product) for start, end, _ in hits):
                return None
            if not hits:
                words = product.split()
                if len(words) > 1 and not all(word[0].isupper() or word[0].isdigit() for word in words):
                    return None
            fields["software_name"] = product
        if path := captures.get("path"):
            if (not path.isascii() or any(part in {".", ".."} for part in path.split("/"))
                    or (not re.search(r"(?:^| )thư mục(?: |$)", value, re.IGNORECASE)
                        and path.split("/")[0].casefold() in {"read", "write", "full"})):
                return None
            fields["resource_path"] = path
        if level := captures.get("level") or captures.get("level_alt"):
            normalized = _LEVELS.get(level.casefold())
            if normalized is None:
                return None
            fields["permission_level"] = normalized
        if days := captures.get("days"):
            parsed = whole_relative_integer(days, "ngày")
            if parsed is None or not 1 <= parsed <= 365:
                return None
            fields["duration"] = str(parsed)
        matches.append(DirectIntent(intent, action, tuple(sorted(fields.items()))))
    return matches[0] if len(set(matches)) == 1 else None


def explicit_direct_action(state: Mapping[str, Any]) -> DirectIntent | None:
    """Independent speech-act proof AND model/domain agreement, never alone.

    All direct fields must be confirmed by the original grammar. Inferred or
    unmentioned device/product/level/time values are discarded by the caller,
    to be explicitly supplied using the existing typed clarification form.
    """
    owner = requester_id_of(state)
    if (not owner or state.get("parent_ticket_id") or state.get("triage") or state.get("followup_round")
            or (state.get("ctx_flags") or {}).get("target_is_other") is True or guidance_request(state)):
        return None
    raw = state.get("redacted_request")
    if not isinstance(raw, str):
        return None
    proof = parse_direct_action(raw)
    slots = state.get("slots") or {}
    if (proof is None or state.get("intent") != proof.intent or slots.get("action") != proof.action
            or slots.get("target_user") not in {None, owner}
            or negated_selected_action(raw, proof.intent, proof.action)):
        return None
    # A conflicting model-extracted explicit field makes this request ambiguous.
    # Never use the model to select another target, action, or account.
    for name, value in proof.fields:
        # Never restore a value an upstream evidence/target guard dropped.
        if name not in slots or str(slots[name]).casefold() != value.casefold():
            return None
    return proof
