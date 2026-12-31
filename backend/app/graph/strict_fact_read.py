"""Strict facts-first answers: exact self-scope reads, no authority or write.

This module recognizes only bounded speech acts and agrees with B3's clean
intent/slots. It never changes graph state, sends a notification, searches all
users, calls a model, or issues an execution receipt. The caller owns the
output guard, private conversation, receipt invalidation and routing.
"""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.core.textnorm import fold_diacritics
from app.domain.action import build_action, normalize_software_name
from app.domain.context import RequesterContext, role_from_groups
from app.domain.direct_action import explicit_direct_action, parse_direct_action
from app.domain.target import requester_id_of
from app.domain.write_scope import guidance_request, negated_selected_action
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.rag.models import RetrievalSystemError
from app.risk.context import build_ctx
from app.risk.policy_engine import evaluate
from app.tools.models import (
    AccountStatus,
    AdUser,
    CatalogEntry,
    DeviceList,
    InstalledList,
    PermissionEntry,
    PermissionList,
)


@dataclass(frozen=True)
class FactRead:
    kind: Literal["answer", "route"]
    text: str | None
    outcome: str
    event: str
    slots: dict[str, str] = field(default_factory=dict)
    rule_id: str | None = None
    tools: tuple[str, ...] = ()


_PATH = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+){1,4}")
_PRODUCT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .+#-]{0,63}")
_DEVICE = re.compile(r"[A-Z]{2,4}-[0-9]{3,5}")
_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){0,3}")
_SELF = r"(?:toi|minh|em|e)"
_POLITE = r"(?: (?:nhe|a|nha|voi))?"
_ACCOUNTS = {
    "ad": "ad",
    "windows": "ad",
    "email": "email",
    "mail": "email",
    "erp": "erp",
}
_LABELS = {"ad": "AD", "email": "email", "erp": "ERP"}
_LEVELS = {"read": "chỉ đọc", "write": "chỉnh sửa", "full": "toàn quyền"}
_RANK = {"read": 0, "write": 1, "full": 2}
_ACCOUNT = r"(?P<account>ad|windows|email|mail|erp)"
_CHECK = r"(?:xem|kiem tra|check)(?: giup| ho)?"
_LOCKED = r"(?:co )?(?:dang )?(?:bi )?(?:khoa|locked)(?: khong| ko| k| chua)"
_ACCOUNT_QUESTION = (
    re.compile(
        rf"(?:may (?:cty|cong ty|tinh)(?: cu)? (?:bao|hien) account locked, )?"
        rf"{_CHECK} {_SELF} (?:tai khoan )?{_ACCOUNT} {_LOCKED}{_POLITE}[?]?"
        r"(?:[. ]+(?:chua can mo(?: khoa)?|chi xem,? chua mo khoa))?"
    ),
    re.compile(
        rf"{_CHECK} (?:tai khoan )?{_ACCOUNT} cua {_SELF} {_LOCKED}{_POLITE}[?]?"
    ),
    re.compile(
        rf"{_SELF} quen (?:pass|mat khau) hay khoa (?:ko|khong) ro[.,] "
        rf"xem (?:trc|truoc) tai khoan {_ACCOUNT}{_POLITE}"
    ),
)
_VPN_QUESTION = (
    re.compile(
        rf"vpn (?:cua )?{_SELF} (?:con han(?: khong| ko| k| chua)?|het han chua|"
        rf"con hieu luc(?: khong| ko)?|con den hom nao|het han khi nao|con bao nhieu ngay){_POLITE}(?: a)?[?]?"
    ),
    re.compile(
        rf"{_CHECK} (?:han|thoi han|ngay het han) (?:cua )?vpn (?:cua )?{_SELF}{_POLITE}[?]?"
    ),
)
_CONTEXT_ACL_READ = re.compile(
    rf"(?:ko|khong) doi gi ca,? chi can biet hom nay {_SELF} "
    rf"(?:mo xem|doc|xem) (?:dc|duoc) (?:ko|khong|k){_POLITE}[?]?"
)


def _normalized(text: str) -> str | None:
    # Never collapse quoted text, multiline instructions or control characters
    # into an otherwise matching positive speech act.
    if not isinstance(text, str) or len(text) > 260 or not text.strip():
        return None
    if any(c in text for c in "\n\r;:\"'“”‘’[]{}<>") or any(
        unicodedata.category(c) in {"Cf", "Cc"} for c in text
    ):
        return None
    return " ".join(unicodedata.normalize("NFC", text).strip().split()).rstrip(".")


