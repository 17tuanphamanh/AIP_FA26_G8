"""V6 soát 12/11 (agent 05, D-91): slot CHUẨN HOÁ phải có dấu vết trong câu người dùng.

Trước: `account_type`, `permission_level`, `duration`, `action` do LLM điền không cần bằng chứng (`slots.MUST_APPEAR_IN_TEXT` không có) →
"Gia hạn quyền thư mục … giúp mình" + LLM bịa `duration=90` → gia hạn 90 ngày AUTO; "Đặt lại mật khẩu giúp mình" + LLM đoán `erp` →
đặt lại mật khẩu ERP AUTO; "… bị khoá, mở khoá giúp mình" + LLM trả `reset_password` → đặt lại mật khẩu thay vì mở khoá.

Luật (tất định, so trên bản chữ thường VÀ bản bỏ dấu):
- `account_type` / `permission_level`: câu phải có từ khoá của ĐÚNG giá trị đó.
- `duration`: câu phải có số + đơn vị (ngày/tuần/tháng/năm, số viết bằng chữ cũng được) hoặc CHỈ là một con số (câu trả lời cho câu hỏi số
  ngày); số ngày LLM điền phải bằng một trong các khoảng thời gian đọc được.
- `action` (account): chỉ bỏ khi câu có dấu vết của hành động KIA mà không có dấu vết của hành động LLM chọn (mâu thuẫn) — câu không nói rõ
  thì giữ như cũ (luồng chỉ tả lỗi đã chốt AUTO, C1 12/11).
- `action` (intent có từ hai hành động trở lên): câu CHỈ là lời đồng ý trống ("ừ", "ok em", "vâng ạ") không cho biết chọn hành động nào → bỏ.
Không khớp → `slot_not_in_text` → B11 hỏi câu cố định / câu hỏi slot như khi LLM để trống. Chiều an toàn: chỉ thêm câu hỏi.
"""

