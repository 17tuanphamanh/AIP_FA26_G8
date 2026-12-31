"""Strict B11's verified own candidates are suggestions, not an intent or consent.

The user still picks one explicit value and the normal action/policy/receipt
pipeline rechecks it. No directory data is put in notifications or sent to an LLM.
"""
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any
from zoneinfo import ZoneInfo

from app.domain.action import Action, build_action
from app.domain.context import role_from_groups
from app.domain.policy import Condition
from app.domain.slots import canonical_device_id, is_device_code
from app.domain.target import requester_id_of
from app.graph.access_hint import verified_own_permissions
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.risk.context import build_ctx
from app.risk.policy_engine import evaluate
from app.settings import get_policy
from app.tools.diagnosis import access
from app.tools.models import (
    AccountStatus,
    AdUser,
    DeviceList,
    PermissionEntry,
    ResourceInfo,
)

MAX_OPTIONS = 5
_PATH = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+){1,4}")

@dataclass(frozen=True)
class ScopeHint:
    text: str
    field: str
    values: tuple[str, ...] = ()
    outcome: str = "ok"
    limit_stop: bool = False
    propose_unique: bool = False
    acl_snapshots: tuple[tuple[str, str, str], ...] = ()


def self_scope(state: Mapping[str, Any]) -> bool:
    uid = requester_id_of(state)
    return bool(uid and (state.get("slots") or {}).get("target_user") in (None, uid)
                and (state.get("ctx_flags") or {}).get("target_is_other", False) is False
                and not state.get("parent_ticket_id"))


def _binding(state: Mapping[str, Any], field: str) -> str:
    data = [state.get("ticket_id"), requester_id_of(state), state.get("intent"), state.get("redacted_request"),
            state.get("strict_mode_receipt"), dict(state.get("slots") or {}), field]
    return sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def scope_option_state(state: Mapping[str, Any], hint: ScopeHint, deadline: datetime) -> dict[str, Any] | None:
    if not hint.values:
        return None
    return {"field": hint.field, "values": list(hint.values), "binding": _binding(state, hint.field),
            "deadline": deadline.isoformat(), "acl_snapshots": [list(x) for x in hint.acl_snapshots]}


def selected_scope(state: Mapping[str, Any], text: str, now: datetime) -> dict[str, str] | None:
    """Exact digit selects an offered candidate; not a confirmation of a write."""
    options = state.get("smart_scope_options")
    if not isinstance(options, dict) or not self_scope(state):
        return None
    field, values = options.get("field"), options.get("values")
    missing = set(state.get("missing_slots") or ())
    if field not in {"resource_path", "device_id"} or not (missing == {field} or
            (field == "device_id" and state.get("intent") == "software" and missing == {"device_id", "software_name"})):
        return None
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_OPTIONS or not all(isinstance(v, str) for v in values):
        return None
    try:
        expiry = datetime.fromisoformat(options["deadline"])
        if now >= expiry or options.get("binding") != _binding(state, field):
            return None
    except (KeyError, ValueError, TypeError):
        return None
    match = re.fullmatch(r"(?:chọn )?([1-5])", text.strip(), re.IGNORECASE)
    if match and int(match[1]) <= len(values):
        return {field: values[int(match[1]) - 1]}
    # Accept one exact offered device and optionally reject one *different*
    # offered device. The entire utterance must be a selection, not a request
    # to operate on another target. The same immutable offer binding applies.
    if field == "device_id":
        candidate = re.fullmatch(
            r"(?:(?:máy(?: mượn)?|thiết bị|chọn) )?(?P<yes>[A-Z]{2,4}-[0-9]{3,5})"
            r"(?:,? (?:không|ko) phải (?:máy )?(?P<no>[A-Z]{2,4}-[0-9]{3,5}))?(?: nhé| nha| ạ)?[.]?",
            " ".join(text.strip().split()), re.IGNORECASE,
        )
        if candidate:
            chosen = canonical_device_id(candidate["yes"])
            rejected = canonical_device_id(candidate["no"]) if candidate["no"] else None
            if chosen in values and (rejected is None or (rejected in values and rejected != chosen)):
                return {field: chosen}
    return None


def proposal_metadata(field: str, value: str, snapshots: Sequence[Sequence[str]], *, provenance: str) -> dict[str, str]:
    result = {field: value, "provenance": provenance}
    if field == "resource_path":
        matches = [row for row in snapshots if len(row) == 3 and row[0] == value]
        if len(matches) == 1:
            result.update(acl_level=matches[0][1], acl_expires_at=matches[0][2])
    return result


