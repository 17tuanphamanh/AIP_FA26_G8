"""Deterministic intent boundaries for write requests; never authorize from free prose.

The initial check binds explicit negation to the selected action, not just the ticket's
topic. During non-Access slot clarification a consequential update must be fully grounded
in a bounded slot-only reply. A correction, cancellation or unconsumed mixed scope is
escalated rather than executing the old plan. Access has its own stricter grammar.
"""
import re
from collections.abc import Mapping
from typing import Any

from app.domain.reverse_action import normalize_for_detect
from app.domain.slots import device_ids_in_text
from app.domain.target import fold, requester_id_of, sole_employee_code

_ACTION_TEXT = {
    "reset_password": r"(?:dat lai|reset)(?: (?:mat khau|mk|password))?|doi mat khau|cap lai mat khau",
    "unlock_account": r"mo khoa(?: tai khoan)?|unlock(?: account)?",
    "renew_vpn_cert": r"gia han(?: chung chi)?(?: vpn)?|renew(?: vpn| certificate)?",
    "reissue_vpn_access": r"cap lai(?: quyen| chung chi)?(?: vpn)?|reissue(?: vpn| access)?",
    "check_vpn_status": r"kiem tra(?: tinh trang| trang thai)?(?: chung chi)?(?: vpn)?|xem(?: tinh trang| trang thai)?(?: chung chi)?(?: vpn)?|check(?: vpn| status)?",
    "install_software": r"cai(?: dat)?(?: lai)?|install(?: software)?",
    "grant_permission": r"(?:xin cap|cap|xin) quyen(?: moi)?",
    "extend_permission": r"gia han(?: quyen)?|keo dai(?: quyen)?",
}
_WRITES = {
    "account": frozenset({"reset_password", "unlock_account"}),
    "vpn": frozenset({"renew_vpn_cert", "reissue_vpn_access"}),
    "software": frozenset({"install_software"}),
    "access": frozenset({"grant_permission", "extend_permission"}),
}
_DOMAIN_ACTIONS = {
    **_WRITES,
    "vpn": _WRITES["vpn"] | {"check_vpn_status"},
}
_ACCOUNT_TEXT = {
    "ad": r"active directory|windows|win|ad|domain|pc|laptop|may tinh|dang nhap(?: vao)? may|tai khoan (?:may|cong ty|dich vu)|service account",
    "email": r"e-?mail|outlook|hop thu|thu dien tu|webmail",
    "erp": r"erp|sap|misa|bravo|phan mem ke toan|he thong ke toan",
}


def _word(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{pattern})(?!\w)")


