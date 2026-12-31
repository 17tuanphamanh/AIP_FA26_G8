"""Fail-closed grammar for a pending Access write's slot-only reply.

This deliberately does not classify free prose. The narrower supported grammar consumes all of the
redacted utterance using a validated slot tuple, action labels, bounded neutral phrases and a small
terminal purpose grammar. Residual words/negations/unsupported timing are not silently ignored.
"""
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from app.core.textnorm import fold_diacritics
from app.domain.slot_evidence import (
    consume_duration_evidence,
    consume_permission_evidence,
    durations_in_text,
    permission_levels_in_text,
)

_WRITE_ACTIONS = frozenset({"grant_permission", "extend_permission"})
_PUNCT = str.maketrans({"…": ".", "。": ".", "！": "!", "？": "?", "，": ",", "；": ";", "：": ":"})
_ACTION = {
    "extend_permission": re.compile(r"(?<!\w)(?:xin )?(?:gia han|keo dai)(?: quyen(?: da co| hien co)?)?(?!\w)"),
    "grant_permission": re.compile(r"(?<!\w)(?:xin cap|cap(?: lai)?|xin)(?: cho (?:toi|minh|em))? quyen(?: moi)?(?!\w)"),
}
# Courtesy is grammar, not scope. No standalone negation, revision verb or quantity may disappear.
_COURTESY = r"(?:nhe|nha|a|thoi|vay|di|giup minh voi|giup toi voi|giup em voi)"
_PURPOSE = re.compile(
    r"(?<!\w)(?:de|nham) (?:lam|chinh sua|doc|xem|soan|cap nhat) "
    r"(?:tai lieu|bao cao|van ban|tep|file)(?: tham khao)?(?=$|[,.!?\s]+$)"
)
_NEUTRAL = re.compile(
    r"(?<!\w)(?:toi thay|minh thay|em thay|doi toi dùng|doi minh dùng|chuyen nay o|đúng(?: la)? thu muc|dùng thu muc|"
    r"nhu da noi|thu muc|duong dan|muc quyen|loai quyen|quyen|cho (?:toi|minh|em)|cua (?:toi|minh|em)|"
    r"(?:toi|minh|em) can|giup (?:toi|minh|em)(?: voi)?|toi|minh|em|la|o|tai|vao|tren|trong|them|"
    r"chon|voi)(?!\w)"
)
_SEPARATORS = re.compile(r"[\s,;:.!?]+")
_NO_PROGRESS = re.compile(r"(?:(?:toi|minh|em) )?(?:khong nho|khong biet|chua ro|chua biet|de minh kiem tra)")
_PATH_ONLY_TOKEN = re.compile(r"(?<![\w./-])[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+){1,4}(?![\w./-])")
_LABELLED_PATH = re.compile(r"(?:thu muc|duong dan)(?: la)? ([a-z0-9_-]+)(?=[,.!?\s]|$)")
_DATE_PATH = re.compile(r"[0-9]+(?:/[0-9]+)+")
_EMPLOYEE = re.compile(r"(?<!\w)nv[0-9]{3,5}(?!\w)")
# Folding these tokens conflates permission negation (đừng) with affirmative đúng/dùng;
# preserving the original token also prevents an unaccented ambiguous "dung" from disappearing.
_ACCENT_SENSITIVE = re.compile(r"(?<!\w)(đừng|đúng|dùng|nửa)(?!\w)")
_NEGATED = re.compile(r"(?<!\w)(?:đừng|chớ)(?!\w)")
_PURPOSE_INTRO = re.compile(r"(?<!\w)(?:de|nham) ")
_LIMITING_TAIL = re.compile(r"(?<!\w)thoi(?=[,.!?\s]*$)")


def _fold_reply(original: str) -> str:
    return "".join(piece if i % 2 else fold_diacritics(piece)
                   for i, piece in enumerate(_ACCENT_SENSITIVE.split(original)))


def _without_terminal_courtesy(text: str) -> str:
    """Never consume a leading 'thôi' just because later evidence was removed."""
    for _ in range(2):
        match = re.search(rf"(?<!\w){_COURTESY}(?=[,.!?\s]*$)", text)
        if match is None or not text[:match.start()].strip(" ,;.!?"):
            break
        # 'để đọc tài liệu thôi' limits the permission scope, not courtesy.
        if _LIMITING_TAIL.fullmatch(match.group()) and _PURPOSE_INTRO.search(text[:match.start()]):
            break
        text = text[:match.start()].rstrip(" ,;.!?")
    return text