def selection_metadata(state: Mapping[str, Any], clean: Mapping[str, str], *, picked: bool) -> dict[str, str] | None:
    options = state.get("smart_scope_options")
    if not isinstance(options, dict):
        return state.get("smart_scope_selected")
    field = options.get("field")
    if field not in clean or field not in {"resource_path", "device_id"}:
        return state.get("smart_scope_selected")
    return proposal_metadata(field, clean[field], options.get("acl_snapshots") or (),
                             provenance="explicit_option" if picked else "typed_scope")


_SIDE_SELECTED_FOLDER = re.compile(
    r"(?:tôi|mình|em) chọn (?:thư mục |đường dẫn )?(?P<path>[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+?){1,4})"
    r"[.!;,]? (?:quyền hiện tại của (?:tôi|mình|em) ở đó là quyền gì|tôi đang có quyền gì ở đó)\?", re.IGNORECASE,
)


@dataclass(frozen=True)
class SelectedFolderQuestion:
    path: str
    answer: str
    snapshot: dict[str, str] | None


async def selected_folder_question(state: Mapping[str, Any], text: str, deps: NodeDeps) -> SelectedFolderQuestion | None:
    """Bounded explicit single selected own path + same-path read-only question.

    The answer is from data, not a model, and selection is never consent. A changed
    offered ACL invalidates the draft; no alternate path or permission is guessed.
    """
    if (state.get("intent") != "access" or (state.get("slots") or {}).get("action") != "extend_permission"
            or list(state.get("missing_slots") or ()) != ["resource_path"] or not self_scope(state)):
        return None
    m = _SIDE_SELECTED_FOLDER.fullmatch(" ".join(text.strip().split()))
    if m is None or not _valid_path(m["path"]):
        return None
    path = m["path"]
    requester, data, _ = await verified_own_permissions(state, deps)
    if requester is None or data is None:
        return SelectedFolderQuestion(path, "Mình chưa xác minh được quyền hiện tại của bạn; chưa chọn thư mục hay thực hiện thao tác nào.", None)
    rows = [p for p in data.root if p.path == path]
    if len(rows) != 1:
        return SelectedFolderQuestion(path, "Không xác minh được đúng một quyền hiện có của bạn tại thư mục đã nêu; chưa thực hiện thao tác nào.", None)
    row = rows[0]
    now = current_run().clock.now()
    level = {"read": "chỉ đọc (read)", "write": "chỉnh sửa (write)", "full": "toàn quyền (full)"}[row.level]
    if row.expires_at is None or not active_finite_record(row, now, (state.get("slots") or {}).get("permission_level")):
        return SelectedFolderQuestion(path, f"Quyền đã ghi nhận của bạn là {level}, nhưng không xác minh được quyền có thời hạn đang hiệu lực và đúng mức yêu cầu; chưa gia hạn.", None)
    metadata = proposal_metadata("resource_path", path, ((path, row.level, row.expires_at.isoformat()),), provenance="explicit_side_scope")
    old = state.get("smart_scope_options") or {}
    if path in old.get("values", []) and old.get("acl_snapshots"):
        prior = proposal_metadata("resource_path", path, old["acl_snapshots"], provenance="explicit_side_scope")
        if prior != metadata:
            return SelectedFolderQuestion(path, f"Mình kiểm tra lại thấy quyền hiện tại là {level}, nhưng thông tin đã thay đổi từ lúc gợi ý. Chưa thực hiện thao tác nào; hãy tạo yêu cầu mới.", None)
    return SelectedFolderQuestion(path, f"Mình đã kiểm tra: quyền hiện tại của bạn tại {path} là {level}. Mình giữ nguyên thời hạn bạn yêu cầu; bạn vẫn cần xác nhận phạm vi trước khi gia hạn.", metadata)


_SPECIFIC_FOLDER_READ = re.compile(
    r"thư mục (?P<path>[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+?){1,4}) của (?:tôi|mình|em) "
    r"(?:có quyền (?:đọc|ghi|truy cập) đến ngày nào|có quyền gì|còn quyền đến khi nào)\?", re.IGNORECASE,
)