_ACTION = {key: _word(pattern) for key, pattern in _ACTION_TEXT.items()}
_ACCOUNT = {key: _word(pattern) for key, pattern in _ACCOUNT_TEXT.items()}
_NEGATOR = r"(?:khong|ko|kh|k)(?: muon| can| nen)?|chua (?:muon|can)|khoan|dung|khoi(?: can)?|thoi khoi"
_NEGATED_ACTION = {
    key: re.compile(rf"(?<!\w)(?P<negative>{_NEGATOR})(?: voi| hay)?\s+(?:{pattern})(?!\w)")
    for key, pattern in _ACTION_TEXT.items() if key != "check_vpn_status"
}
# Bare negative 'không cài được' is a symptom, not refusal to install. Strong
# negative intent (đừng/chưa muốn/khoan/không cần) never gets this exception.
_SYMPTOM_TAIL = re.compile(
    r"^\s*(?:(?!(?:cung|van|thi|la|se|co|chi|cho|de|nen|nhung|ma|con)(?!\w))[\w.+#-]+\s+){0,4}"
    r"(?:duoc|thanh cong)(?!\w)"
)
_NEGATIVE_EXCEPTION = frozenset({"khong", "ko", "kh", "k"})
# Interpret the speech act at the front of the utterance rather than searching
# for a policy/guidance word anywhere. The bounded preamble contains only
# courtesy, address, desire and request verbs, never an explicit write.
_GREETING = re.compile(r"^(?:xin chao|chao|hello|hi)(?: (?:ban|it|anh|chi|em))?[,;:!?]?\s+")
_REQUEST_PREAMBLE = (
    r"(?:(?:ban|it)(?: oi)?(?: co the)? )?"
    r"(?:(?:cho|giup) (?:toi|minh|em|anh|chi) )?"
    r"(?:(?:toi|minh|em|anh|chi) )?(?:chi )?"
    r"(?:(?:muon|can|xin|nho|mong|vui long|lam on|de nghi)(?: duoc)? )?(?:chi )?"
)
_INFO_TOPIC = r"(?:huong dan|chi dan|chi cach|chi cho|cach|lam sao|quy dinh|chinh sach|quy trinh|thu tuc|how to)"
_INFO_OBJECT = r"(?:tai lieu|bai viet|video|cac buoc|thong tin)"
_GUIDANCE_PREFIX = re.compile(
    rf"^{_REQUEST_PREAMBLE}(?:"
    rf"{_INFO_TOPIC}|(?:xem|doc|biet|hieu|tim|lay|gui|cung cap) (?:{_INFO_OBJECT} )?{_INFO_TOPIC}"
    rf"|{_INFO_OBJECT} {_INFO_TOPIC}|khong biet cach)(?!\w)"
)
# 'Tôi muốn tự cài ...' is self-operation, not authorization for the assistant.
# An actual request followed by a purpose ('cài ... để hướng dẫn khách hàng')
# cannot start with this grammar.
_SELF_OPERATION = re.compile(
    r"^(?:toi|minh|em|anh|chi) (?:chi )?(?:muon|can|se) tu "
    r"(?:cai(?: dat)?|dat lai|reset|doi mat khau|mo khoa|gia han|cap lai|xin quyen|kiem tra)(?!\w)"
)
# An explicit terminal mode correction applies to the whole request, including
# all B5 children. Purpose clauses and 'tự mở Zoom sau đó' do not match.
_ONLY_GUIDANCE_CLAUSE = re.compile(
    rf"(?:^|[,;:.!?]\s*|(?<!\w)(?:nhung|ma)(?!\w)\s+)"
    rf"(?:(?:toi|minh|em|anh|chi) )?chi (?:can |muon |xin )?"
    rf"(?:(?:gui|cho|xem|doc) (?:{_INFO_OBJECT} )?)?{_INFO_TOPIC}"
    r"(?=[\s,;:.!?]|$)"
)
_SELF_SERVICE_CLAUSE = re.compile(
    r"(?:^|[,;:.!?]\s*|(?<!\w)(?:nhung|ma)(?!\w)\s+)"
    r"(?:toi|minh|em|anh|chi) (?:se )?tu (?:lam|thao tac|xu ly)(?: thoi)?(?=[,;:.!?]|$)"
)
_REVISION = _word(r"(?:doi|chuyen|thay|sua)(?:\s+\w+){0,5}\s+(?:sang|thanh)|khong phai|thay vi|chi can huong dan|chi muon huong dan|tu lam|tu thao tac|thoi bo|huy yeu cau|bo qua yeu cau")
# The original accented word 'nhầm' is a correction, not the purpose marker 'nhằm'.
_CORRECTION_HEAD = re.compile(r"^\s*(?:(?:tôi|mình|em) )?(?:nhầm(?: rồi)?|sai rồi)(?=[\s,.;!?]|$)")
_UNACCENTED_CORRECTION_HEAD = re.compile(r"^\s*(?:(?:toi|minh|em) )?nham(?: roi)?(?=[,.;!?]|$)")
_LEADING_CANCEL = re.compile(r"^(?:thoi|khoan|cancel|huy)(?:\s+(?:nhe|nha|a))?(?=[,.;!?]|$)")
_COURTESY = re.compile(r"(?<!\w)(?:nhe|nha|a|vay|di|voi|thoi|giup (?:toi|minh|em) voi)(?=[,.!?\s]*$)")
_NEUTRAL = _word(
    r"ma (?:may|thiet bi|nhan vien|tai khoan)|may tinh|thiet bi|laptop|may|"
    r"tai khoan|phan mem|ung dung|chuong trinh|mat khau|mk|password|vpn|chung chi|"
    r"cua (?:toi|minh|em|ban)|cho (?:toi|minh|em)|giup (?:toi|minh|em)|"
    r"(?:toi|minh|em) (?:dang su dung|can|muon)|toi|minh|em|la|o|tai|vao|tren|dang|giup|chon|voi|can|muon"
)
_SEPARATORS = re.compile(r"[\s,;:.!?()\[\]\"“”']+")
# Consume only an exact already-redacted credential annotation. A raw value
# or any extra request text must still fail the whole-utterance scope check.
_REDACTED_SECRET = re.compile(
    r"(?<!\w)(?:(?:mat khau|mk|password) (?:la )?|pass\s*:\s*)\[bi_mat_da_an\](?!\w)"
)
_FACT_ASSERTION = re.compile(r"(?<!\w)device_registered\s*=\s*(?:true|false)(?!\w)")
_EMPLOYEE_CODE = re.compile(r"(?<![a-z0-9_.@-])nv[0-9]{3,5}(?![a-z0-9_@-])")
# These replies communicate inability/uncertainty, not a different operation.
# Full-match only; no arbitrary prose or product/beneficiary may disappear.
_NO_PROGRESS = re.compile(
    r"(?:(?:toi|minh|em) )?(?:khong nho|khong biet|chua ro|chua biet|de (?:toi|minh|em) kiem tra)(?: nua)?"
)
_DEVICE_NO_PROGRESS = re.compile(
    r"(?:may(?: tinh)? (?:cua )?(?:toi|minh|em) dang (?:su )?dung do"
    r"|may(?: tinh)? (?:cua )?(?:toi|minh|em) bao loi [0-9]{1,5}"
    r"|(?:toi|minh|em) o phong [0-9]{1,5}"
    r"|may(?: tinh)? (?:cua )?(?:(?:anh|chi|ban) [a-z]{2,20}|dong nghiep(?: em| toi| minh)?))"
)
_INVALID_DEVICE_REPLY = re.compile(r"(?:(?:ma may|may tinh|may|laptop|pc|thiet bi) )?[a-z]{2,4}[-_ ]?[0-9]{1,5}")
_INVALID_TARGET_REPLY = re.compile(r"(?:nv[0-9]{1,5}|[a-z0-9]+(?:[-_][a-z0-9]+)+)")


