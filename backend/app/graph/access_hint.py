"""Read-only detour during a folder renewal. Never identifies a folder on the requester's behalf."""
import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.textnorm import fold_diacritics
from app.domain.action import build_action
from app.domain.context import RequesterContext, role_from_groups
from app.domain.exit_codes import ExitCode
from app.domain.messages import (
    FOLDER_PICK_QUESTION,
    MAX_PERMISSION_ROWS,
    permission_rows,
    permissions_text,
    question_msg,
    user_msg,
)
from app.domain.slot_evidence import (
    durations_in_text,
    has_ambiguous_duration_evidence,
    permission_levels_in_text,
    whole_relative_integer,
)
from app.domain.slots import sanitize_slots
from app.domain.states import S_CLARIFYING, S_ESCALATED
from app.domain.target import requester_id_of, sole_employee_code
from app.graph import effects
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.graph.goto import goto
from app.rag.models import RetrievalSystemError
from app.risk.context import build_ctx
from app.risk.policy_engine import evaluate
from app.tools.models import AdUser, PermissionList

_UNICODE_PUNCT = str.maketrans({"…": ".", "。": ".", "！": "!", "？": "?", "，": ",", "；": ";", "：": ":"})
_POLITE_SUFFIX = re.compile(
    r"(?:,?\s+)(?:nhé|nhe|nha|ạ|a|thôi|thoi|vậy|vay|đi|di|giúp mình với|giup minh voi)$", re.IGNORECASE
)


def _normalize_utterance(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).translate(_UNICODE_PUNCT).split()).rstrip(" .?!")


def _utterance_forms(text: str) -> tuple[str, ...]:
    """Try the entire normalized text, then remove at most two explicit polite suffixes."""
    forms = [_normalize_utterance(text)]
    for _ in range(2):
        stripped = _POLITE_SUFFIX.sub("", forms[-1]).rstrip(" ,")
        if stripped == forms[-1]:
            break
        forms.append(stripped)
    return tuple(forms)


# Whole utterances only. A request naming another employee, a folder, or a second operation cannot match.
_SELF_LIST = re.compile(
    r"(?:(?:toi|minh|em) (?:hien |hien tai )?(?:dang )?co (?:nhung )?quyen(?: truy cap| doc)? (?:o |vao )?(?:nhung )?thu muc nao"
    r"|(?:toi|minh|em) (?:hien |hien tai )?(?:dang )?co (?:nhung )?quyen(?: truy cap)? nao"
    r"|cho (?:toi|minh|em) (?:xem|biet) (?:nhung )?quyen(?: truy cap)? (?:dang|hien) co"
    r"|(?:cho (?:toi|minh|em) (?:xem|biet) )?(?:danh sach )?(?:nhung |cac )?(?:quyen|thu muc)"
    r"(?: truy cap)? (?:hien co cua|cua) (?:toi|minh|em)"
    r"|(?:toi|minh|em) (?:dang )?(?:duoc|co the) truy cap (?:nhung )?thu muc nao"
    r"|(?:toi|minh|em) khong nho,? ban cho (?:toi|minh|em) biet (?:di|voi|nhe)"
    r"|(?:toi|minh|em) khong nho (?:toi|minh|em) co quyen(?: truy cap)? (?:nhung )?thu muc nao,?"
    r" ban cho (?:toi|minh|em) biet (?:di|voi|nhe)"
    r"|liet ke(?: giup)? (?:toi|minh|em) (?:cac |nhung )?thu muc (?:toi|minh|em) duoc quyen truy cap"
    r"|(?:toi|minh|em) quen ten thu muc,? cho (?:toi|minh|em) xem danh sach quyen"
    r"|(?:toi|minh|em) khong nho thu muc (?:toi|minh|em) co quyen doc,? ban xem giup (?:toi|minh|em)"
    r"|nhung thu muc nao (?:toi|minh|em) dang duoc phep mo"
    r"|ban xem giup (?:toi|minh|em) (?:cac |nhung )?quyen thu muc hien tai cua (?:toi|minh|em)"
    r"|cho (?:toi|minh|em) biet hien tai (?:toi|minh|em) co the vao thu muc nao)"
)
_UNAVAILABLE = "Mình chưa xác minh được danh sách quyền hiện tại của bạn."


