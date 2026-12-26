"""L2 đóng ca escalate (B20 mục 4.3) — luật thuần, MỘT nguồn cho `auth.authz`, `db/escalations` và route `/close`.

- 3 kết quả đóng: `completed`, `confirmed_denial`, `reopened_as_new` (= `db.models.CLOSE_RESULTS`, CHECK của `escalations.close_result`).
- `completed` bị cấm cho ca deny (`is_deny_case`) và cho E5/E6 (B20:303, Q2 `decisions.md`): L2 không hoàn tất hành động bị chặn / hết hạn
  duyệt. NGOẠI LỆ DUY NHẤT (D-104 D04, M5 rework R3A): E5 `technical_l2` — luật giao L2 điều tra kỹ thuật, không hành động nào bị cấm. Cần
  ĐỦ ba điều: mã E5, lý do `technical_l2`, `is_deny_case` sai. Dòng E5 cũ (luật cấm, `is_deny_case` đúng) vẫn không đóng `completed` được.
- `close_reason` của ticket (bảng B20:297–301): `completed` → `resolved_after_escalation`; `confirmed_denial`, `reopened_as_new` → theo loại ca:
  ca deny → `resolved_after_deny_review`, còn lại → `resolved_after_escalation`.
"""

from typing import Final, Literal, get_args

from app.domain.exit_codes import CloseReason, ExitCode

type CloseResult = Literal["completed", "confirmed_denial", "reopened_as_new"]
CLOSE_RESULT_VALUES: Final = get_args(CloseResult.__value__)
NO_COMPLETE_EXIT_CODES: Final = frozenset({ExitCode.E5.value, ExitCode.E6.value})
TECHNICAL_L2_REASON: Final = "technical_l2"  # ∈ REASON_DETAILS — B12 ghi khi luật `technical_l2` thắng


def is_technical_l2(exit_code: str, reason_detail: str | None) -> bool:
    return exit_code == ExitCode.E5.value and reason_detail == TECHNICAL_L2_REASON


def cannot_complete(result: str, *, exit_code: str, is_deny_case: bool, reason_detail: str | None = None) -> bool:
    if result != "completed":
        return False
    return is_deny_case or (exit_code in NO_COMPLETE_EXIT_CODES and not is_technical_l2(exit_code, reason_detail))


def close_reason_for(result: CloseResult, *, is_deny_case: bool) -> CloseReason:
    if result != "completed" and is_deny_case:
        return CloseReason.RESOLVED_AFTER_DENY_REVIEW
    return CloseReason.RESOLVED_AFTER_ESCALATION