def _normalized(text: str) -> str:
    return " ".join(fold(normalize_for_detect(text)).split()).strip()


def explicitly_guidance(text: str) -> bool:
    """Unambiguous request for self-service steps/policy; not a purpose clause."""
    value = _GREETING.sub("", _normalized(text), count=1)
    return (_GUIDANCE_PREFIX.match(value) is not None or _SELF_OPERATION.match(value) is not None
            or _ONLY_GUIDANCE_CLAUSE.search(value) is not None or _SELF_SERVICE_CLAUSE.search(value) is not None)


def guidance_request(state: Mapping[str, Any]) -> bool:
    """Do not lose the user's latest self-service mode when triage prepends the old utterance."""
    whole = str(state.get("redacted_request") or "")
    if explicitly_guidance(whole):
        return True
    size = state.get("triage_reply_chars")
    return (state.get("triage") == "done" and isinstance(size, int) and 0 < size <= len(whole)
            and explicitly_guidance(whole[-size:]))


def negated_selected_action(text: str, intent: str, action: str | None) -> bool:
    """A selected (or not yet specified) write cannot come from an explicitly negated verb."""
    # 'chớ' must not become affirmative 'cho' after folding.
    value = _normalized(re.sub(r"(?<!\w)chớ(?!\w)", "không muốn", normalize_for_detect(text)))
    actions = _WRITES.get(intent, frozenset())
    for candidate in actions if action is None else actions & {action}:
        for match in _NEGATED_ACTION[candidate].finditer(value):
            if match["negative"] in _NEGATIVE_EXCEPTION:
                clause_tail = re.split(r"[,.;!?]|(?<!\w)(?:nhung|ma|chi|con)(?!\w)", value[match.end():], maxsplit=1)[0]
                if _SYMPTOM_TAIL.match(clause_tail):
                    continue
            return True
    return False


