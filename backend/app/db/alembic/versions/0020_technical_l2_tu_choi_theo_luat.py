"""CHECK nhan them quyet dinh technical_l2 va close_reason rejected_by_policy

D-104 D01, D04 (25/12/2026 — CHỈ nhánh `m5-rework-20261224`, chờ nhóm rà soát; `docs/spec/build/M5-rework-R0-20261225.md`, R3A). Chỉ nới
CHECK, không sửa dữ liệu cũ (dòng E5 `policy_deny` cũ giữ nguyên):

- `policy_rules.rule_type`, `audit_logs.policy_decision`: thêm `technical_l2` — luật giao L2 điều tra kỹ thuật, tách khỏi `deny`.
- `tickets.close_reason`, `audit_logs.close_reason`: thêm `rejected_by_policy` — luật cấm, ticket kết thúc `S_REJECTED` (không người nào từ
  chối nên không dùng `rejected_by_approver`).

Downgrade dừng nếu đã có dòng dùng giá trị mới: `audit_logs` chỉ ghi thêm (trigger chặn DELETE) nên không xoá được để siết CHECK lại.
Danh sách giá trị viết tĩnh — migration không được đổi theo models.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_DECISIONS = ("allow", "approval_required", "deny")
NEW_DECISIONS = ("technical_l2",)
OLD_CLOSE_REASONS = (
    "resolved_user_confirmed", "resolved_auto_timeout_48h", "resolved_after_escalation", "resolved_after_deny_review",
    "rejected_by_approver", "blocked_invalid_credentials", "blocked_repeated_auth_failure", "blocked_injection_detected",
)  # fmt: skip
NEW_CLOSE_REASONS = ("rejected_by_policy",)

# (bảng, cột, giá trị cũ, giá trị mới) — tên CHECK = `ck_<bảng>_<cột>`
CHANGES: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("policy_rules", "rule_type", OLD_DECISIONS, NEW_DECISIONS),
    ("audit_logs", "policy_decision", OLD_DECISIONS, NEW_DECISIONS),
    ("tickets", "close_reason", OLD_CLOSE_REASONS, NEW_CLOSE_REASONS),
    ("audit_logs", "close_reason", OLD_CLOSE_REASONS, NEW_CLOSE_REASONS),
)


def _quoted(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _replace_check(table: str, column: str, values: Sequence[str]) -> None:
    name = op.f(f"ck_{table}_{column}")
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, f"{column} IN ({_quoted(values)})")


def upgrade() -> None:
    for table, column, old, new in CHANGES:
        _replace_check(table, column, (*old, *new))


def downgrade() -> None:
    bind = op.get_bind()
    for table, column, _, new in CHANGES:
        count: int = bind.execute(sa.text(f"SELECT count(*) FROM {table} WHERE {column} IN ({_quoted(new)})")).scalar_one()
        if count:
            raise RuntimeError(
                f"Không hạ được migration 0020: {table} đã có {count} dòng {column} {'/'.join(new)}. "
                "audit_logs chỉ ghi thêm nên không xoá được — giữ DB ở 0020, hoặc dựng lại DB trống."
            )
    for table, column, old, _ in CHANGES:
        _replace_check(table, column, old)