def _waiting_folder(state: Mapping[str, Any]) -> bool:
    slots = state.get("slots") or {}
    return (
        state.get("intent") == "access" and slots.get("action") == "extend_permission"
        and set(state.get("missing_slots") or ()) == {"resource_path"} and not slots.get("resource_path")
    )


def _self_scope(state: Mapping[str, Any]) -> bool:
    slots = state.get("slots") or {}
    return (
        slots.get("target_user") in (None, requester_id_of(state))
        and (state.get("ctx_flags") or {}).get("target_is_other", False) is False
        and not state.get("parent_ticket_id")
    )


def wants_own_folders(state: Mapping[str, Any], text: str) -> bool:
    if not _waiting_folder(state) or not _self_scope(state):
        return False
    return any(_SELF_LIST.fullmatch(fold_diacritics(form.casefold())) is not None for form in _utterance_forms(text))


# A correction may change a duration and optionally name a single path, never grant a new level or change beneficiary.
_CORRECTION_VERB = r"(?:đổi|doi|sửa|sua|thay|chuyển|chuyen)"
_CHANGES_TO = r"(?:thành|thanh|sang|lại|lai)"
_PATH_LABEL = r"(?:thư mục|thu muc|đường dẫn|duong dan)"
_REVISION = re.compile(
    rf"{_CORRECTION_VERB}(?: (?:thời hạn|thoi han|số ngày|so ngay))? {_CHANGES_TO} "
    r"(?P<days>[1-9][0-9]{0,2}|[^\W\d_]+(?: [^\W\d_]+){0,5}) ?(?P<unit>ngày|ngay)"
    rf"(?:,? (?:{_PATH_LABEL} (?P<label_path>[A-Za-z0-9_./-]+)"
    r"|(?P<slash_path>[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+)+)))?"
    r"(?:,? (?:nhé|nhe|nha|ạ|a|thôi|thoi))?",
    re.IGNORECASE,
)
# Ignore directory path tokens when looking for intent/level words (e.g. finance/read-only).
_PATH_TOKEN = re.compile(r"(?<![\w./-])/?[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+)+/?(?![\w./-])")
_PATH_LABEL_BEFORE = re.compile(rf"(?<!\w){_PATH_LABEL}\s*$", re.IGNORECASE)
_DATE_LIKE = re.compile(r"[0-9]{1,4}(?:/[0-9]{1,4}){1,2}")
_INVALID_PATH_SCOPE = re.compile(r"(?:^|[\s/])\.{1,2}/|/\.{1,2}(?=[\s,;!?]|$)|//")


def _scope_evidence(text: str) -> tuple[str, set[str]]:
    """Separate syntactic paths from human scope words, preserving dates and ambiguous slash levels."""
    paths: set[str] = set()

    def replace_path(match: re.Match[str]) -> str:
        token = match.group().rstrip(".,;!?")
        if _DATE_LIKE.fullmatch(token):
            return match.group()
        segments = token.strip("/").split("/")
        all_level_words = all(permission_levels_in_text(part) for part in segments)
        if all_level_words and not _PATH_LABEL_BEFORE.search(text[:match.start()]):
            return match.group()  # doc/ghi or read/write is permission evidence unless explicitly labelled a folder
        paths.add(token.strip("/"))
        return " "

    return _PATH_TOKEN.sub(replace_path, text), paths