def _fold(text: str) -> str:
    return fold_diacritics(text.casefold())


def _self_scope(state: Mapping[str, Any], *, contextual: bool) -> bool:
    uid = requester_id_of(state)
    slots = state.get("slots") or {}
    consent = state.get("action_consent") or {}
    return bool(
        uid
        and slots.get("target_user") in (None, uid)
        and (state.get("ctx_flags") or {}).get("target_is_other", False) is False
        and not state.get("parent_ticket_id")
        and not state.get("triage")
        and not state.get("followup_round")
        and not state.get("approval_id")
        and not state.get("approval_result")
        and not state.get("execution")
        and (
            not consent
            or (
                contextual
                and isinstance(consent, dict)
                and consent.get("selected") is None
            )
        )
        and (contextual or not state.get("need_choice"))
    )


def _grounded_path(path: Any, source: str) -> str | None:
    if not isinstance(path, str) or not _PATH.fullmatch(path) or len(path) > 90:
        return None
    if any(p in {".", ".."} for p in path.split("/")):
        return None
    # Paths are keys and case-sensitive. Do not reconstruct case or accept a
    # substring of another path, URL or traversal expression.
    if re.search(rf"(?<![\w./-]){re.escape(path)}(?![\w./-])", source) is None:
        return None
    return path


def _account_read(state: Mapping[str, Any], folded: str) -> str | None:
    slots = state.get("slots") or {}
    if state.get("intent") != "account" or slots.get("action") is not None:
        return None
    for pattern in _ACCOUNT_QUESTION:
        if match := pattern.fullmatch(folded):
            account = _ACCOUNTS[match["account"]]
            return account if slots.get("account_type") == account else None
    return None


def _acl_question(folded: str, path: str) -> bool:
    p = re.escape(path.casefold())
    # Level/expiry questions are read-only; full matching bars a second
    # operation after the question, regardless of the B3 hint.
    patterns = (
        (
            rf"(?:check xem|kiem tra|xem|tra cuu)(?: giup| ho)? {_SELF} (?:dang )?"
            rf"(?:duoc sua hay chi xem|co quyen gi|co quyen truy cap|co duoc xem|duoc xem|co duoc doc)"
            rf" (?:thu muc|folder) {p}[?]?(?: con (?:bn|bao nhieu) ngay[?]?)?{_POLITE}"
        ),
        (
            rf"(?:quyen|quyen truy cap) cua {_SELF} (?:o|vao) (?:thu muc|folder) {p}"
            rf" (?:con bao nhieu ngay|het han khi nao|con hieu luc khong)[?]?{_POLITE}"
        ),
    )
    return any(re.fullmatch(pattern, folded) is not None for pattern in patterns)


def _vpn_route(state: Mapping[str, Any], folded: str) -> FactRead | None:
    slots = state.get("slots") or {}
    if state.get("intent") != "vpn" or slots.get("action") not in (
        None,
        "check_vpn_status",
    ):
        return None
    if not any(pattern.fullmatch(folded) for pattern in _VPN_QUESTION):
        return None
    # Explicit own read. B11 obtains or rechecks the target and R16, never
    # infer a write. A B6 sole-device slot is retained only if ownership was
    # verified and the code is canonical; B11 freshly validates it again.
    clean = {"action": "check_vpn_status"}
    device = slots.get("device_id")
    if (
        isinstance(device, str)
        and _DEVICE.fullmatch(device)
        and (state.get("facts") or {}).get("device_owner_is_requester") is True
    ):
        clean["device_id"] = device
    return FactRead("route", None, "read_status", "strict_vpn_status", clean, "R16")


