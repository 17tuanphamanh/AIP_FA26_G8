"""Tin nhắn trong `conversation` (phase3 mục 10.2, 3-Q28 bản 1.1; chốt P9 3g) — theo khuôn B20 `{role, kind, text, ref}`.

- `kind` ∈ `answer` (B10), `question` (B11), `result` (B18), `rejection` (B16 — Phase 4 4c P1), `escalation` (B20 — đã có), `duplicate`
  (B3 — M1), `approval_pending` (B15 — Q3 M4). `needs` như
  tham số `notify_user`.
- `sources` CHỈ ở `answer`, mỗi nguồn ĐÚNG 3 khoá `chunk_id`, `title`, `heading_path` — không đoạn trích, không bằng chứng
  đã mở rộng (P9).
- Tin người dùng `{role: "user", text}`: `text` là bản ĐÃ CHE (P3) — node chỉ gọi `user_msg` với văn bản đã qua guard.
- Tin kết quả B18 (3h, phase3 11.4 bước 6; P6): theo MẪU, không LLM — chỉ ghép enum (`cert_status`), định danh máy (regex),
  số ngày và ngày hết hạn từ `ExecutionResult.outputs` (đã lọc regex ở model — Q-3h-2). `action_type` lạ → `ValueError` (E9).
  T24 (P4, bảng 7.3): thêm 6 mẫu account/software/access; `result_text` tự lọc lại `outputs` theo `EXEC_OUTPUT_PATTERNS` và định
  danh trong `params` theo mẫu (lớp thứ hai); `{đích}` = `person_phrase` (Q-T24-2); `view_permissions` đọc dòng quyền từ
  `diagnostics` của B6 qua `permission_rows` (≤ 10 dòng; không có dữ liệu → "chưa đọc được" — Q-T24-5).

`conversation` giữ 20 tin cuối (reducer `append_capped(20)` ở `ticket_state.py`); `GET /api/tickets/{id}` đọc từ checkpoint.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo

from app.domain.action import SOFTWARE_NAME, Action, FactValue
from app.domain.children import ChildView, summary_text
from app.domain.requester_choice import CONSENT_CANCELLED_TEXT, CONSENT_EXPIRED_TEXT
from app.domain.ticket_state import EXEC_OUTPUT_PATTERNS, ChunkRef, Msg

# Q3 (ĐP 09/11): + `approval_pending` (B15 — tin chờ duyệt, needs `none`; FE hiện như tin thường, không nút). Không phải `NOTICE_KINDS`:
# notice con của B15 dùng `result` cho tới migration thêm loại riêng.
MSG_KINDS: Final = ("answer", "question", "result", "rejection", "escalation", "duplicate", "approval_pending")
SOURCE_KEYS: Final = ("chunk_id", "title", "heading_path")


def source_of(chunk: ChunkRef) -> dict[str, str]:
    return {"chunk_id": chunk.chunk_id, "title": chunk.title, "heading_path": chunk.heading_path}


def answer_msg(text: str, ref: str | None, cited: Sequence[ChunkRef]) -> Msg:
    """Câu trả lời B10; `cited` = các chunk top-5 được trích (không trùng, giữ thứ tự)."""
    seen: dict[str, dict[str, str]] = {}
    for c in cited:
        seen.setdefault(c.chunk_id, source_of(c))
    return {"role": "assistant", "kind": "answer", "text": text, "ref": ref, "needs": "confirm",
            "sources": list(seen.values())}  # fmt: skip


def question_msg(text: str, ref: str | None) -> Msg:
    return {"role": "assistant", "kind": "question", "text": text, "ref": ref, "needs": "answer"}


# ---- Q1 (ĐP 09/11, D-75): câu hỏi phân loại CỐ ĐỊNH của B3 — không LLM -----------------------------------------------------------
# Trần một tin người dùng (API `POST /api/tickets`, `/reply`) — một nguồn; `api/tickets.py` dùng lại. Câu ghép sau câu hỏi phân loại cũng ≤ trần này.
TEXT_MAX: Final = 4000
TRIAGE_ORIGIN: Final = "triage"  # khoá `origin` của tin câu hỏi phân loại — SSE (`api/events.pick_message`) tách với câu hỏi B11
TRIAGE_SCOPE: Final = "Chào bạn, mình là trợ lý IT. Mình xử lý trực tiếp: VPN, tài khoản và mật khẩu, cài phần mềm, quyền truy cập thư mục"
IT_HELP_CLAUSE: Final = "và hướng dẫn các sự cố IT thường gặp như máy in, Wi-Fi, Outlook"  # chỉ khi ENABLE_IT_HELP bật (D-76)
TRIAGE_ASK: Final = "Bạn đang gặp việc gì? Mô tả ngắn giúp mình, ví dụ:"


def triage_question(it_help: bool) -> str:
    """Câu hỏi phân loại (lời giao ĐP 09/11). Cờ `ENABLE_IT_HELP` tắt → bỏ vế hướng dẫn và ví dụ máy in (ĐP chốt điểm 1, DỪNG 1 phần 2)."""
    if it_help:
        return f'{TRIAGE_SCOPE}; {IT_HELP_CLAUSE}. {TRIAGE_ASK} "VPN báo lỗi 809" hoặc "máy in không in được".'
    return f'{TRIAGE_SCOPE}. {TRIAGE_ASK} "VPN báo lỗi 809" hoặc "quên mật khẩu máy tính".'


def triage_msg(text: str, ref: str | None) -> Msg:
    """Tin câu hỏi phân loại: như `question_msg` (FE/API coi là câu hỏi chờ trả lời) + `origin` để không lẫn với câu hỏi B11."""
    return {**question_msg(text, ref), "origin": TRIAGE_ORIGIN}


def combine_triage(original: str, reply: str, limit: int = TEXT_MAX) -> tuple[str, bool]:
    """Câu ghép sau câu hỏi phân loại = câu gốc (đã che) + "\\n" + câu trả lời (đã che), ≤ `limit` (ĐP chốt điểm 3): giữ NGUYÊN câu trả lời,
    cắt PHẦN ĐẦU câu gốc ở ranh giới khoảng trắng (mặt nạ `<…_n>`/`[…]` không có khoảng trắng nên không bị cắt đôi), đánh dấu "…".
    Câu trả lời một mình đã chạm trần → chỉ còn câu trả lời. Trả (câu ghép, đã cắt?)."""
    whole = f"{original}\n{reply}"
    if len(whole) <= limit:
        return whole, False
    room = limit - len(reply) - 2  # "…" + "\n"
    if room <= 0:
        return reply, True
    tail = original[len(original) - room:]
    if not original[len(original) - room - 1].isspace():  # đang ở giữa một từ → bỏ tới khoảng trắng kế tiếp
        cut = next((i for i, ch in enumerate(tail) if ch.isspace()), len(tail))
        tail = tail[cut:]
    tail = tail.lstrip()
    return (f"…{tail}\n{reply}" if tail else reply), True


FOLDER_PICK_QUESTION: Final = "Bạn muốn gia hạn quyền ở thư mục nào? Hãy gửi đúng đường dẫn nhé."


def last_question(state: Any) -> str:
    """Chữ của tin `question` CUỐI trong `conversation` — đúng bản đã gửi người dùng (B11 chỉ ghi tin sau scrub + output guard; ngoài B11
    chỉ B3 tạo tin `question` — câu hỏi phân loại cố định, Q1). Không có → "" (không lấy tin người dùng hay tin khác thay). Dùng cho
    `b11_extract_slots.question` (M4, `clarify_wait`) và `b11_clarify_question.last_question` (Q11, `b11_slots` — lượt B11 đầu không đọc hàm
    này, để câu hỏi phân loại không thành "câu B11 vừa hỏi")."""
    for msg in reversed(list(state.get("conversation") or [])):
        if msg.get("role") == "assistant" and msg.get("kind") == "question":
            if msg.get("origin") == "own_folder_hint":
                return FOLDER_PICK_QUESTION  # danh sách quyền không được đưa vào prompt trích slot
            return str(msg.get("text") or "")
    return ""


# ---- Q13a (D-78, 11/11, bản nộp main): hỏi tiếp sau câu trả lời KB trong CÙNG ticket ------------------------------------------------
# Ghi chú "Chưa ổn" của người dùng ghép sau câu gốc với tiền tố CỐ ĐỊNH (không LLM) để B2/B3/B10 hiểu đây là phản hồi sau hướng dẫn.
FOLLOWUP_MAX_ROUNDS: Final = 2
FOLLOWUP_PREFIX: Final = "Đã làm theo hướng dẫn nhưng chưa ổn: "


def followup_note(state: Any) -> str:
    """D-100: ghi chú (đã che) của vòng hỏi tiếp hiện tại = phần đuôi `redacted_request` do `confirm_wait` ghép, bỏ tiền tố."""
    n = int(state.get("triage_reply_chars") or 0)
    tail = str(state.get("redacted_request") or "")[-n:] if n > 0 else ""
    return tail.removeprefix(FOLLOWUP_PREFIX).strip()
NO_PREVIOUS_ANSWER: Final = "(chưa có)"


def last_answer(state: Any) -> str:
    """Chữ của tin `answer` CUỐI trong `conversation` — đúng câu trả lời KB đã gửi người dùng (B10 chỉ ghi tin sau output guard). Không có →
    "". Dùng cho biến `previous_answer` của `b10_answer` ở vòng hỏi tiếp (Q13a) — câu bot, không phải chữ người dùng."""
    for msg in reversed(list(state.get("conversation") or [])):
        if msg.get("role") == "assistant" and msg.get("kind") == "answer":
            return str(msg.get("text") or "")
    return ""


def user_msg(redacted_text: str) -> Msg:
    return {"role": "user", "text": redacted_text}


DEVICE_ID: Final = re.compile(r"[A-Z]{2,4}-\d{3,5}")  # cùng mẫu `value_rules.device_id` (slots.yaml)
# T20a P11 — cùng mẫu `value_rules.target_user` / `value_rules.resource_path` (slots.yaml; test m1 ghim bằng nhau): định danh
# chỉ được ghép vào tin khi qua mẫu (5.1.8 mục 8 — không chép chữ người dùng ngoài định danh đã qua regex).
USER_ID: Final = re.compile(r"[a-z0-9_]{3,64}")
RESOURCE_PATH: Final = re.compile(r"(?!.*(^|/)\.{1,2}(/|$))[A-Za-z0-9_-]+(/[A-Za-z0-9_.-]+){0,4}")
CERT_STATUS_TEXT: Final = {"valid": "còn hiệu lực", "expired": "đã hết hạn", "revoked": "đã bị thu hồi", "none": "chưa có"}
ASK_CONFIRM: Final = "Bạn thử kết nối lại rồi xác nhận giúp mình nhé."
# Q2 M3 (ĐP 09/11): mẫu `check_vpn_status` — kết quả kiểm tra có vấn đề thì GỢI Ý bước tiếp (chỉ câu chữ, không tự sinh hành động);
# đứng sau dòng trạng thái, trước câu mời xác nhận. `{device}` = "máy <mã>" (qua `DEVICE_ID`) hoặc "máy của bạn". Lúc này ô nhập là
# ghi chú xác nhận → yêu cầu mới mở bằng mục "Yêu cầu mới" ở thanh bên (FE `auth/permissions.ts` CHAT_NAV). Không ghi "cần IT
# duyệt": gia hạn máy của chính mình trong giờ hành chính thường tự động (KB-VPN-004).
VPN_STATUS_NEXT: Final[Mapping[str, str]] = {
    "expired": ('Chứng chỉ hết hạn là lý do máy không vào được VPN. Để gia hạn, bạn bấm "Yêu cầu mới" ở thanh bên và nhắn '
                '"gia hạn chứng chỉ VPN {device}", mình sẽ xử lý.'),
    "revoked": ('Chứng chỉ đã bị thu hồi nên máy không vào được VPN. Để xin cấp lại, bạn bấm "Yêu cầu mới" ở thanh bên và nhắn '
                '"cấp lại quyền VPN {device}".'),
}  # fmt: skip
VPN_STATUS_UNREGISTERED: Final = "Máy chưa đăng ký VPN nên chưa kết nối được; mình chuyển kỹ thuật viên nếu bạn cần đăng ký."
RESULT_ACTIONS: Final = frozenset({
    "renew_vpn_cert", "reissue_vpn_access", "check_vpn_status",
    "reset_password", "unlock_account", "install_software", "view_permissions", "grant_permission", "extend_permission",
})  # có mẫu ở `result_text` — T24 P4: đủ 9  # fmt: skip
# T24 bảng 7.3 / 7.4: `{loại}` của tài khoản (enum `account_type`)
ACCOUNT_TYPE_TEXT: Final[Mapping[str, str]] = {"ad": "đăng nhập (AD)", "email": "email", "erp": "ERP"}
# Chấm thử 11/11: tin kết quả từng in khoá chuẩn hoá ("Đã cài adobe-acrobat-pro"). Tên hiển thị là HẰNG trong mã, chép từ danh mục
# phần mềm của mock (`mock_services/seed.json`, `display_name`) — KHÔNG đọc tên do hệ thống ngoài trả về lúc chạy (Q-T24-7 giữ nguyên).
# Khoá ngoài bảng → in khoá chuẩn hoá như cũ.
SOFTWARE_LABELS: Final[Mapping[str, str]] = {
    "zoom": "Zoom", "vscode": "Visual Studio Code", "7zip": "7-Zip", "ms-office": "Microsoft Office",
    "adobe-acrobat-pro": "Adobe Acrobat Pro", "ms-project": "Microsoft Project", "autocad": "AutoCAD",
}  # fmt: skip


_LABEL_KEY = re.compile(r"[^a-z0-9]")  # kiểm thử 12/11 (D4): slot "7-zip" (= tên hiển thị "7-Zip" chuẩn hoá) ≠ khoá danh mục "7zip"
_LABELS_BY_BARE_KEY: Final[Mapping[str, str]] = {_LABEL_KEY.sub("", k): v for k, v in SOFTWARE_LABELS.items()}


def software_label(raw: str) -> str:
    """Khoá chuẩn hoá → tên hiển thị (bảng hằng); không trùng khoá thì so khoá đã bỏ dấu nối/chấm ("7-zip", "vs-code", "ms.office"
    → "7zip", "vscode", "msoffice"); khoá hợp mẫu ngoài bảng → giữ khoá; sai mẫu → "phần mềm". Chỉ đổi CHỮ HIỂN THỊ — không đổi
    khoá gửi tool hay mã băm hành động."""
    if not SOFTWARE_NAME.fullmatch(raw):
        return "phần mềm"
    return SOFTWARE_LABELS.get(raw) or _LABELS_BY_BARE_KEY.get(_LABEL_KEY.sub("", raw), raw)
PERMISSION_LEVELS: Final = frozenset({"read", "write", "full"})
# Chấm thử 11/11 (T2): tin kết quả từng in enum thô ("Đã cấp quyền read thư mục…"). Nhãn tiếng Việt cho tin người dùng; danh sách quyền
# (view_permissions) giữ enum như cũ.
PERMISSION_LEVEL_TEXT: Final[Mapping[str, str]] = {"read": "đọc", "write": "ghi", "full": "toàn quyền"}
MAX_PERMISSION_ROWS: Final = 10
ASK_CONFIRM_LOGIN: Final = "Bạn đăng nhập thử rồi xác nhận giúp mình nhé."
ASK_CONFIRM_OPEN: Final = "Bạn mở thử rồi xác nhận giúp mình nhé."
ASK_CONFIRM_VIEW: Final = "Bạn xem đã đủ chưa rồi xác nhận giúp mình nhé."
# Lô N (N10, ca TC07): đối tượng KHÁC người gửi (`requested_for != requester_id` — đúng quy tắc của `person_phrase`) → người gửi
# không tự thử được; câu xác nhận nói việc của người gửi. Tài khoản dịch vụ = fact `target_is_service_account` (B6
# `check_account_status`; `ACCOUNT_TYPE_TEXT` chỉ có ad/email/erp). Ca tự yêu cầu cho mình dùng câu cũ y nguyên.
ASK_CONFIRM_OTHER: Final = "Bạn nhờ người dùng máy này kết nối lại rồi xác nhận giúp mình nhé."
ASK_CONFIRM_LOGIN_OTHER: Final = "Bạn nhờ người dùng tài khoản này đăng nhập thử rồi xác nhận giúp mình nhé."
ASK_CONFIRM_LOGIN_SERVICE: Final = "Bạn kiểm tra dịch vụ dùng tài khoản này đã đăng nhập lại được chưa rồi xác nhận giúp mình nhé."
ASK_CONFIRM_OPEN_OTHER: Final = "Bạn nhờ người được yêu cầu mở thử rồi xác nhận giúp mình nhé."
ASK_CONFIRM_VIEW_OTHER: Final = "Bạn xem danh sách quyền này đã đủ chưa rồi xác nhận giúp mình nhé."
RESET_SMS_TAIL: Final = "bạn sẽ được yêu cầu đổi mật khẩu khi đăng nhập."
RESET_SMS_TAIL_OTHER: Final = "người dùng tài khoản này sẽ được yêu cầu đổi mật khẩu ở lần đăng nhập tới."
RESET_DEFAULT_OTHER: Final = "Người dùng tài khoản này sẽ được yêu cầu đổi mật khẩu ở lần đăng nhập tới."


def _until(outputs: Mapping[str, str]) -> str:
    expires = outputs.get("expires_on")
    return f", hiệu lực tới {date.fromisoformat(expires):%d/%m/%Y}" if expires else ""


# T24 P4 (TQ-8): một dòng quyền cho mẫu `view_permissions` — (đường dẫn qua `RESOURCE_PATH`, mức enum, ngày hết hạn địa phương
# hoặc None = không thời hạn). Dựng bằng `permission_rows` từ `diagnostics` của B6 (dữ liệu tool).
type PermRow = tuple[str, str, date | None]


def person_phrase(requested_for: str, requester_id: str) -> str:
    """T24 (Q-T24-2): cụm chỉ NGƯỜI bị tác động cho `{đích}` của tin kết quả B18 — người gửi → "bạn"; khác → mã nhân viên (qua
    `USER_ID`); sai mẫu → "người được yêu cầu"."""
    if requested_for == requester_id:
        return "bạn"
    return requested_for if USER_ID.fullmatch(requested_for) else "người được yêu cầu"


def _confirm_texts(action: Action, requester_id: str) -> tuple[str, str, str, str]:
    """(kết nối VPN, đăng nhập, mở thử, xem) — câu xác nhận theo đối tượng: của mình → câu cũ; người khác → câu cho bên thứ ba;
    tài khoản dịch vụ (`target_is_service_account is True`) → câu kiểm dịch vụ cho mẫu đăng nhập."""
    if action.requested_for == requester_id:
        return ASK_CONFIRM, ASK_CONFIRM_LOGIN, ASK_CONFIRM_OPEN, ASK_CONFIRM_VIEW
    service = action.facts.get("target_is_service_account") is True
    login = ASK_CONFIRM_LOGIN_SERVICE if service else ASK_CONFIRM_LOGIN_OTHER
    return ASK_CONFIRM_OTHER, login, ASK_CONFIRM_OPEN_OTHER, ASK_CONFIRM_VIEW_OTHER


def _local_date(raw: object, tz: ZoneInfo) -> date | None:
    """ISO datetime (có múi giờ; không có → coi là UTC) → ngày địa phương. Sai kiểu → TypeError, sai dạng → ValueError."""
    if not isinstance(raw, str):
        raise TypeError("expires_at không phải chuỗi")
    at = datetime.fromisoformat(raw)
    return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)).astimezone(tz).date()


def permission_rows(raw: object, tz: str) -> tuple[PermRow, ...] | None:
    """T24 P4 (TQ-8, Q-T24-5): `diagnostics["check_current_permissions"]` (B6, JSON) → các dòng hợp lệ. Không phải danh sách
    (thiếu khoá, None = 404/không chẩn đoán) → None ("chưa đọc được"); danh sách → dòng sai mẫu bị bỏ (chưa cắt 10)."""
    if not isinstance(raw, list):
        return None
    zone = ZoneInfo(tz)
    rows: list[PermRow] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        path, level, expires = item.get("path"), item.get("level"), item.get("expires_at")
        if not isinstance(path, str) or not RESOURCE_PATH.fullmatch(path) or level not in PERMISSION_LEVELS:
            continue
        try:
            day = None if expires is None else _local_date(expires, zone)
        except (TypeError, ValueError):
            continue
        rows.append((path, str(level), day))
    return tuple(rows)


def _out(outputs: Mapping[str, str], key: str) -> str | None:
    """Giá trị `outputs[key]` CHỈ khi qua mẫu P4 (lớp thứ hai sau `ExecutionResult`); ngày phải là ngày thật."""
    value = outputs.get(key)
    pattern = EXEC_OUTPUT_PATTERNS.get(key)
    if not isinstance(value, str) or pattern is None or not pattern.fullmatch(value):
        return None
    if key == "expires_on":
        try:
            date.fromisoformat(value)
        except ValueError:
            return None
    return value


def _dmy(iso: str | None) -> str | None:
    return None if iso is None else f"{date.fromisoformat(iso):%d/%m/%Y}"


def _reset_delivery(outputs: Mapping[str, str], *, other: bool = False) -> str:
    """Câu kênh nhận mật khẩu tạm — chỉ từ `outputs` đã qua mẫu (`sent_to` chỉ số ĐÃ CHE, phút 1–60); KHÔNG bao giờ mật khẩu.
    sms: mock gửi mật khẩu tạm một lần tới số trong AD. email: chỉ nói điều hệ thống tài khoản xác nhận (mock không gửi gì
    thật ở kênh này). `other` (lô N, N10): tài khoản của người khác → câu đổi mật khẩu (SMS, email, mặc định) nói về người dùng
    tài khoản đó; ca của mình giữ chữ cũ."""
    via = _out(outputs, "delivered_via")
    if via == "sms":
        to = _out(outputs, "sent_to")
        minutes = _out(outputs, "expires_in_minutes")
        return (f"Mật khẩu tạm đã gửi qua SMS tới {f'số {to}' if to else 'số điện thoại đã đăng ký'}"
                f"{f', hiệu lực {minutes} phút' if minutes else ''}, chỉ dùng một lần; "
                f"{RESET_SMS_TAIL_OTHER if other else RESET_SMS_TAIL}")  # fmt: skip
    if via == "email":
        tail = RESET_SMS_TAIL_OTHER if other else "bạn cần đổi mật khẩu ở lần đăng nhập tới."
        return f"Hệ thống tài khoản xác nhận mật khẩu tạm được gửi qua email; {tail}"
    return RESET_DEFAULT_OTHER if other else "Bạn cần đổi mật khẩu ở lần đăng nhập tới."


def _perm_list(rows: Sequence[PermRow], *, expired: bool) -> str:
    return "; ".join(
        f"{path} ({level}, {f'{'đã hết hạn' if expired else 'hết hạn'} {day:%d/%m/%Y}' if day is not None else 'không thời hạn'})"
        for path, level, day in rows
    )


def permissions_text(who: str, rows: Sequence[PermRow], today: date | None) -> str:
    """Kiểm thử 17/11: quyền đã quá ngày hết hạn KHÔNG nằm trong "hiện có" — tách câu riêng "đã hết hạn" (ngày hôm nay theo giờ làm
    việc, B17 truyền vào; None = không biết hôm nay → giữ dáng cũ)."""
    shown = [r for r in rows if RESOURCE_PATH.fullmatch(r[0]) and r[1] in PERMISSION_LEVELS][:MAX_PERMISSION_ROWS]
    old = [r for r in shown if today is not None and r[2] is not None and r[2] < today]
    current = [r for r in shown if r not in old]
    none = "chưa thấy quyền nào còn hiệu lực" if old else "chưa thấy quyền nào"
    text = f"Quyền truy cập hiện có của {who}: {_perm_list(current, expired=False) or none}."
    return f"{text} Quyền đã hết hạn: {_perm_list(old, expired=True)}." if old else text


def _new_action_text(
    action: Action, outputs: Mapping[str, str], requester_id: str, rows: Sequence[PermRow] | None, today: date | None = None
) -> str:
    """6 mẫu T24 (bảng 7.3) — chỉ enum, định danh qua mẫu, ngày; thiếu giá trị → bỏ cụm."""
    p = action.params
    who = person_phrase(action.requested_for, requester_id)
    _, confirm_login, confirm_open, confirm_view = _confirm_texts(action, requester_id)
    kind = ACCOUNT_TYPE_TEXT.get(str(p.get("account_type")))
    account = f"tài khoản {kind} của {who}" if kind else f"tài khoản của {who}"
    path_raw = str(p.get("resource_path", ""))
    folder = f"thư mục {path_raw}" if RESOURCE_PATH.fullmatch(path_raw) else "thư mục được yêu cầu"
    until = _dmy(_out(outputs, "expires_on"))
    if action.type == "reset_password":
        return f"Đã đặt lại mật khẩu {account}. {_reset_delivery(outputs, other=action.requested_for != requester_id)} {confirm_login}"
    if action.type == "unlock_account":
        return f"Đã mở khoá {account}. {confirm_login}"
    if action.type == "install_software":
        # Q-T24-7: tên đã chuẩn hoá của Action, KHÔNG lấy tên hệ thống ngoài trả về; hiển thị qua bảng hằng (chấm thử 11/11)
        software = software_label(str(p.get("software_name", "")))
        version = _out(outputs, "version")
        device_id = str(p.get("device_id", ""))
        device = f"máy {device_id}" if DEVICE_ID.fullmatch(device_id) else "máy của bạn"
        return f"Đã cài {software}{f' phiên bản {version}' if version else ''} lên {device}. {confirm_open}"
    if action.type == "view_permissions":
        if rows is None:
            return (f"Mình chưa đọc được danh sách quyền truy cập của {who}. "
                    "Bạn liên hệ IT để kiểm lại rồi xác nhận giúp mình nhé.")  # fmt: skip
        return f"{permissions_text(who, rows, today)} {confirm_view}"
    if action.type == "grant_permission":
        level = _out(outputs, "level")
        level = PERMISSION_LEVEL_TEXT.get(level or "", level)
        return (f"Đã cấp quyền {f'{level} ' if level else ''}{folder} cho {who}"
                f"{f', hiệu lực tới {until}' if until else ''}. {confirm_open}")  # fmt: skip
    if action.type == "extend_permission":
        return f"Đã gia hạn quyền {folder} của {who}{f' tới {until}' if until else ''}. {confirm_open}"
    raise ValueError(f"không có mẫu tin kết quả cho {action.type!r}")


def result_text(
    action: Action, outputs: Mapping[str, str], facts: Mapping[str, FactValue], *, requester_id: str,
    rows: Sequence[PermRow] | None = (), today: date | None = None,
) -> str:  # fmt: skip
    """Tin kết quả B18 theo MẪU (P6; T24 P4 bảng 7.3). `rows` chỉ dùng cho `view_permissions` (None = chưa đọc được); `today` (ngày
    theo giờ làm việc) tách quyền đã hết hạn khỏi "hiện có"."""
    action_type = action.type
    device_id = str(action.params.get("device_id", ""))
    device = f"máy {device_id}" if DEVICE_ID.fullmatch(device_id) else "máy của bạn"
    confirm = _confirm_texts(action, requester_id)[0]
    if action_type == "renew_vpn_cert":
        return f"Đã gia hạn chứng chỉ VPN cho {device}{_until(outputs)}. {confirm}"
    if action_type == "reissue_vpn_access":
        return f"Đã cấp lại quyền truy cập VPN cho {device}{_until(outputs)}. {confirm}"
    if action_type == "check_vpn_status":
        status = facts.get("cert_status")
        cert = CERT_STATUS_TEXT.get(status, "chưa rõ") if isinstance(status, str) else "chưa rõ"
        days = facts.get("cert_days_to_expiry")
        if type(days) is int and status == "valid":
            cert += f", còn {days} ngày"
        elif type(days) is int and status == "expired":
            cert += f", quá hạn {-days} ngày"
        conn = facts.get("last_connection_ok")
        last = "thành công" if conn is True else "không thành công" if conn is False else "chưa có dữ liệu"
        hints = [VPN_STATUS_NEXT[status].format(device=device)] if isinstance(status, str) and status in VPN_STATUS_NEXT else []
        if facts.get("device_registered") is False:
            hints.append(VPN_STATUS_UNREGISTERED)
        nxt = "".join(f"{h} " for h in hints)
        return (f"Chứng chỉ VPN của {device}: {cert}. Lần kết nối gần nhất: {last}. {nxt}"
                "Bạn xem thông tin này đã đủ chưa rồi xác nhận giúp mình nhé.")  # fmt: skip
    return _new_action_text(action, outputs, requester_id, rows, today)


# Q2 M1 (ĐP 09/11): câu mở đầu của B10 khi người dùng BÁO LỖI VPN mà fact B6 cho thấy máy của họ đã đăng ký, chứng chỉ còn hạn
# (`b10_route.symptom_to_info`) — ghép bằng CODE từ fact (enum/bool/số) + mã máy qua `DEVICE_ID`, không LLM.
SYMPTOM_LAST_FAIL: Final = "Lần kết nối gần nhất không thành công."


def symptom_intro(device_id: str | None, facts: Mapping[str, FactValue]) -> str:
    """"Mình đã kiểm tra máy {id}: máy đã đăng ký, chứng chỉ VPN còn hạn {n} ngày." — chỉ nêu điều đã đọc được: còn hạn KHÔNG chứng minh
    lỗi không liên quan tới chứng chỉ (sai tên, chuỗi tin cậy, kho chứng chỉ…), nên không kết luận nguyên nhân. Mã sai mẫu/không có → "máy của bạn"; `cert_days_to_expiry` không phải số nguyên dương → bỏ vế "{n} ngày"; `last_connection_ok is False`
    → thêm `SYMPTOM_LAST_FAIL`."""
    device = f"máy {device_id}" if isinstance(device_id, str) and DEVICE_ID.fullmatch(device_id) else "máy của bạn"
    days = facts.get("cert_days_to_expiry")
    left = f"còn hạn {days} ngày" if type(days) is int and days > 0 else "còn hạn"
    text = f"Mình đã kiểm tra {device}: máy đã đăng ký, chứng chỉ VPN {left}."
    return f"{text} {SYMPTOM_LAST_FAIL}" if facts.get("last_connection_ok") is False else text


def device_not_found_question(device_id: str) -> str:
    """Q2 M4 (ĐP 09/11): câu hỏi CỐ ĐỊNH của B11 khi máy người dùng nêu không có trong danh mục (`check_device_registered` 404) —
    không LLM; mã chỉ in khi khớp `DEVICE_ID`."""
    device = f"máy {device_id}" if DEVICE_ID.fullmatch(device_id) else "máy này"
    return (f"Mình không tìm thấy {device} trong danh mục. Bạn xem mã máy dán ở thân máy (dạng LAP-0342) rồi gửi lại "
            "giúp mình.")  # fmt: skip


def not_locked_question(account_type: str | None) -> str:
    """D-81 (chấm thử 11/11, T4): người dùng xin mở khoá tài khoản CỦA CHÍNH MÌNH mà tool báo tài khoản KHÔNG bị khoá → B11 hỏi câu CỐ
    ĐỊNH này thay vì dựng hành động (trước: B14 → phiếu duyệt → người duyệt duyệt → thực thi lỗi E6). Loại tài khoản qua
    `ACCOUNT_TYPE_TEXT` (giá trị lạ → bỏ cụm). Không LLM."""
    kind = ACCOUNT_TYPE_TEXT.get(account_type or "")
    account = f"tài khoản {kind} của bạn" if kind else "tài khoản của bạn"
    return (f"Mình đã kiểm tra: {account} hiện không bị khoá nên không cần mở khoá. Nếu bạn quên mật khẩu, mình có thể đặt lại "
            "mật khẩu giúp bạn. Bạn cần mình đặt lại mật khẩu, hay đang gặp lỗi khác?")  # fmt: skip


def result_msg(text: str, ref: str | None) -> Msg:
    return {"role": "assistant", "kind": "result", "text": text, "ref": ref, "needs": "confirm"}


# Mẫu lý do chọn nhanh khi từ chối (B15-B16 §4, P10 3.2 [Chốt 16.2]; PLAN-3e Q-3e-13) — ô này KHÔNG qua privacy guard nên chỉ nhận
# mã cố định. Route duyệt (`api/approvals.py`) và nhãn tin từ chối dùng CHUNG định nghĩa này.
type ReasonCode = Literal[
    "missing_info", "not_authorized", "policy_violation", "duplicate", "wrong_device", "security_concern", "other",
]  # fmt: skip
REASON_LABELS: Final[Mapping[str, str]] = {
    "missing_info": "thiếu thông tin", "not_authorized": "không đủ thẩm quyền", "policy_violation": "trái chính sách",
    "duplicate": "yêu cầu trùng lặp", "wrong_device": "sai máy", "security_concern": "lo ngại về bảo mật", "other": "lý do khác",
}  # fmt: skip
NO_REASON: Final = "không nêu"
# Nhãn hành động — mọi `action_type` của `config/action_metadata.yaml` phải có (test d4).
ACTION_LABELS: Final[Mapping[str, str]] = {
    "renew_vpn_cert": "gia hạn chứng chỉ VPN",
    "reissue_vpn_access": "cấp lại quyền truy cập VPN",
    "check_vpn_status": "kiểm tra trạng thái VPN",
    # Phase 5 T22a (phase5 4.7b, test d4): nhãn cho 6 hành động khai báo (chưa bật). T20a P11: cụm đích theo `target_phrase`.
    "reset_password": "đặt lại mật khẩu",
    "unlock_account": "mở khoá tài khoản",
    "install_software": "cài đặt phần mềm",
    "view_permissions": "xem quyền truy cập",
    "grant_permission": "cấp quyền truy cập",
    "extend_permission": "gia hạn quyền truy cập",
}


def action_on(label: str, phrase: str) -> str:
    """Chấm thử 11/11 (T4): "mở khoá tài khoản" + "tài khoản của bạn" từng ra "mở khoá tài khoản cho tài khoản của bạn". Nhãn kết thúc
    bằng "tài khoản" mà cụm đích bắt đầu bằng "tài khoản" → ghép thẳng ("mở khoá tài khoản của bạn"); còn lại "<nhãn> cho <đích>"."""
    if label.endswith(" tài khoản") and phrase.startswith("tài khoản"):
        return f"{label.removesuffix(' tài khoản')} {phrase}"
    return f"{label} cho {phrase}"


def target_phrase(action: Action, requester_id: str) -> str:
    """T20a P11: cụm chỉ đích của hành động cho tin từ chối, theo tiền tố `action.target`. `device:<id>` → "máy <id>" (sai mẫu →
    "máy của bạn" — giữ chữ VPN cũ); `user:<id>` → "tài khoản của bạn" (id == người gửi) / "tài khoản <id>" (sai mẫu → "tài khoản
    được yêu cầu"); `folder:<path>` → "thư mục <path>" (sai mẫu → "thư mục được yêu cầu"); tiền tố lạ → "" (câu chung)."""
    kind, _, ident = action.target.partition(":")
    if kind == "device":
        return f"máy {ident}" if DEVICE_ID.fullmatch(ident) else "máy của bạn"
    if kind == "user":
        if not USER_ID.fullmatch(ident):
            return "tài khoản được yêu cầu"
        return "tài khoản của bạn" if ident == requester_id else f"tài khoản {ident}"
    if kind == "folder":
        return f"thư mục {ident}" if RESOURCE_PATH.fullmatch(ident) else "thư mục được yêu cầu"
    return ""


def rejection_text(action_type: str, target_phrase: str, reason_code: str | None, note: str | None) -> str:
    """Tin từ chối theo mẫu (P1). `target_phrase` = `target_phrase(action, requester_id)` (T20a P11); rỗng hoặc hành động không
    nhãn → câu chung. `note` None = không kèm câu ghi chú (output guard chặn). `note` phải là bản ĐÃ CHE."""
    label = ACTION_LABELS.get(action_type)
    if label is None or not target_phrase:
        head = "Yêu cầu của bạn chưa được duyệt."
    else:
        head = f"Yêu cầu {action_on(label, target_phrase)} chưa được duyệt."
    reason = REASON_LABELS.get(reason_code, NO_REASON) if reason_code is not None else NO_REASON
    text = f"{head} Lý do: {reason}."
    return text if note is None else f"{text} Ghi chú của người duyệt: {note}"


def policy_denied_text(action_type: str, target_phrase: str, reason: str | None) -> str:
    """Tin khi LUẬT cấm (D-104 R3A, B12): không người nào từ chối, không chuyển kỹ thuật viên — nói đúng như vậy. Theo MẪU, không LLM;
    `reason` = nhãn cố định `escalation_templates.user_reason_rules` theo mã luật (None → bỏ vế lý do). Hành động không nhãn hoặc đích
    rỗng → câu chung."""
    label = ACTION_LABELS.get(action_type)
    what = f"yêu cầu {action_on(label, target_phrase)}" if label is not None and target_phrase else "yêu cầu này"
    why = f" Lý do chính: {reason}." if reason else ""
    return f"Theo quy định của công ty, {what} không được phép thực hiện.{why} Mình chưa thực hiện thao tác nào và đã đóng yêu cầu."


def rejection_msg(text: str, ref: str | None) -> Msg:
    return {"role": "assistant", "kind": "rejection", "text": text, "ref": ref, "needs": "none"}


def duplicate_msg(text: str, ref: str | None) -> Msg:
    """M1 — tin báo trùng yêu cầu của B3 (mẫu cố định, không LLM). Không phải `NOTICE_KINDS`: B3 chỉ chạy ở ticket lá, không phải con."""
    return {"role": "assistant", "kind": "duplicate", "text": text, "ref": ref, "needs": "none"}


# ---- Tin tổng hợp của ticket cha (Phase 5 T20b P8, P9 — phase5 5.2.5, 5.2.6; D-31) ----------------------------------------------
# Thuần, theo mẫu, KHÔNG LLM (chốt 10/10 (a)). Tiêu đề ý: `ACTION_LABELS[seed.slots.action]` nếu có, không thì nhãn loại yêu cầu theo
# `seed.intent`; ý E1 (không có `intent`) → `OTHER_LABEL`. Chữ cái đầu viết hoa ("Đặt lại mật khẩu").
INTENT_LABELS: Final[Mapping[str, str]] = {
    "account": "Tài khoản", "vpn": "VPN", "software": "Phần mềm", "access": "Quyền truy cập",
}  # fmt: skip
OTHER_LABEL: Final = "Yêu cầu khác"
# `items[].kind` FE nhận (5.2.6): notice `answer` (B10) hiển thị như `result`.
DIGEST_ITEM_KINDS: Final = ("result", "question", "rejection", "escalation")
CONFIRMED_TEXT: Final = "Đã ổn"
UNRESOLVED_TEXT: Final = "Chưa ổn"
# Q2 M2 (ĐP 09/11): câu kết CỐ ĐỊNH của câu trả lời B10 có bước — sau các bước, trước mục nguồn (`answer.render_answer`). Nhãn nút
# = nhãn FE (`ChatPage.tsx`); "Chưa ổn" ở `confirm_wait` → E8 (chuyển kỹ thuật viên kèm bàn giao).
ANSWER_CLOSING: Final = (
    f'Bạn thử lần lượt rồi báo mình nhé: chọn "{CONFIRMED_TEXT}" nếu đã được, "{UNRESOLVED_TEXT}" nếu vẫn lỗi để mình chuyển '
    "kỹ thuật viên kèm thông tin đã kiểm tra."
)


@dataclass(frozen=True)
class Digest:
    """Tin `digest` của một vòng + id các notice vừa gom (cha đánh dấu `delivered_round` CÙNG transaction với `notify_user`)."""

    msg: Msg
    notice_ids: tuple[int, ...]


def child_title(seed: Mapping[str, Any]) -> str:
    """Tiêu đề khối của một ý (P9) từ seed của con (bảng 5.2.3) — không bao giờ do LLM đặt."""
    action = (seed.get("slots") or {}).get("action")
    label = ACTION_LABELS.get(action) if isinstance(action, str) else None
    if label is None:
        intent = seed.get("intent")
        label = INTENT_LABELS.get(intent, OTHER_LABEL) if isinstance(intent, str) else OTHER_LABEL
    return label[:1].upper() + label[1:]


# Notice của con không có cột `origin`: hai tin dừng do người gửi là HẰNG do code ghi ở B12 → so nguyên văn để phân biệt với luật cấm.
_REQUESTER_STOP_ORIGIN: Final[Mapping[str, str]] = {
    CONSENT_CANCELLED_TEXT: "requester_cancelled", CONSENT_EXPIRED_TEXT: "requester_expired",
}


def _stop_origin(kind: str, step: str, body: str) -> dict[str, str]:
    origin = _REQUESTER_STOP_ORIGIN.get(body) if (kind, step) == ("rejection", "B12") else None
    return {} if origin is None else {"origin": origin}


def compose_digest(view: Sequence[ChildView], seeds: Mapping[str, Mapping[str, Any]], *, round_no: int) -> Digest:
    """Tin tổng hợp vòng `round_no` (P9, 5.2.6): `{role:"assistant", kind:"digest", round, text, items:[{child_id, index, title,
    kind, text, needs, step}]}` — `step` = `source_step` của notice (Q6 c2: FE gắn nhãn "Chờ IT duyệt" cho khối `result` của B15 — tin
    "chờ duyệt" — mà không đổi `kind`, không migration). Mỗi notice chưa gửi một item, theo `index` rồi thứ tự tạo; con không có notice mới → không lặp lại.
    `text` = các khối "Ý {index} – {title}: {body}" nối xuống dòng, + câu tổng kết (bảng 5.2.5) khi MỌI con đã kết thúc (vòng cuối không
    còn notice nào → chỉ câu tổng kết). Không chữ nào ngoài `body` notice + mẫu + số. Khối dừng do NGƯỜI GỬI (hủy / hết hạn xác nhận) có
    thêm `origin` = `requester_cancelled` | `requester_expired`; khối khác không có khoá này."""
    items: list[dict[str, Any]] = []
    ids: list[int] = []
    for child in sorted(view, key=lambda c: c.index):
        title = child_title(seeds.get(child.child_id) or {})
        for n in sorted(child.pending, key=lambda n: (n.created_at, n.notice_id)):
            items.append({
                "child_id": child.child_id, "index": child.index, "title": title,
                "kind": "result" if n.kind == "answer" else n.kind, "text": n.body, "needs": n.needs, "step": n.source_step,
                **_stop_origin(n.kind, n.source_step, n.body),
            })  # fmt: skip
            ids.append(n.notice_id)
    lines = [f"Ý {it['index']} – {it['title']}: {it['text']}" for it in items]
    if all(c.final_state is not None for c in view):
        lines.append(summary_text(view))
    msg = {"role": "assistant", "kind": "digest", "round": round_no, "text": "\n".join(lines), "items": items}
    return Digest(msg, tuple(ids))


def reply_text(items: Sequence[tuple[int, Mapping[str, Any]]]) -> str:
    """Tin người dùng ghép của `/reply` (P8, chốt (d)) — `(index, mục ĐÃ CHE của body)` theo thứ tự `index`: `{"answer": s}` →
    "Ý i: s"; `{"confirmed": True}` → "Ý i: Đã ổn"; `{"confirmed": False, "note": g}` → "Ý i: Chưa ổn — g" (ghi chú rỗng/None →
    "Ý i: Chưa ổn"). Nối bằng " · "."""
    parts = []
    for index, item in sorted(items, key=lambda x: x[0]):
        if "answer" in item:
            parts.append(f"Ý {index}: {item['answer']}")
        elif item.get("confirmed"):
            parts.append(f"Ý {index}: {CONFIRMED_TEXT}")
        else:
            note = str(item.get("note") or "").strip()
            parts.append(f"Ý {index}: {UNRESOLVED_TEXT} — {note}" if note else f"Ý {index}: {UNRESOLVED_TEXT}")
    return " · ".join(parts)


# ---- Q3 M4 (ĐP 09/11): tin cho người dùng khi yêu cầu chờ duyệt (B15) ---------------------------------------------------------------
# Theo MẪU, không LLM: nhãn hành động (`ACTION_LABELS`) + cụm đích (`target_phrase` — định danh đã qua regex); KHÔNG nêu người duyệt.
# `kind` riêng (FE hiển thị như tin thường — kind lạ không lỗi, không nút); needs `none`. Ticket con: notice (`notify/child.py`, bước B15).
# Q6 c3 (D-77 (e)): KHÔNG hứa "ngay" — nhiều ý mà cha đang chờ người dùng trả lời ý khác thì kết quả duyệt đi vòng sau lần trả lời kế tiếp.
APPROVAL_PENDING_KIND: Final = "approval_pending"
APPROVAL_PENDING_TAIL: Final = (
    "cần được duyệt theo quy định của công ty. Mình đã gửi phiếu duyệt; có kết quả mình báo bạn tại đây."
)


# D-100 (kiểm thử 17/11, nối D-98): luật "cần duyệt" khớp CHẶT NHẤT → lý do cho người gửi, theo MẪU (mã luật trong code, không chữ LLM,
# không chép mô tả luật nguyên văn — mô tả viết cho IT). Luật không khai (hoặc HITL do AI đánh giá, không luật) → câu cũ, không nêu lý do.
APPROVAL_REASONS: Final[Mapping[str, str]] = {
    "R03": "đây là thao tác trên tài khoản dịch vụ",
    "R04": "đây là thao tác trên tài khoản quản trị",
    "R05": "tài khoản liên quan thuộc người đã nghỉ việc",
    "R07": "thư mục chứa dữ liệu nhạy cảm",
    "R08": "đây là quyền quản trị (toàn quyền) thư mục",
    "R09": "thư mục thuộc phòng ban khác",
    "R13": "phần mềm nằm ngoài danh mục của công ty",
    "R14": "phần mềm có phí bản quyền",
    "R15": "phần mềm cần quyền quản trị máy",
    "R17": "thiết bị chưa đăng ký",
    "R18": "yêu cầu gửi ngoài giờ hành chính",
    "R19": "bạn đang trong thời gian thử việc",
    "R22": "máy cần cài chưa đăng ký",
    "R23": "phần mềm thuộc danh mục phải duyệt",
    "R24": "đây là yêu cầu cấp quyền mới vào thư mục phòng ban của bạn",
}  # fmt: skip
APPROVAL_PENDING_REASON_TAIL: Final = (
    "cần được duyệt theo quy định của công ty vì {reason}. Mình đã gửi phiếu duyệt; có kết quả mình báo bạn tại đây."
)


def approval_pending_text(
    action_type: str, target_phrase: str, rule_id: str | None = None, factor_labels: Sequence[str] = ()
) -> str:
    """Hành động không nhãn hoặc đích rỗng → câu chung "Yêu cầu của bạn …" (không bịa). Luật cần duyệt có trong `APPROVAL_REASONS` →
    nêu lý do (D-100). Phiếu do đánh giá rủi ro (không luật) → nhãn CỐ ĐỊNH của các yếu tố B14 (`factor_labels`, kiểm thử 18/11)."""
    label = ACTION_LABELS.get(action_type)
    head = f"Yêu cầu {action_on(label, target_phrase)}" if label is not None and target_phrase else "Yêu cầu của bạn"
    reason = APPROVAL_REASONS.get(rule_id or "") or "; ".join(factor_labels)
    return f"{head} {APPROVAL_PENDING_REASON_TAIL.format(reason=reason) if reason else APPROVAL_PENDING_TAIL}"


def factor_reason_labels(codes: Iterable[object], labels: Mapping[Any, str], limit: int) -> list[str]:
    """Nhãn cố định (`escalation_templates.user_reason_factors`) của các mã yếu tố B14, không trùng, tối đa `limit`; mã không khai bỏ qua
    (không chép chữ tự do nào). Dùng chung cho vế "Lý do chính" của E5 (B20) và lý do phiếu chờ duyệt (B15)."""
    out: list[str] = []
    for code in codes:
        text = labels.get(str(code))
        if text and text not in out:
            out.append(text)
    return out[:limit]


def approval_pending_msg(text: str, ref: str | None) -> Msg:
    return {"role": "assistant", "kind": APPROVAL_PENDING_KIND, "text": text, "ref": ref, "needs": "none"}


# ---- Q3 M6 (ĐP 09/11): cài phần mềm mà máy ĐÃ có sẵn — không nói "Đã cài" -------------------------------------------------------------
# B18 dùng mẫu này thay `result_text` khi `install_software` và `outputs["already_installed"] == "true"` (executor chỉ ghi khi tool trả True).
# Tên phần mềm/máy qua mẫu như `result_text`; phiên bản qua `EXEC_OUTPUT_PATTERNS` — thiếu thì bỏ cụm "(phiên bản …)".


def already_installed_text(action: Action, outputs: Mapping[str, str]) -> str:
    p = action.params
    software = software_label(str(p.get("software_name", "")))
    device_id = str(p.get("device_id", ""))
    device = f"máy {device_id}" if DEVICE_ID.fullmatch(device_id) else "máy của bạn"
    version = _out(outputs, "version")
    head = f"{software} đã có sẵn trên {device}{f' (phiên bản {version})' if version else ''}, mình không cài lại."
    head = head[:1].upper() + head[1:] if software == "phần mềm" else head
    return f'{head} Nếu {software} không mở được, bạn chọn "{UNRESOLVED_TEXT}" để mình chuyển kỹ thuật viên.'


def is_already_installed(action: Action, outputs: Mapping[str, str]) -> bool:
    return action.type == "install_software" and _out(outputs, "already_installed") == "true"