_AMBIGUOUS_BARE_PATH = re.compile(r"(?:nhe|nha|a|thoi|nv[0-9]{3,5})", re.IGNORECASE)
# Generic bounded correction grammar rather than a finite list of field labels.
_REVISION_CUE = re.compile(
    rf"(?<!\w){_CORRECTION_VERB}(?:\s+[^\W\d_]+){{0,6}}(?:\s+{_CHANGES_TO}(?=\s|[,.;!?]|$)|\s*[:=])",
    re.IGNORECASE,
)
_TIME_UNIT = r"(?:ngay|tuan|thang|nam|days?|weeks?|months?|years?)"
_DURATION_CUE = re.compile(rf"(?<!\w)(?:{_TIME_UNIT}|thoi gian|thoi han|until)(?!\w)")
_INVALID_DURATION = re.compile(rf"(?<!\w)(?:[-+]\s*[0-9]+|[0-9]+[.,][0-9]+|[0-9]{{4,}}|0)\s*{_TIME_UNIT}(?!\w)")
_NON_RELATIVE_EXPIRY = re.compile(
    r"(?:^|\s)(?:vinh vien|vo han|khong (?:co )?thoi han|khong gioi han|khong het han"
    r"|(?:den|toi) (?:het|cuoi) (?:ngay|thang|nam)|(?:den|toi) (?:ngay )?[0-9]{1,2}[/.-][0-9]{1,2}"
    r"|permanently|indefinitely|no expiry|until(?=\s))(?=\s|[,.;!?/.-]|$)"
)
_REVERSE_ACCESS_CUE = re.compile(
    r"(?:^|\s)(?:(?:revoke|remove) (?:the )?(?:access|permissions?|rights?)"
    r"|thoi bo|bo yeu cau|thoi khoi|huy yeu cau)(?=\s|[,.;!?]|$)"
)
_PURPOSE_SPLIT = re.compile(r"\s+(?:để|de|nhằm|nham)\s+", re.IGNORECASE)
_EXPLICIT_SCOPE = re.compile(
    r"(?:^|\s|[,;])(?:quyen|chi|muc quyen|xin|gia han|doi|sua thanh)(?=\s|[,.;!?]|$)"
)


def _level_evidence(text: str) -> frozenset[str]:
    # Purpose ('để chỉnh sửa tài liệu') doesn't automatically change a requested ACL.
    pieces = _PURPOSE_SPLIT.split(text, maxsplit=1)
    if len(pieces) == 2 and not _EXPLICIT_SCOPE.search(fold_diacritics(pieces[1].casefold())):
        return permission_levels_in_text(pieces[0])
    return permission_levels_in_text(text)
_ACCESS_CUE = {
    "grant_permission": re.compile(r"(?:^|\s)(?:xin|cap(?: lai)?|xin cap)(?: cho (?:toi|minh|em|ban))? quyen(?=\s|[,.;!?]|$)"),
    "extend_permission": re.compile(r"(?:^|\s)(?:gia han|keo dai)(?=\s|[,.;!?]|$)"),
    "view_permissions": re.compile(r"(?:^|\s)(?:xem|liet ke|tra cuu)(?: danh sach)? (?:cac |nhung )?quyen(?=\s|[,.;!?]|$)"),
}


def access_revision(state: Mapping[str, Any], text: str) -> dict[str, str] | None:
    """None: ordinary reply. Empty: ambiguous correction, stop. Nonempty: explicit and bounded slot revision."""
    slots = state.get("slots") or {}
    action = slots.get("action")
    if state.get("intent") != "access" or action not in {"extend_permission", "grant_permission", "view_permissions"}:
        return None
    old = slots.get("duration")
    has_old_duration = isinstance(old, str) and old.isdigit()
    utterance = _normalize_utterance(text)
    without_paths, paths = _scope_evidence(utterance)
    days = durations_in_text(without_paths)
    if len(paths) > 1 or len(days) > 1 or _INVALID_PATH_SCOPE.search(utterance):
        return {}  # Multiple resources/time alternatives or traversal cannot be silently resolved to one target.
    if (has_old_duration or days) and has_ambiguous_duration_evidence(without_paths):
        return {}  # Never retain an old duration when the reply contains rejected period evidence.
    # Entire utterance matches a correction with at most one path; 'sửa thành' here is not write-level evidence.
    match = next((m for form in _utterance_forms(utterance) if (m := _REVISION.fullmatch(form)) is not None), None)
    corrected_days = whole_relative_integer(match["days"], match["unit"]) if match is not None else None
    if (match is not None and corrected_days is not None and _waiting_folder(state) and _self_scope(state)
            and has_old_duration and days == {corrected_days}):
        clean = {"duration": str(corrected_days)}
        path = match["label_path"] or match["slash_path"]
        if path:
            if _AMBIGUOUS_BARE_PATH.fullmatch(path) or _DATE_LIKE.fullmatch(path.strip("/")):
                return {}
            clean["resource_path"] = path
        return clean
    lowered = " ".join(fold_diacritics(without_paths.casefold()).split()).rstrip(" .?!")
    changed_days = days - {int(old)} if isinstance(old, str) and has_old_duration else set()
    action_conflict = any(cue.search(lowered) for kind, cue in _ACCESS_CUE.items() if kind != action)
    levels = _level_evidence(without_paths)
    old_level = slots.get("permission_level")
    level_conflict = bool(levels - {old_level}) if old_level else action == "extend_permission" and bool(levels)
    correction_cue = _REVISION_CUE.search(" ".join(unicodedata.normalize("NFC", without_paths).split()))
    old_path = slots.get("resource_path")
    path_conflict = isinstance(old_path, str) and bool(paths - {old_path.strip().strip("/")})
    old_target = slots.get("target_user")
    mentioned_target = sole_employee_code(without_paths, requester_id_of(state))
    target_conflict = bool(old_target and mentioned_target and old_target != mentioned_target)
    if old_target and old_target != requester_id_of(state):
        target_conflict |= re.search(r"(?:^|\s)(?:cua|cho) (?:toi|minh|em)(?=\s|[,.;!?]|$)", lowered) is not None
    if (not changed_days and not correction_cue and not action_conflict and not level_conflict
            and not path_conflict and not target_conflict
            and not _NON_RELATIVE_EXPIRY.search(lowered) and not _REVERSE_ACCESS_CUE.search(lowered)
            and not _INVALID_DURATION.search(lowered)
            and not (has_old_duration and _DURATION_CUE.search(lowered) and not days)):
        return None
    return {}  # Never retain stale duration, level or action, or guess the revised scope.