async def specific_folder_read(state: Mapping[str, Any], text: str, deps: NodeDeps) -> tuple[str, bool] | None:
    """Side question only: no path selection; retain old option numbers only when unchanged."""
    if (state.get("intent") != "access" or (state.get("slots") or {}).get("action") != "extend_permission"
            or list(state.get("missing_slots") or ()) != ["resource_path"] or not self_scope(state)):
        return None
    m = _SPECIFIC_FOLDER_READ.fullmatch(" ".join(text.strip().split()))
    if m is None or not _valid_path(m["path"]):
        return None
    requester, data, _ = await verified_own_permissions(state, deps)
    if requester is None or data is None:
        return "Mình chưa xác minh được quyền hiện tại của bạn. Không thực hiện thao tác nào.", False
    rows = [p for p in data.root if p.path == m["path"]]
    if len(rows) != 1:
        answer = "Mình không thấy đúng một hồ sơ quyền của chính bạn tại thư mục đã hỏi. Không tự suy ra quyền hay thời hạn."
    else:
        row = rows[0]
        label = {"read": "chỉ đọc (read)", "write": "chỉnh sửa (write)", "full": "toàn quyền (full)"}[row.level]
        now = current_run().clock.now()
        if row.status != "active" or (row.expires_at is not None and (row.expires_at.tzinfo is None or row.expires_at <= now)):
            answer = f"Hồ sơ quyền {label} của bạn tại {m['path']} không còn được xác minh đang hiệu lực. Chưa gia hạn."
        elif row.expires_at is None:
            answer = f"Quyền {label} của bạn tại {m['path']} là vô thời hạn (không thời hạn), không cần gia hạn. Mình chưa thay đổi quyền."
        else:
            date = row.expires_at.astimezone(ZoneInfo(deps.business_hours.tz)).strftime('%d/%m/%Y')
            answer = f"Quyền {label} của bạn tại {m['path']} còn hiệu lực đến {date}. Mình chưa thay đổi quyền."
    options = state.get("smart_scope_options") or {}
    prior = options.get("acl_snapshots") or []
    if not prior or options.get("field") != "resource_path":
        return answer, False
    # Never renumber. Unchanged exact snapshot is safe to keep; a missing/changed record clears all options.
    current = {p.path: (p.level, p.expires_at.isoformat()) for p in data.root
               if p.expires_at is not None and active_finite_record(p, current_run().clock.now(), None) and sum(r.path == p.path for r in data.root) == 1}
    unchanged = all(len(r) == 3 and current.get(r[0]) == (r[1], r[2]) for r in prior)
    return answer, unchanged


def _valid_path(path: str) -> bool:
    return len(path) <= 90 and _PATH.fullmatch(path) is not None and not any(x in {".", ".."} for x in path.split("/"))


def active_finite_record(row: PermissionEntry, now: datetime, level: str | None) -> bool:
    return (row.status == "active" and row.expires_at is not None and row.expires_at.tzinfo is not None and row.expires_at > now
            and row.level in {"read", "write", "full"} and (level is None or row.level == level))


def _r10_limit() -> int | None:
    rule = next((r for r in get_policy().rules if r.id == "R10" and r.type == "allow"
                 and r.intent == "access" and "extend_permission" in r.actions), None)
    if rule is None:
        return None
    limits = [c.value for c in rule.conditions.all_ or () if isinstance(c, Condition)
              and c.fact == "action.params.duration_days" and c.op == "lte" and type(c.value) is int]
    return limits[0] if len(limits) == 1 else None


def named_renewal_limit_text(state: Mapping[str, Any], action: Action, deps: NodeDeps) -> str | None:
    limit = _r10_limit()
    days = action.params.get("duration_days")
    if (action.type != "extend_permission" or limit is None or type(days) is not int or days <= limit
            or action.facts.get("same_department") is not True or not self_scope(state)):
        return None
    now = current_run().clock.now()
    ctx = build_ctx({"requester_context": state["requester_context"], "intended_action": action,
                     "ctx_flags": state.get("ctx_flags")}, now, deps.business_hours)
    if evaluate(action, ctx).matched:
        return None
    return (f"Bạn yêu cầu {days} ngày; quy tắc gia hạn tự động thư mục phòng mình tối đa {limit} ngày. "
            "Mình đã kiểm tra thư mục và quyền bạn nêu, không có quy tắc cho phép gia hạn với thời hạn này. "
            "Chưa thay đổi quyền; IT chỉ xem xét và tư vấn, không thể gia hạn trái quy định hiện tại.")