def _software_request(
    state: Mapping[str, Any], folded: str
) -> tuple[str, str | None, bool] | None:
    slots = state.get("slots") or {}
    if state.get("intent") != "software":
        return None
    raw = slots.get("software_name")
    if not isinstance(raw, str) or not raw.isascii() or not _PRODUCT.fullmatch(raw):
        return None
    product = re.escape(raw.casefold())
    # Exact product occupies the entire bounded variable segment, and must be
    # the actual sanitized B3 slot. Read and action intent agree separately.
    read = (
        rf"(?:kiem tra|check|xem)(?: giup| ho)? (?:{_SELF} )?{product} da cai chua"
        rf"(?: de {_SELF} (?:mo|doc|xem) file)?{_POLITE}[?]?"
    )
    read_status = (
        rf"may(?: tinh)? (?:cua )?{_SELF} (?:da )?co (?:ung dung |phan mem )?{product} (?:chua|khong|ko|k){_POLITE}[?]?",
        rf"{product} (?:da )?(?:co|cai) tren may(?: tinh)? (?:cua )?{_SELF} (?:chua|khong|ko|k){_POLITE}[?]?",
    )
    if slots.get("action") is None and (
        re.fullmatch(read, folded) or any(re.fullmatch(pattern, folded) for pattern in read_status)
    ):
        return raw, None, True
    if slots.get("action") != "install_software":
        return None
    proof = explicit_direct_action(state)
    if (
        proof is not None
        and proof.intent == "software"
        and proof.action == "install_software"
    ):
        fields = dict(proof.fields)
        name = fields.get("software_name")
        if isinstance(name, str) and name.casefold() == raw.casefold():
            return raw, fields.get("device_id"), False
    informal = rf"{_SELF} can {product} (?:doc|xem|mo) file, cai(?: ho| giup){_POLITE}"
    return (raw, None, False) if re.fullmatch(informal, folded) else None


async def _fresh_requester(
    state: Mapping[str, Any], deps: NodeDeps
) -> RequesterContext | None:
    uid = requester_id_of(state)
    now = current_run().clock.now()
    locked = await deps.identity.locked_until(uid)
    if not uid or (locked is not None and locked > now):
        return None
    ad, error, _ = await deps.directory.call(
        "ad_get_user", {"user_id": uid}, caller_step="B11"
    )
    if (
        error
        or not isinstance(ad, AdUser)
        or ad.user_id != uid
        or not ad.account.enabled
        or ad.employment_status not in {"active", "probation"}
        or role_from_groups(ad.groups) is None
    ):
        return None
    return RequesterContext.from_ad(ad, now)


def _answer(
    text: str,
    outcome: str,
    event: str,
    *,
    rule: str | None = None,
    tools: tuple[str, ...] = (),
) -> FactRead:
    return FactRead("answer", text, outcome, event, rule_id=rule, tools=tools)


async def _read_account(
    state: Mapping[str, Any], deps: NodeDeps, account: str
) -> FactRead:
    event = "strict_account_status"
    tools: tuple[str, ...] = ("ad_get_user",)
    requester = await _fresh_requester(state, deps)
    if requester is None:
        return _answer(
            "Mình chưa xác minh được tài khoản của bạn. Chưa thực hiện thao tác nào.",
            "identity_unavailable",
            event,
            tools=tools,
        )
    data, error, _ = await deps.directory.call(
        "check_account_status",
        {"user_id": requester.user_id, "account_type": account},
        caller_step="B11",
    )
    tools += ("check_account_status",)
    label = _LABELS[account]
    if (
        error
        or not isinstance(data, AccountStatus)
        or data.user_id != requester.user_id
        or data.account.account_type != account
    ):
        return _answer(
            f"Mình chưa đọc được trạng thái chính xác của tài khoản {label} của bạn. Chưa mở khóa hay đặt lại mật khẩu.",
            "directory_unavailable",
            event,
            tools=tools,
        )
    if not data.account.enabled or data.employment_status not in {
        "active",
        "probation",
    }:
        status = "hiện không được bật"
        suggestion = "Nếu cần khôi phục, IT cần kiểm tra tình trạng tài khoản."
    elif data.account.locked:
        status = "đang bị khóa"
        reason = {
            "bad_password": " do nhập sai mật khẩu",
            "admin": " do quản trị viên",
            "inactivity": " do không hoạt động",
        }.get(data.account.lock_reason or "", "")
        status += reason
        suggestion = "Nếu bạn muốn mở khóa, hãy tạo yêu cầu mở khóa riêng."
    else:
        status = "hiện không bị khóa"
        suggestion = "Nếu vẫn đăng nhập không được, cần kiểm tra mật khẩu hoặc lỗi đăng nhập riêng."
    return _answer(
        f"Mình đã kiểm tra: tài khoản {label} của bạn {status}. Chưa mở khóa hay đặt lại mật khẩu. {suggestion}",
        "verified",
        event,
        tools=tools,
    )