def grounded_existing_scope_change(state: Mapping[str, Any], extracted: Mapping[str, str], text: str,
                                   deps: NodeDeps) -> bool:
    """Backstop: an extractor can report an existing different path/beneficiary. Stop only if grounded in this reply."""
    old = state.get("slots") or {}
    if state.get("intent") != "access" or old.get("action") not in {"grant_permission", "extend_permission"}:
        return False
    spec = deps.slots.intents["access"]
    path_free, _ = _scope_evidence(_normalize_utterance(text))
    for key, source in (("resource_path", text), ("target_user", path_free)):
        previous, proposed = old.get(key), extracted.get(key)
        if previous is None or proposed is None or previous == proposed:
            continue
        clean, _ = sanitize_slots(spec, {key: proposed}, text=source, allowed=frozenset({key}),
                                  device_prefixes=deps.slots.device_prefixes)
        if key in clean:
            old_value, new_value = str(previous), clean[key]
            if key == "resource_path" and old_value.strip().strip("/") == new_value.strip().strip("/"):
                continue
            return True
    return False


async def stop_access_revision(state: Any, text: str) -> dict[str, Any]:
    return await goto(state, S_ESCALATED, next_node="b20_audit", step="B11", event="access_revision_ambiguous",
                      exit_code=ExitCode.E4.value, escalation_reason_detail="access_revision_ambiguous",
                      conversation=[user_msg(text)], audit_detail={"mode": "access_revision", "outcome": "ambiguous"})


async def verified_own_permissions(state: Mapping[str, Any], deps: NodeDeps) -> tuple[RequesterContext | None, PermissionList | None, str]:
    """Only call self listing after fresh AD validity and real R06 policy approval. Never read ticket diagnostics."""
    if not _self_scope(state) or not requester_id_of(state):
        return None, None, "identity_unavailable"
    uid = requester_id_of(state)
    now = current_run().clock.now()
    locked = await deps.identity.locked_until(uid)
    if locked is not None and locked > now:
        return None, None, "identity_unavailable"
    ad, err, _ = await deps.directory.call("ad_get_user", {"user_id": uid}, caller_step="B11")
    if (err or not isinstance(ad, AdUser) or ad.user_id != uid or not ad.account.enabled
            or ad.employment_status not in {"active", "probation"} or role_from_groups(ad.groups) is None):
        return None, None, "identity_unavailable"
    requester = RequesterContext.from_ad(ad, now)
    meta = deps.action_metadata["access"]
    # The standalone R06 path also requires an enabled procedure visible to the requester (B11).
    try:
        check = await deps.rag.procedure_available(meta["view_permissions"].procedure_doc, requester)
    except RetrievalSystemError:
        return None, None, "procedure_unavailable"
    if not check.available:
        return None, None, "procedure_unavailable"
    action = build_action("access", {"action": "view_permissions"}, {}, requester, meta)
    ctx = build_ctx({"requester_context": requester, "intended_action": action, "ctx_flags": state.get("ctx_flags")},
                    now, deps.business_hours)
    verdict = evaluate(action, ctx)
    if (verdict.decision, verdict.rule_id) != ("allow", "R06"):
        return None, None, "not_allowed"
    data, err, _ = await deps.directory.call("check_current_permissions", {"user_id": uid}, caller_step="B11")
    if err or not isinstance(data, PermissionList):
        return None, None, "directory_unavailable"
    return requester, data, "ok"