def _plain_missing_evidence(state: Mapping[str, Any], text: str) -> dict[str, str]:
    """Temporary evidence for another question if the extractor returned nothing; never merged into slots."""
    missing = set(state.get("missing_slots") or ())
    found: dict[str, str] = {}
    if "resource_path" in missing:
        paths = {m.group().rstrip(".") for m in _PATH_ONLY_TOKEN.finditer(text)}
        paths = {p for p in paths if not _DATE_PATH.fullmatch(p)}
        if len(paths) == 1:
            found["resource_path"] = next(iter(paths))
        elif not paths and (label := _LABELLED_PATH.search(text)) is not None:
            found["resource_path"] = label[1]
    words = _strip_token(text, found["resource_path"], path=True) if "resource_path" in found else text
    if "duration" in missing:
        periods = durations_in_text(words)
        if len(periods) == 1:
            days = next(iter(periods))
            if 1 <= days <= 999:
                found["duration"] = str(days)
    if "permission_level" in missing:
        levels = permission_levels_in_text(words)
        if len(levels) == 1:
            found["permission_level"] = next(iter(levels))
    if "target_user" in missing:
        users = set(_EMPLOYEE.findall(words))
        if len(users) == 1:
            found["target_user"] = next(iter(users))
    return found


def _strip_token(text: str, token: str, *, path: bool = False) -> str:
    source = fold_diacritics(token.casefold())
    edge = r"[\w./-]" if path else r"\w"
    return re.sub(rf"(?<!{edge}){re.escape(source)}(?!{edge})", " ", text)


_CHOICE_LEVEL = re.compile(
    r"(?:quyen )?(?:(?:doc|read|xem)\s*(?:/|va|hoac)\s*(?:ghi|write|chinh sua|sua)"
    r"|(?:ghi|write|chinh sua|sua)\s*(?:/|va|hoac)\s*(?:doc|read|xem))"
)


def ambiguous_permission_answer(state: Mapping[str, Any], text: str) -> bool:
    """A new missing level with two explicit options needs a choice, never an inferred upgrade."""
    slots = state.get("slots") or {}
    if (state.get("intent") != "access" or slots.get("action") != "grant_permission"
            or slots.get("permission_level") is not None or "permission_level" not in (state.get("missing_slots") or ())):
        return False
    normalized = " ".join(fold_diacritics(unicodedata.normalize("NFC", text).translate(_PUNCT).casefold()).split()).rstrip(" .?!")
    return _CHOICE_LEVEL.fullmatch(_without_terminal_courtesy(normalized)) is not None


def bounded_access_reply(state: Mapping[str, Any], clean: Mapping[str, str], text: str) -> bool:
    """Whether every possibly consequential word in a reply is covered by the grounded slot grammar.

    Called after slot sanitization, before merging into B11/B12. Even an empty extraction must not
    preserve an old scope after an unsupported correction; temporary fallback evidence permits
    only another question and is never written into the action.
    """
    before = state.get("slots") or {}
    merged = {**before, **clean}
    action = merged.get("action")
    if state.get("intent") != "access" or action == "view_permissions":
        return True
    # Also enforce the boundary while the action itself is missing. A dropped or unknown
    # action cannot license an old consequential slot tuple on a later reply.
    if action is not None and action not in _WRITE_ACTIONS:
        return False
    original = " ".join(unicodedata.normalize("NFC", text).translate(_PUNCT).casefold().split()).rstrip(" .?!")
    if _NEGATED.search(original):
        return False
    rest = _without_terminal_courtesy(_fold_reply(original))
    if not clean:
        if _NO_PROGRESS.fullmatch(rest):
            return True
        # Allow a fresh question on an ordinary missing-slot answer missed by the model. Do not mutate state.
        fallback = _plain_missing_evidence(state, rest)
        if fallback:
            return bounded_access_reply(state, fallback, text)
    # Strip named resource and beneficiary first, so file/folder words cannot become permission evidence.
    target_mentioned = False
    for key in ("resource_path", "target_user"):
        value = merged.get(key)
        if isinstance(value, str):
            left = _strip_token(rest, value, path=key == "resource_path")
            if key in clean and left == rest:
                return False
            if key == "target_user" and left != rest:
                target_mentioned = True
            rest = left
    if target_mentioned:
        rest = re.sub(r"(?<!\w)(?:cho|cua|nhan vien|ma nhan vien|nguoi dung|nguoi nhan|ma tai khoan)(?!\w)", " ", rest)
    # A bounded terminal purpose is accepted only as verb + a concrete object. 'để đọc thôi'
    # (no object), arbitrary subordinate scope or negation stays residual.
    rest = _PURPOSE.sub(" ", rest.strip())
    duration = merged.get("duration")
    if isinstance(duration, str) and duration.isdigit():
        left = consume_duration_evidence(rest, int(duration))
        if "duration" in clean and left == rest:
            return False
        if left != rest:
            left = re.sub(r"(?<!\w)(?:thoi han|so ngay|van|nhu truoc|(?:can )?dùng)(?!\w)", " ", left)
        rest = left
    level = merged.get("permission_level")
    if isinstance(level, str):
        left = consume_permission_evidence(rest, level)
        if "permission_level" in clean and left == rest:
            return False
        rest = left
    left = _ACTION[action].sub(" ", rest) if action in _ACTION else rest
    if "action" in clean and left == rest:
        return False
    rest = _NEUTRAL.sub(" ", left)
    return not _SEPARATORS.sub("", rest)