import re
import unicodedata
from typing import Final


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _both(pattern: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    return re.compile(pattern), re.compile(_fold(pattern))


_ACCOUNT_TYPE: Final = {
    "ad": _both(r"(?<!\w)(?:ad|active directory|windows|win|domain|pc|laptop|svc)(?!\w)|máy tính|đăng nhập máy|đăng nhập vào máy"
                r"|tài khoản máy|máy công ty|máy làm việc|tài khoản dịch vụ|service account|tài khoản công ty"),  # tài khoản dịch vụ nằm trong AD (R03)
    "email": _both(r"e-?mail|(?<!\w)mail(?!\w)|outlook|hộp thư|thư điện tử|webmail"),
    "erp": _both(r"(?<!\w)(?:erp|sap|misa|bravo)(?!\w)|phần mềm kế toán|hệ thống kế toán"),
}  # fmt: skip
_PERMISSION_LEVEL: Final = {
    "read": _both(r"đọc|chỉ xem|(?<!\w)(?:xem|read|view|readonly|read-only)(?!\w)"),
    "write": _both(r"(?<!\w)(?:ghi|sửa|chỉnh|write|edit|upload)(?!\w)|chỉnh sửa|tải lên|cập nhật|thêm file|xoá file|xóa file"),
    "full": _both(r"toàn quyền|(?<!\w)(?:full|admin)(?!\w)|đầy đủ|mọi quyền|quản trị"),
}  # fmt: skip
# Mở khoá: mọi nhắc tới "khoá/lock" (cả "bị quản trị viên khoá"); đặt lại: chỉ dấu vết rõ (không "sai mật khẩu" — hay đi kèm phủ định)
_UNLOCK: Final = _both(r"khoá|khóa|(?<!\w)(?:unlock|locked|lock)(?!\w)")
_RESET: Final = _both(r"đặt lại|(?<!\w)(?:reset|quên)(?!\w)|đổi mật khẩu|mật khẩu mới|cấp lại mật khẩu|không nhớ"
                      r"|hết hạn mật khẩu|mật khẩu hết hạn|(?<!\w)(?:mk|pass|password) mới")  # fmt: skip

_UNIT_DAYS: Final = {"ngày": 1, "day": 1, "days": 1, "tuần": 7, "week": 7, "weeks": 7, "tháng": 30, "month": 30, "months": 30,
                     "năm": 365, "year": 365, "years": 365}  # fmt: skip
_FOLDED_UNITS: Final = {_fold(k): v for k, v in _UNIT_DAYS.items()}
# Read an entire number phrase, not its trailing unit word (e.g. hai mươi ba = 23, never 3).
_ONES: Final = {
    "mot": 1, "hai": 2, "ba": 3, "bon": 4, "tu": 4, "nam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9,
}
_TAIL_ONES: Final = {**_ONES, "lam": 5}
_NUMBER_TOKENS: Final = set(_ONES) | {"muoi", "chuc", "tram", "linh", "le", "lam", "nua", "ruoi", "nghin", "ngan", "trieu", "ty", "va"}
_WORD_TOKEN: Final = "(?:" + "|".join(sorted(_NUMBER_TOKENS, key=len, reverse=True)) + ")"
_FIRST_WORD: Final = "(?:" + "|".join(sorted(set(_ONES) | {"muoi", "nua", "nghin", "ngan", "trieu", "ty"}, key=len, reverse=True)) + ")"
_NUMBER_EXPR: Final = rf"(?:[+-]?[0-9]+(?:[.,][0-9]+)?|{_FIRST_WORD}(?:\s+{_WORD_TOKEN})*)"
_UNIT: Final = "|".join(sorted(_FOLDED_UNITS, key=len, reverse=True))
_SPAN: Final = re.compile(rf"(?<![\w./-])({_NUMBER_EXPR})\s*({_UNIT})(?!\w)")
# A preceding number sharing the final unit is a range/alternative, not a unique period.
# The connector and optional copula belong to the same period expression.
# A naked preceding number is incomplete too; never choose only the last value.
_PERIOD_CONNECTOR: Final = r"hoac|hay|den|toi|or|to|va|and|cong|plus|roi|them"
_SHARED_UNIT_ALTERNATIVE: Final = re.compile(
    rf"(?<![\w./-]){_NUMBER_EXPR}(?:\s*(?:{_PERIOD_CONNECTOR}|[,/–—-])\s*(?:la\s+)?)?\s*$"
)
_PERIOD_LAST_WORD: Final = "|".join(sorted(set(_ONES) | {"muoi", "chuc", "tram", "nua", "nghin", "ngan", "trieu", "ty"}, key=len, reverse=True))
_PERIOD_CANDIDATE: Final = re.compile(rf"(?:[0-9]|(?<!\w)(?:{_PERIOD_LAST_WORD}))\s*(?:{_UNIT})(?!\w)")
_CORRECTION_VERB: Final = r"(?:doi|sua|chuyen|thay)(?:\s+(?:thoi han|thoi gian|so ngay))?\s+(?:thanh|sang|lai)"
_PERIOD_CORRECTION: Final = rf"a\s+nham|nham|khong phai|{_CORRECTION_VERB}"
_TRAILING_ALT: Final = re.compile(
    rf"^\s*(?:(?:[,;]\s*)?(?:{_PERIOD_CONNECTOR}|{_PERIOD_CORRECTION})(?!\w)\s*[,;:]?\s*(?:la\s+)?|[,;]\s*|[-–—/]\s*)"
)
_CORRECTION_AFTER: Final = re.compile(
    rf"(?<!\w)(?:{_PERIOD_CORRECTION})(?!\w)\s*[,;:]?\s*(?:la\s+)?"
)
_DIRECT_DANGLING: Final = re.compile(r"^\s+(?=\S)")
_ADDITIVE_MARKER: Final = re.compile(r"(?<!\w)(?:va|and|cong|plus|roi|them)(?!\w)")
_TRAILING_NUMBER: Final = re.compile(rf"{_NUMBER_EXPR}(?!\w)")
_TRAILING_INDEFINITE: Final = re.compile(r"(?:vinh vien|vo han|khong (?:co )?thoi han|khong gioi han|permanently|indefinitely)(?!\w)")
_TRAILING_ABSOLUTE: Final = re.compile(
    r"(?:(?:den|toi)\s+)?(?:"
    r"(?:het|cuoi|dau)\s+(?:ngay|tuan|thang|quy|nam)(?!\w)|"
    r"(?:ngay|tuan|thang|quy|nam)\s+(?:nay|toi|sau)(?!\w)|"
    r"(?:ngay\s+)?[0-9]{1,2}[/.-][0-9]{1,2}(?!\w))"
)
_POST_FRACTION: Final = re.compile(r"^\s+ruoi(?!\w)")
_POST_HALF_ACCENTED: Final = re.compile(r"^\s+nửa(?!\w)")
_POST_MORE: Final = re.compile(r"^\s+nua(?!\w)")


def _parse_number(raw: str) -> float | None:
    if raw.isascii() and raw.isdigit() and 1 <= int(raw) <= 999:
        return float(int(raw))
    terms = raw.split()
    if terms == ["nua"]:
        return 0.5
    if len(terms) == 1 and terms[0] in _ONES:
        return float(_ONES[terms[0]])
    if terms == ["muoi"]:
        return 10.0
    hundreds = 0
    if len(terms) >= 2 and terms[0] in _ONES and terms[1] == "tram":
        hundreds = 100 * _ONES[terms[0]]
        terms = terms[2:]
        if not terms:
            return float(hundreds) if hundreds <= 365 else None
        if len(terms) == 2 and terms[0] in {"linh", "le"} and terms[1] in _ONES:
            value = hundreds + _ONES[terms[1]]
            return float(value) if value <= 365 else None
    if terms and terms[0] == "muoi":
        value, tail = hundreds + 10, terms[1:]
    elif len(terms) >= 2 and terms[0] in _ONES and _ONES[terms[0]] >= 2 and terms[1] in {"muoi", "chuc"}:
        value, tail = hundreds + 10 * _ONES[terms[0]], terms[2:]
    else:
        return None
    if len(tail) > 1 or (tail and tail[0] not in _TAIL_ONES):
        return None
    if tail:
        value += _TAIL_ONES[tail[0]]
    return float(value) if 1 <= value <= 365 else None


def whole_relative_integer(text: str, unit: str) -> int | None:
    """Exact positive relative-period integer; preserve tone-dependent ambiguity."""
    original = unicodedata.normalize("NFC", text.casefold().strip())
    period_unit = unicodedata.normalize("NFC", unit.casefold())
    folded = _fold(original)
    if not original.isdigit():
        tokens = original.split()
        if original.isascii() and period_unit.isascii():
            # Unaccented 'chin muoi' is ambiguous between ninety and nine/ten.
            if (len(tokens) == 2 and tokens[1] == "muoi") or tokens in (["sau"], ["tu"]):
                return None
        elif _fold(period_unit) in _FOLDED_UNITS:
            canonical = {"một", "mốt", "hai", "ba", "bốn", "tư", "năm", "lăm", "sáu", "bảy", "bẩy", "tám", "chín",
                         "mười", "mươi", "chục", "trăm", "linh", "lẻ"}
            if not set(tokens) <= canonical or tokens[0] == "mốt":
                return None
            if tokens[-1] == "năm" and len(tokens) > 1 and tokens[-2] in {"mười", "mươi", "chục"}:
                return None  # Could mean a number of years rather than a numeral ending in five.
            for index, token in enumerate(tokens):
                if token == "mười" and index not in (0, 2):
                    return None  # 'chín mười' = nine or ten, not ninety.
                if token == "mươi" and (index == 0 or index == 2):
                    return None  # a standalone ten is 'mười', not 'mươi'.
        else:
            return None
    value = _parse_number(folded)
    if value is None or value < 1 or not value.is_integer():
        return None
    return int(value)


def _duration_spans(folded: str, original: str | None = None) -> list[tuple[int, int, int]]:
    """Offsets on folded text; invalid/unsupported number phrases are never partially consumed."""
    if original is not None and len(original) != len(folded):
        return []  # Offsets cannot be aligned; do not silently accept a folded value.
    stripped = folded.strip().rstrip(" .!?")
    bare = _parse_number(stripped)
    if bare is not None and bare >= 1:
        start = len(folded) - len(folded.lstrip())
        if original is not None and len(original) == len(folded) and not stripped.isdigit():
            phrase = original[start:start + len(stripped)]
            if whole_relative_integer(phrase, "ngay" if phrase.isascii() else "ngày") is None:
                return []
        return [(start, start + len(stripped), round(bare))]
    found: list[tuple[int, int, int]] = []
    for match in _SPAN.finditer(folded):
        number = _parse_number(match[1])
        tail = folded[match.end():]
        original_tail = original[match.end():] if original is not None and len(original) == len(folded) else ""
        if number is None or _POST_FRACTION.match(tail) or _POST_HALF_ACCENTED.match(original_tail):
            continue
        if original is not None and _SHARED_UNIT_ALTERNATIVE.search(folded[:match.start()]):
            continue
        if original is not None and not match[1].isdigit():
            phrase = original[match.start(1):match.end(1)]
            unit = original[match.start(2):match.end(2)]
            # All supported units must preserve original spelling, not only days.
            if number.is_integer():
                if whole_relative_integer(phrase, unit) is None:
                    continue
            elif phrase != "nửa" and not (phrase == "nua" and unit.isascii()):
                continue
        days = round(number * _FOLDED_UNITS[match[2]])
        plus = _POST_MORE.match(tail)  # 'thêm 30 ngày nữa', not accented 'nửa' rejected above
        if days > 0:
            found.append((match.start(), match.end() + (plus.end() if plus else 0), days))
    return found


# Lời đồng ý trống (so trên bản bỏ dấu): MỌI từ thuộc hai tập dưới và có ít nhất một từ đồng ý. Thêm từ nào khác là không còn trống.
_AGREE: Final = frozenset({
    "u", "uh", "uhm", "um", "o", "ok", "oke", "okay", "oki", "okie", "yes", "yep", "vang", "da", "dung", "duoc", "phai", "co", "dong", "y",
})  # fmt: skip
_AGREE_FILLER: Final = frozenset({
    "roi", "nhe", "nha", "a", "di", "vay", "the", "em", "anh", "chi", "ban", "minh", "lam", "luon", "giup", "voi",
})  # fmt: skip


def _hit(pair: tuple[re.Pattern[str], re.Pattern[str]], text: str) -> bool:
    lowered = text.casefold()
    return pair[0].search(lowered) is not None or pair[1].search(_fold(lowered)) is not None


def permission_levels_in_text(text: str) -> frozenset[str]:
    """Level evidence shared by slot extraction and access revision checks (caller removes path tokens)."""
    return frozenset(name for name, pair in _PERMISSION_LEVEL.items() if _hit(pair, text))


def durations_in_text(text: str) -> frozenset[int]:
    """Grounded relative periods in days, including bounded Vietnamese compounds; no inferred absolute date."""
    normalized = unicodedata.normalize("NFC", text.casefold())
    return frozenset(days for _, _, days in _duration_spans(_fold(normalized), normalized))


def has_ambiguous_duration_evidence(text: str) -> bool:
    """Require all period-like evidence to be covered, never ignore malformed or rejected alternatives."""
    normalized = unicodedata.normalize("NFC", text.casefold())
    folded = _fold(normalized)
    strict = _duration_spans(folded, normalized)
    if set(_duration_spans(folded)) - set(strict):
        return True

    def covered(start: int, end: int) -> bool:
        return any(a <= start and end <= b for a, b, _ in strict)

    # Full raw expressions include malformed/fractional periods rejected in both passes.
    # Last-token candidates also catch incomplete ranges whose boundary prevents a full match.
    if any(not covered(m.start(), m.end()) for pattern in (_SPAN, _PERIOD_CANDIDATE) for m in pattern.finditer(folded)):
        return True
    for _, end, _ in strict:
        suffix = folded[end:]
        marker = _TRAILING_ALT.match(suffix)
        corrections = list(_CORRECTION_AFTER.finditer(suffix))
        # When an adjacent bare number lacks even a connector, it is not a complete period.
        direct = _DIRECT_DANGLING.match(suffix)
        if direct is not None and _TRAILING_NUMBER.match(suffix[direct.end():]):
            markers = ([marker] if marker is not None else []) + corrections + [direct]
        else:
            markers = ([marker] if marker is not None else []) + corrections
        for marker in markers:
            rest = suffix[marker.end():]
            if _TRAILING_INDEFINITE.match(rest) or _TRAILING_ABSOLUTE.match(rest):
                return True
            if _TRAILING_NUMBER.match(rest):
                if _ADDITIVE_MARKER.search(marker.group()):
                    return True  # Separate periods joined additively need explicit clarification, even if equal.
                following = _SPAN.match(rest)
                if following is None or not covered(end + marker.end(), end + marker.end() + following.end()):
                    return True  # Correction after punctuation/courtesy still cannot retain the old value.
    return False


def consume_duration_evidence(folded: str, expected: int) -> str:
    """Remove only complete, matching duration spans from already-folded text for the Access reply gate."""
    out = folded
    for start, end, days in reversed(_duration_spans(folded)):
        if days == expected:
            out = out[:start] + " " + out[end:]
    return out


def consume_permission_evidence(folded: str, expected: str) -> str:
    """Remove only phrases grounding the matching privilege level, not any negation or other level."""
    pair = _PERMISSION_LEVEL.get(expected)
    if pair is None:
        return folded
    pattern = re.compile(rf"(?:(?<!\w)(?:chi can|chi muon|chi)\s+)?(?:{pair[1].pattern})")
    return pattern.sub(" ", folded)


def bare_agreement(text: str) -> bool:
    """Câu chỉ là lời đồng ý, không nêu nội dung nào ("ừ", "ok em", "đúng rồi ạ")."""
    words = set(re.findall(r"\w+", _fold(text.casefold())))
    return bool(words & _AGREE) and words <= _AGREE | _AGREE_FILLER


def lacks_evidence(key: str, value: str, text: str, *, intent_actions: frozenset[str] = frozenset()) -> bool:
    """True khi slot chuẩn hoá `key=value` KHÔNG có dấu vết trong `text` (câu đã che) → bỏ `slot_not_in_text`. Khoá khác → False."""
    if key == "account_type":
        pair = _ACCOUNT_TYPE.get(value)
        return pair is None or not _hit(pair, text)
    if key == "permission_level":
        pair = _PERMISSION_LEVEL.get(value)
        return pair is None or not _hit(pair, text)
    if key == "duration":
        return (not value.isdigit() or durations_in_text(text) != {int(value)}
                or has_ambiguous_duration_evidence(text))
    if key == "action" and len(intent_actions) > 1 and bare_agreement(text):
        return True
    if key == "action" and intent_actions == {"reset_password", "unlock_account"}:
        unlock, reset = _hit(_UNLOCK, text), _hit(_RESET, text)
        return (value == "reset_password" and unlock and not reset) or (value == "unlock_account" and reset and not unlock)
    return False