async def _read_own(state: Mapping[str, Any], deps: NodeDeps) -> tuple[str, str]:
    requester, data, outcome = await verified_own_permissions(state, deps)
    if requester is None or data is None:
        return _UNAVAILABLE, outcome
    now = current_run().clock.now()
    # The server verdict includes exact-time expiry; do not count an already expired grant as active today.
    active = [p.model_dump(mode="json") for p in data.root if p.status == "active"]
    rows = permission_rows(active, deps.business_hours.tz)
    if rows is None or len(rows) != len(active):
        return _UNAVAILABLE, "directory_unavailable"
    rendered = permissions_text("bạn", rows, now.astimezone(ZoneInfo(deps.business_hours.tz)).date())
    if len(rows) > MAX_PERMISSION_ROWS:
        rendered += f" Đang hiển thị {MAX_PERMISSION_ROWS}/{len(rows)} quyền."
    return rendered, "ok"


async def answer_own_folders(state: Any, text: str, deps: NodeDeps) -> dict[str, Any]:
    """Leave intent, slots, current question count and pending action untouched, including over-limit durations."""
    run = current_run()
    last_q: Mapping[str, Any] = next((m for m in reversed(state.get("conversation") or ()) if m.get("kind") == "question"), {})
    deadline = await deps.approvals.open_deadline(state["ticket_id"], "clarify")
    # A worker may have already marked an expired generation fired while a crashed turn was recovering.
    # The saved question deadline is only used as proof of expiry; it never authorizes another read.
    prior = last_q.get("clarify_until")
    old_deadline = datetime.fromisoformat(prior) if isinstance(prior, str) else None
    expiry = deadline or old_deadline
    if expiry is not None and run.clock.now() >= expiry:
        return await goto(state, S_ESCALATED, next_node="b20_audit", step="B11", event="clarify_timeout",
                          exit_code=ExitCode.E4.value, escalation_reason_detail="clarify_timeout",
                          audit_detail={"mode": "read_own_folders", "outcome": "deadline_expired"},
                          conversation=[user_msg(text)])
    if deadline is None:
        return await goto(state, S_ESCALATED, next_node="b20_audit", step="B11", event="clarify_deadline_unavailable",
                          exit_code=ExitCode.E2.value, escalation_reason_detail="clarify_deadline_unavailable",
                          audit_detail={"mode": "read_own_folders", "outcome": "deadline_unavailable"},
                          conversation=[user_msg(text)])
    # Refresh on every explicit lookup: an old result may have been revoked or evicted from the 20-message cap.
    answer, outcome = await _read_own(state, deps)
    question = f"{answer} {FOLDER_PICK_QUESTION}"
    if deps.output_guard.violation(question):
        outcome, question = "withheld", f"{_UNAVAILABLE} {FOLDER_PICK_QUESTION}"
        if deps.output_guard.violation(question):
            return await goto(state, S_ESCALATED, next_node="b20_audit", step="B11", event="output_guard_block",
                              exit_code=ExitCode.E3.value, escalation_reason_detail="output_guard_block",
                              audit_detail={"mode": "read_own_folders", "outcome": "output_guard_block"},
                              conversation=[user_msg(text)])
    # The original clarify notification is already outstanding. ACL details belong only in the committed ticket
    # conversation: no email/notice, no stale ref, and SSE can only render after the checkpoint has been saved.
    await effects.once(state, "deadline_set", deps.deadlines.set, state["ticket_id"], "clarify", deadline, run.turn_id,
                       step="B11", sub="own_folder_hint")
    msg = {**question_msg(question, None), "origin": "own_folder_hint",
           "clarify_until": deadline.isoformat()}
    return await goto(state, S_CLARIFYING, next_node="clarify_wait", step="B11", event="asked",
                      audit_detail={"mode": "read_own_folders", "outcome": outcome},
                      conversation=[user_msg(text), msg], **({"smart_scope_options": None} if state.get("smart_scope_options") else {}))