async def _acl_record(
    state: Mapping[str, Any], deps: NodeDeps, path: str
) -> tuple[PermissionEntry | None, str, tuple[str, ...]]:
    requester = await _fresh_requester(state, deps)
    tools: tuple[str, ...] = ("ad_get_user",)
    if requester is None:
        return None, "identity_unavailable", tools
    meta = deps.action_metadata["access"]
    try:
        available = await deps.rag.procedure_available(
            meta["view_permissions"].procedure_doc, requester
        )
    except RetrievalSystemError:
        return None, "procedure_unavailable", tools
    if not available.available:
        return None, "procedure_unavailable", tools
    action = build_action(
        "access",
        {"action": "view_permissions", "resource_path": path},
        {},
        requester,
        meta,
    )
    ctx = build_ctx(
        {
            "requester_context": requester,
            "intended_action": action,
            "ctx_flags": state.get("ctx_flags"),
        },
        current_run().clock.now(),
        deps.business_hours,
    )
    verdict = evaluate(action, ctx)
    if (verdict.decision, verdict.rule_id) != ("allow", "R06"):
        return None, "not_allowed", tools
    data, error, _ = await deps.directory.call(
        "check_current_permissions",
        {"user_id": requester.user_id, "resource_path": path},
        caller_step="B11",
    )
    tools += ("check_current_permissions",)
    if error or not isinstance(data, PermissionList):
        return None, "directory_unavailable", tools
    if any(row.path != path for row in data.root) or len(data.root) > 1:
        return None, "ambiguous_records", tools
    return (data.root[0], "ok", tools) if data.root else (None, "no_record", tools)


def _active(row: PermissionEntry, now: Any) -> bool:
    return row.status == "active" and (
        row.expires_at is None
        or (row.expires_at.tzinfo is not None and row.expires_at > now)
    )


def _record_text(row: PermissionEntry, path: str, deps: NodeDeps) -> str:
    now = current_run().clock.now()
    level = _LEVELS[row.level]
    if row.expires_at is None and _active(row, now):
        return f"Thư mục {path}: bạn đang có quyền {level}, không thời hạn."
    if row.expires_at is None or row.expires_at.tzinfo is None:
        return f"Thư mục {path}: chưa xác minh được thời hạn hiện tại."
    end = row.expires_at.astimezone(ZoneInfo(deps.business_hours.tz)).strftime(
        "%d/%m/%Y %H:%M"
    )
    if not _active(row, now):
        return f"Thư mục {path}: quyền {level} đã hết hiệu lực, hạn ghi nhận {end}."
    # Whole elapsed 24h periods, not calendar rounding up. Under one day is
    # reported truthfully with the exact local date/time.
    days = (row.expires_at - now).days
    remain = f"còn {days} ngày" if days >= 1 else "còn dưới 1 ngày"
    return f"Thư mục {path}: bạn đang có quyền {level}, {remain} (hết hạn {end})."


async def _read_acl(state: Mapping[str, Any], deps: NodeDeps, path: str) -> FactRead:
    row, outcome, tools = await _acl_record(state, deps, path)
    event = "strict_acl_status"
    if row is not None:
        return _answer(
            _record_text(row, path, deps) + " Mình chỉ kiểm tra, chưa thay đổi quyền.",
            "verified",
            event,
            rule="R06",
            tools=tools,
        )
    if outcome == "no_record":
        text = f"Mình chưa thấy quyền trực tiếp của bạn trên thư mục {path} trong hệ thống. Chưa thay đổi quyền."
    else:
        text = "Mình chưa xác minh được quyền hiện tại của bạn trên thư mục đã nêu. Chưa thay đổi quyền."
    return _answer(
        text,
        outcome,
        event,
        rule="R06" if outcome == "no_record" else None,
        tools=tools,
    )