async def _folder_hint(state: Mapping[str, Any], deps: NodeDeps) -> ScopeHint:
    field = "resource_path"
    requester, data, outcome = await verified_own_permissions(state, deps)
    if requester is None or data is None:
        return ScopeHint("Mình chưa xác minh được quyền thư mục của bạn; không thể đề xuất đường dẫn từ dữ liệu hiện tại.", field, outcome=outcome)
    now = current_run().clock.now()
    slots = dict(state.get("slots") or {})
    level = slots.get("permission_level")
    counts = Counter(p.path for p in data.root)
    candidates = [p for p in data.root if active_finite_record(p, now, level) and _valid_path(p.path) and counts[p.path] == 1]
    paths = sorted(p.path for p in candidates)
    indefinite = any(p.status == "active" and p.expires_at is None and (level is None or p.level == level) for p in data.root)
    indefinite_note = "Quyền không thời hạn hiện có không cần gia hạn; mình không tự đổi thành quyền có hạn. " if indefinite else ""
    if not paths:
        return ScopeHint(indefinite_note + "Mình đã tra quyền của bạn nhưng chưa thấy quyền có thời hạn đang hiệu lực, phù hợp để gia hạn. Không tự đoán thư mục.", field, outcome="no_current_grants")
    limit = _r10_limit()
    duration = int(slots["duration"]) if str(slots.get("duration", "")).isdigit() else None
    note = indefinite_note
    over = limit is not None and duration is not None and duration > limit
    if over:
        note += f"Bạn yêu cầu {duration} ngày; quy tắc gia hạn tự động thư mục phòng mình tối đa {limit} ngày. "
    # Use the real rule engine for every bounded candidate, not a guessed global rule.
    # For incomplete/too-large lists, leave unknown candidates for fresh B11 validation.
    eligible = [p for p in data.root if active_finite_record(p, now, level)]
    policy_by_path: dict[str, str] = {}
    complete = len(candidates) == len(eligible) <= MAX_OPTIONS
    if complete:
        status, err, _ = await deps.directory.call("check_account_status", {"user_id": requester.user_id}, caller_step="B11")
        complete = not err and isinstance(status, AccountStatus) and status.user_id == requester.user_id
        if complete:
            for path in paths:
                res, err, _ = await deps.directory.call("check_resource_sensitivity", {"resource_path": path}, caller_step="B11")
                if err or not isinstance(res, ResourceInfo) or res.path != path:
                    complete = False
                    break
                proposed = {**slots, field: path}
                diag = {"check_account_status": status, "check_resource_sensitivity": res, "check_current_permissions": data}
                _, facts = access.infer_access(diag, requester_id=requester.user_id, slots=proposed)
                if facts.get("same_department") is None or facts.get("resource_sensitivity") is None:
                    complete = False
                    break
                action = build_action("access", proposed, facts, requester, deps.action_metadata["access"])
                ctx = build_ctx({"requester_context": requester, "intended_action": action, "ctx_flags": state.get("ctx_flags")}, now, deps.business_hours)
                verdict = evaluate(action, ctx)
                policy_by_path[path] = verdict.decision or "no_match"
    if complete and policy_by_path and all(v == "no_match" for v in policy_by_path.values()):
        return ScopeHint(f"{note}Mình đã kiểm tra các quyền hiện tại phù hợp; không có quy tắc cho phép gia hạn với thời hạn và phạm vi đã nêu. Không đổi số ngày hoặc thực hiện tự động. IT chỉ xem xét và tư vấn, không thể gia hạn trái quy định hiện tại. Nếu muốn đổi phạm vi hoặc thời hạn, hãy tạo yêu cầu mới.", field, outcome="over_limit_no_route" if over else "scope_no_route", limit_stop=True)
    if over:
        note += "Trường hợp khác có thể cần IT duyệt; mình không tự giảm thời hạn. "
    if complete:
        supported = [path for path in paths if policy_by_path.get(path) in {"allow", "approval_required"}]
        if supported:
            if len(supported) != len(paths):
                note += "Mình bỏ những quyền không khớp quy định gia hạn. "
            paths = supported
    elif policy_by_path:
        note += "Chưa xác minh được chính sách cho tất cả quyền; sẽ kiểm tra lại lựa chọn trước khi đề xuất thao tác. "
    show = paths[:MAX_OPTIONS]
    text = note + "Mình đã kiểm tra quyền hiện có phù hợp của bạn. " + ("Chọn số để xác định thư mục gia hạn:\n" if len(show) > 1 else "Có một thư mục phù hợp; chọn 1 để dùng thư mục này:\n")
    by_path = {p.path: p for p in candidates}
    expires_by_path = {p.path: p.expires_at for p in candidates if p.expires_at is not None}
    if any(v not in expires_by_path for v in show):
        return ScopeHint("Mình chưa xác minh được quyền thư mục của bạn; không thể đề xuất đường dẫn từ dữ liệu hiện tại.", field, outcome="no_current_grants")
    tz = ZoneInfo(deps.business_hours.tz)
    labels = {"read": "chỉ đọc", "write": "chỉnh sửa", "full": "toàn quyền"}
    text += "\n".join(f"{i}. {v} ({labels[by_path[v].level]}, hết hạn {expires_by_path[v].astimezone(tz):%d/%m/%Y}{', cần IT duyệt' if policy_by_path.get(v) == 'approval_required' else ''})"
                      for i, v in enumerate(show, 1))
    if len(paths) > len(show):
        text += f"\nHiển thị {len(show)}/{len(paths)}; nếu cần thư mục khác hãy nhập đúng đường dẫn."
    return ScopeHint(text, field, tuple(show), propose_unique=(complete and len(paths) == 1 and policy_by_path.get(paths[0]) in {"allow", "approval_required"}),
                     acl_snapshots=tuple((v, by_path[v].level, expires_by_path[v].isoformat()) for v in show))