def _consume_value(text: str, key: str, value: str) -> str:
    pattern: re.Pattern[str] | None
    if key == "device_id":
        if (match := re.fullmatch(r"([A-Za-z]{2,4})-([0-9]{3,5})", value)) is None:
            return text
        pattern = _word(rf"{match[1].lower()}[- ]?{match[2]}")
    elif key == "action":
        pattern = _ACTION.get(value)
    elif key == "account_type":
        pattern = _ACCOUNT.get(value)
    else:
        pattern = _word(re.escape(_normalized(value)))
    return pattern.sub(" ", text) if pattern is not None else text


def _remove_courtesy(text: str) -> str:
    for _ in range(2):
        match = _COURTESY.search(text)
        if match is None or not text[:match.start()].strip(" ,;.!?"):
            break
        text = text[:match.start()].rstrip(" ,;.!?")
    return text


def _known_conflict(state: Mapping[str, Any], proposed: Mapping[str, str], text: str,
                    prefixes: frozenset[str]) -> bool:
    old = state.get("slots") or {}
    missing = set(state.get("missing_slots") or ())
    intent = str(state.get("intent"))
    actions = _DOMAIN_ACTIONS.get(intent, frozenset())
    action = old.get("action")
    # Compare actual verb evidence, not a hallucinated LLM extra key.
    if (action is not None and "action" not in missing
            and any(_ACTION[candidate].search(text) for candidate in actions - {action})):
        return True
    for key in ("software_name", "target_user", "account_type", "device_id", "version"):
        previous = old.get(key)
        if previous is None or key in missing:
            continue
        new = proposed.get(key)
        if new is not None and _normalized(str(previous)) != _normalized(new):
            return True  # caller sanitized all proposed slots against the actual reply
        if key == "device_id" and device_ids_in_text(text, prefixes) - {str(previous)}:
            return True
        if key == "account_type" and any(pattern.search(text) for value, pattern in _ACCOUNT.items() if value != previous):
            return True
        if key == "target_user" and set(_EMPLOYEE_CODE.findall(text)) - {str(previous).casefold()}:
            return True  # independent literal target evidence, even with an empty extractor
    return False


def _consume_pending_beneficiary(text: str, state: Mapping[str, Any], proposed: Mapping[str, str]) -> str:
    """Recognize an explicit beneficiary description only while target clarification is pending.

    The identifier is still NOT accepted as a slot here; B11 asks for exact
    target as before. Do not discard arbitrary text just because another actor
    was mentioned.
    """
    target = proposed.get("target_user") or sole_employee_code(text, requester_id_of(state))
    if isinstance(target, str) and target:
        identifier = re.escape(_normalized(target))
        # An explicit name in an ID's label (e.g. chị Lan (lan_nguyen)) may be
        # consumed only if grounded in an alphabetic component of that ID.
        aliases = [re.escape(part) for part in re.split(r"[_-]", _normalized(target))
                   if part.isalpha() and len(part) >= 2]
        alias = rf"(?: (?:{'|'.join(aliases)}))?" if aliases else ""
        label = _word(
            rf"(?:cua|cho|ho|giup)\s+(?:(?:anh|chi|ban|sep|co|chu|cau|ong|ba|bac){alias}\s+)?\(?{identifier}\)?"
        )
        text = label.sub(" ", text)
        text = _word(identifier).sub(" ", text)
    # A role explicitly offered as the beneficiary can lead to a new target
    # question; this never consumes a different action or arbitrary prose.
    return _word(r"(?:cua|cho|ho|giup) (?:sep|truong phong|truong nhom|quan ly|giam doc|dong nghiep|nhan vien moi)").sub(" ", text)


def _scope_consumed(state: Mapping[str, Any], slots: Mapping[str, str], names: set[str],
                    proposed: Mapping[str, str], source: str, *, needs_target: bool) -> bool:
    """Consume the entire reply with validated values; never discard residual prose."""
    rest = _remove_courtesy(source)
    if needs_target and state.get("intent") == "account" and "target_user" not in slots:
        rest = _consume_pending_beneficiary(rest, state, proposed)
    rest = _REDACTED_SECRET.sub(" ", _FACT_ASSERTION.sub(" ", rest))
    consumed: set[str] = set()
    for key in ("device_id", "software_name", "target_user", "account_type", "action"):
        value = slots.get(key)
        if not isinstance(value, str):
            continue
        left = _consume_value(rest, key, value)
        if left != rest:
            consumed.add(key)
        rest = left
    if names - consumed:
        return False
    rest = _NEUTRAL.sub(" ", rest)
    return not _SEPARATORS.sub("", rest)