async def _already_sufficient(
    state: Mapping[str, Any], deps: NodeDeps, path: str, level: str, days: int
) -> FactRead | None:
    row, outcome, tools = await _acl_record(state, deps, path)
    event = "strict_existing_access"
    if outcome == "ambiguous_records":
        return _answer(
            "Mình thấy dữ liệu quyền hiện tại không xác định được duy nhất. Chưa cấp lại hoặc thay đổi quyền; IT cần kiểm tra.",
            outcome,
            event,
            tools=tools,
        )
    now = current_run().clock.now()
    if row is None or not _active(row, now) or _RANK[row.level] < _RANK[level]:
        return None  # Normal exact grant/IT policy path; do not invent facts.
    sufficient = row.expires_at is None or row.expires_at >= now + timedelta(days=days)
    if sufficient:
        text = (
            _record_text(row, path, deps)
            + f" Quyền hiện tại đã đáp ứng quyền {_LEVELS[level]} trong {days} ngày bạn cần."
            " Không cần cấp lại; mình chưa thay đổi quyền."
        )
        return _answer(text, "already_sufficient", event, rule="R06", tools=tools)
    if _RANK[row.level] > _RANK[level]:
        text = (
            _record_text(row, path, deps)
            + f" Quyền hiện tại cao hơn quyền {_LEVELS[level]} nhưng không đủ {days} ngày."
            " Mình không hạ mức quyền hiện có. Nếu cần kéo dài, hãy tạo yêu cầu gia hạn đúng quyền hoặc nhờ IT kiểm tra."
        )
        return _answer(text, "stronger_existing", event, rule="R06", tools=tools)
    return None


async def _read_software(
    state: Mapping[str, Any],
    deps: NodeDeps,
    name: str,
    device_id: str | None,
    read_only: bool,
) -> FactRead | None:
    event = "strict_installed_status"
    tools: tuple[str, ...] = ("ad_get_user",)
    requester = await _fresh_requester(state, deps)
    unavailable = "Mình chưa xác minh được phần mềm đã cài trên thiết bị của bạn. Chưa cài hoặc thay đổi gì."
    if requester is None:
        return (
            _answer(unavailable, "identity_unavailable", event, tools=tools)
            if read_only
            else None
        )
    devargs = {
        "user_id": requester.user_id,
        **({"device_id": device_id} if device_id else {}),
    }
    devices, error, _ = await deps.directory.call(
        "check_device_registered", devargs, caller_step="B11"
    )
    tools += ("check_device_registered",)
    if error or not isinstance(devices, DeviceList) or len(devices.root) != 1:
        return (
            _answer(unavailable, "device_unavailable", event, tools=tools)
            if read_only
            else None
        )
    dev = devices.root[0]
    existing = (state.get("slots") or {}).get("device_id")
    if (
        dev.owner_id != requester.user_id
        or not dev.registered
        or not _DEVICE.fullmatch(dev.device_id)
        or device_id not in (None, dev.device_id)
        or existing not in (None, dev.device_id)
    ):
        return (
            _answer(unavailable, "device_unavailable", event, tools=tools)
            if read_only
            else None
        )
    catalog, error, _ = await deps.directory.call(
        "check_catalog_entry",
        {"software_name": normalize_software_name(name)},
        caller_step="B11",
    )
    tools += ("check_catalog_entry",)
    if (
        error
        or not isinstance(catalog, CatalogEntry)
        or not catalog.in_catalog
        or catalog.prohibited
        or catalog.name != normalize_software_name(name)
    ):
        # An installed forbidden or unknown package does not mean authorized
        # to use; preserve existing catalog and policy path for install.
        return (
            _answer(
                "Mình chưa xác minh được phần mềm đúng trong danh mục cho phép, nên không khẳng định đã cài hoặc sử dụng được.",
                "catalog_unavailable",
                event,
                tools=tools,
            )
            if read_only
            else None
        )
    installed, error, _ = await deps.directory.call(
        "check_installed_list",
        {"device_id": dev.device_id},
        caller_step="B11",
    )
    tools += ("check_installed_list",)
    if error or not isinstance(installed, InstalledList):
        return (
            _answer(
                unavailable + " Bạn có thể yêu cầu kiểm tra lại.",
                "directory_unavailable",
                event,
                tools=tools,
            )
            if read_only
            else None
        )
    matches = [row for row in installed.root if row.name == catalog.name]
    if len(matches) > 1:
        return (
            _answer(unavailable, "ambiguous_records", event, tools=tools)
            if read_only
            else None
        )
    if not matches:
        return (
            _answer(
                f"Mình chưa thấy {name} trong danh sách đã cài trên máy {dev.device_id}. Chưa thực hiện cài đặt.",
                "not_installed",
                event,
                tools=tools,
            )
            if read_only
            else None
        )
    version = matches[0].version
    valid_version = f" (phiên bản {version})" if _VERSION.fullmatch(version) else ""
    next_step = (
        " Bạn có thể tìm tên ứng dụng trong menu Start."
        if "windows" in dev.os.casefold()
        else " Bạn có thể tìm tên ứng dụng trong danh sách ứng dụng đã cài."
    )
    # Existing actual installation = no write, no new license/approval; no
    # guarantee of license validity, configuration or successful app launch.
    text = f"Mình đã kiểm tra: {name}{valid_version} có sẵn trên máy {dev.device_id}. Mình chưa cài lại.{next_step} Mình chưa kiểm tra giấy phép hay lỗi khi mở ứng dụng."
    return _answer(text, "already_installed", event, tools=tools)