async def _device_hint(state: Mapping[str, Any], deps: NodeDeps) -> ScopeHint:
    field = "device_id"
    uid = requester_id_of(state)
    now = current_run().clock.now()
    locked = await deps.identity.locked_until(uid)
    if locked is not None and locked > now:
        return ScopeHint("Mình chưa xác minh được thiết bị của bạn.", field, outcome="identity_unavailable")
    ad, error, _ = await deps.directory.call("ad_get_user", {"user_id": uid}, caller_step="B11")
    if (error or not isinstance(ad, AdUser) or ad.user_id != uid or not ad.account.enabled
            or ad.employment_status not in {"active", "probation"} or role_from_groups(ad.groups) is None):
        return ScopeHint("Mình chưa xác minh được thiết bị của bạn.", field, outcome="identity_unavailable")
    data, error, _ = await deps.directory.call("check_device_registered", {"user_id": uid}, caller_step="B11")
    if error or not isinstance(data, DeviceList):
        return ScopeHint("Mình chưa tra được danh sách máy của bạn; không tự chọn mã máy.", field, outcome="directory_unavailable")
    counts = Counter(d.device_id for d in data.root)
    own = [d for d in data.root if d.owner_id == uid and counts[d.device_id] == 1 and d.device_id.isascii()
           and canonical_device_id(d.device_id) == d.device_id and is_device_code(d.device_id)]
    own.sort(key=lambda d: d.device_id)
    if not own:
        return ScopeHint("Mình chưa tìm thấy máy đã xác minh thuộc bạn; không tự chọn mã máy.", field, outcome="no_own_devices")
    show = own[:MAX_OPTIONS]
    text = "Mình đã tra thiết bị thuộc tài khoản của bạn. " + ("Chọn số để xác định máy:\n" if len(show) > 1 else "Có một máy; chọn 1 để xác định máy này:\n")
    text += "\n".join(f"{i}. {d.device_id}{' (chưa đăng ký)' if not d.registered else ' (đã đăng ký)'}" for i, d in enumerate(show, 1))
    if len(own) > len(show):
        text += f"\nHiển thị {len(show)}/{len(own)}; nhập trực tiếp mã nếu cần máy khác."
    return ScopeHint(text, field, tuple(d.device_id for d in show), propose_unique=(len(own) == len(data.root) == 1))


async def smart_scope_hint(state: Mapping[str, Any], deps: NodeDeps, missing: Sequence[str]) -> ScopeHint | None:
    if not self_scope(state):
        return None
    slots = state.get("slots") or {}
    if state.get("intent") == "access" and slots.get("action") == "extend_permission" and list(missing) == ["resource_path"]:
        return await _folder_hint(state, deps)
    if (state.get("intent") in {"vpn", "software"} and slots.get("action") and
            (list(missing) == ["device_id"] or (state.get("intent") == "software" and slots.get("action") == "install_software"
              and set(missing) == {"device_id", "software_name"}))):
        return await _device_hint(state, deps)
    return None