def _missed_slot_evidence(state: Mapping[str, Any], proposed: Mapping[str, str], source: str,
                          prefixes: frozenset[str]) -> dict[str, str]:
    """Temporary lexical evidence for a RE-ASK when extraction made no progress.

    No value here is ever merged into graph state. It only distinguishes a
    grounded attempted missing-slot answer from an unparsed scope correction.
    """
    missing = set(state.get("missing_slots") or ())
    found = {key: value for key, value in proposed.items() if key in missing}
    if "device_id" in missing:
        devices = device_ids_in_text(source, prefixes, cued=True)
        if len(devices) == 1:
            found["device_id"] = next(iter(devices))
    if "account_type" in missing:
        matches = {key for key, pattern in _ACCOUNT.items() if pattern.search(source)}
        if len(matches) == 1:
            found["account_type"] = next(iter(matches))
    if "action" in missing:
        matches = {key for key in _DOMAIN_ACTIONS[str(state.get("intent"))] if _ACTION[key].search(source)}
        if len(matches) == 1:
            found["action"] = next(iter(matches))
    if "target_user" in missing:
        targets = set(_EMPLOYEE_CODE.findall(source))
        if len(targets) == 1:
            found["target_user"] = next(iter(targets))
    return found


def _safe_no_progress(state: Mapping[str, Any], proposed: Mapping[str, str], source: str,
                      prefixes: frozenset[str], *, needs_target: bool) -> bool:
    old = state.get("slots") or {}
    intent = state.get("intent")
    # With no committed consequential scope there is nothing stale to reuse.
    # Preserve the ordinary two-strike off-topic behavior for that initial case.
    if intent != "software" and not ({"action", "device_id", "account_type", "target_user"} & old.keys()):
        return True
    plain = _remove_courtesy(source).strip(" ,;.!?")
    if _NO_PROGRESS.fullmatch(plain):
        return True
    missing = set(state.get("missing_slots") or ())
    if "device_id" in missing and (_DEVICE_NO_PROGRESS.fullmatch(plain) or _INVALID_DEVICE_REPLY.fullmatch(plain)):
        return True  # explicit missing-device description or malformed ID, not a new action
    if "target_user" in missing and _INVALID_TARGET_REPLY.fullmatch(plain):
        return True
    temporary = _missed_slot_evidence(state, proposed, source, prefixes)
    return _scope_consumed(state, {**old, **temporary}, set(temporary), proposed, source,
                           needs_target=needs_target)


def bounded_nonaccess_reply(state: Mapping[str, Any], clean: Mapping[str, str],
                            proposed: Mapping[str, str], text: str, *, prefixes: frozenset[str],
                            needs_target: bool = False) -> bool:
    """Consistent slot-only scope or an explicitly harmless, non-mutating re-ask.

    'proposed' is the independently sanitized, *unfiltered* extractor result. A
    correction to a known slot never disappears when the missing-only result is built.
    An empty extraction cannot retain an old write when the reply is unparsed.
    """
    intent = str(state.get("intent"))
    if intent not in {"account", "vpn", "software"}:
        return True
    old = state.get("slots") or {}
    merged = {**old, **clean}
    action = merged.get("action", "install_software" if intent == "software" else None)
    if action == "check_vpn_status":
        # The existing target ownership/policy checks govern an already read-only path.
        return True
    source = _normalized(text)
    if (negated_selected_action(text, intent, action) or _LEADING_CANCEL.search(source)
            or _CORRECTION_HEAD.search(normalize_for_detect(text)) or _UNACCENTED_CORRECTION_HEAD.search(source)
            or _REVISION.search(source) or explicitly_guidance(text)
            or _known_conflict(state, proposed, source, prefixes)):
        return False
    if not clean:
        return _safe_no_progress(state, proposed, source, prefixes, needs_target=needs_target)
    return _scope_consumed(state, merged, set(clean), proposed, source, needs_target=needs_target)