def _read_grant_scope(state: Mapping[str, Any], path: str) -> tuple[str, int] | None:
    """Read-only adequacy check; missing B3 level is never write authority.

    The original bounded imperative supplies an exact requested level. B3
    must independently agree on action, path and duration; an omitted level
    is accepted only for this facts-only/no-op proposal, not for a write.
    A conflicting level, missing target/time, or different actor stays in
    the normal guarded transaction path.
    """
    slots = state.get("slots") or {}
    original = state.get("redacted_request")
    if (
        slots.get("action") != "grant_permission"
        or not isinstance(original, str)
        or guidance_request(state)
        or negated_selected_action(original, "access", "grant_permission")
    ):
        return None
    proof = parse_direct_action(original)
    if proof is None or proof.intent != "access" or proof.action != "grant_permission":
        return None
    fields = dict(proof.fields)
    level, days = fields.get("permission_level"), fields.get("duration")
    if (
        set(fields) != {"permission_level", "resource_path", "duration"}
        or fields.get("resource_path") != path
        or slots.get("resource_path") != path
        or level not in _RANK
        or days is None
        or not days.isdigit()
        or slots.get("duration") != days
        or slots.get("permission_level") not in (None, level)
    ):
        return None
    return level, int(days)


@dataclass(frozen=True)
class FactReadQuery:
    kind: Literal["account", "acl", "grant", "software"]
    subject: str
    level: str | None = None
    days: int | None = None
    device_id: str | None = None
    read_only: bool = True


def classify_fact_read(
    state: Mapping[str, Any], *, text: str | None = None
) -> FactReadQuery | FactRead | None:
    """Recognize bounded reads without contacting any service.

    B10 may only classify; B11 re-runs the same recognition before reading.
    """
    contextual = text is not None
    if not _self_scope(state, contextual=contextual):
        return None
    original = state.get("redacted_request")
    if not isinstance(original, str):
        return None
    normalized = _normalized(text if text is not None else original)
    if normalized is None:
        return None
    folded = _fold(normalized)
    slots = state.get("slots") or {}
    if contextual:
        path = _grounded_path(slots.get("resource_path"), original)
        if (
            state.get("intent") == "access"
            and slots.get("action") in {"grant_permission", "extend_permission"}
            and path is not None
            and _CONTEXT_ACL_READ.fullmatch(folded)
        ):
            return FactReadQuery("acl", path)
        return None
    if account := _account_read(state, folded):
        return FactReadQuery("account", account)
    if state.get("intent") == "access":
        path = _grounded_path(slots.get("resource_path"), original)
        if path is not None:
            if slots.get("action") == "view_permissions" and _acl_question(
                folded, path
            ):
                return FactReadQuery("acl", path)
            if grant := _read_grant_scope(state, path):
                return FactReadQuery("grant", path, level=grant[0], days=grant[1])
    if route := _vpn_route(state, folded):
        return route
    if software := _software_request(state, folded):
        return FactReadQuery("software", software[0], device_id=software[1], read_only=software[2])
    return None


async def resolve_fact_read(
    state: Mapping[str, Any], deps: NodeDeps, *, text: str | None = None
) -> FactRead | None:
    """B11-only verified self read/no-op; no authority to write.

    A reply is only accepted after clarify_wait verifies its actor and receipt.
    """
    query = classify_fact_read(state, text=text)
    if query is None or isinstance(query, FactRead):
        return query
    if query.kind == "account":
        return await _read_account(state, deps, query.subject)
    if query.kind == "acl":
        return await _read_acl(state, deps, query.subject)
    if query.kind == "grant":
        if query.level is None or query.days is None:
            return None
        return await _already_sufficient(state, deps, query.subject, query.level, query.days)
    if query.kind == "software":
        return await _read_software(state, deps, query.subject, query.device_id, query.read_only)
    return None
