"""ho so cho L1 xac minh du kien: bang thu 27 risk_reviews

D-104 (25/12/2026 — CHỈ nhánh `m5-rework-20261224`, chờ nhóm rà soát; `docs/spec/build/M5-rework-R0-20261225.md`, R2). Chỉ thêm, không sửa
dữ liệu cũ:

- Bảng `risk_reviews`: hồ sơ L1 xác minh dữ kiện nào thuộc tài nguyên nào. KHÔNG phải phiếu duyệt — không có cột quyết định duyệt.
  `ux_risk_reviews_one_active`: mỗi ticket tối đa một hồ sơ đang mở. `dossier`, `bindings` chỉ chứa mã mục, nguồn, tên tài nguyên.
- `app_rw` = SELECT, INSERT, UPDATE (không DELETE: giữ lịch sử xác minh) + sequence. Không cấp `app_monitor`, không trigger.
- Nới CHECK `side_effects.kind` thêm `risk_review_create` (khuôn 0007): mở hồ sơ qua `effects.once`, chạy lại node không mở hai hồ sơ.

Downgrade dừng nếu đã có hồ sơ hoặc dòng `risk_review_create`: xoá đi là mất lịch sử xác minh và mất chống lặp.
Danh sách giá trị viết tĩnh — migration không được đổi theo models.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REVIEWS = "risk_reviews"
REVIEWS_SEQUENCE = "risk_reviews_review_id_seq"
RW_TABLES = (REVIEWS,)  # quyền app_rw ngoài danh sách của 0001/0010/0012/0013/0014 (test_db_models gộp các danh sách)
RW_PRIVILEGES = "SELECT, INSERT, UPDATE"

EFFECTS = "side_effects"
KIND_CHECK = "ck_side_effects_kind"
OLD_KINDS = (
    "notify_user", "notify_approver", "deadline_set", "approval_create", "child_create", "child_submit",
    "escalation_create", "child_event", "security_event",
)  # fmt: skip
NEW_KINDS = ("risk_review_create",)

ACTIVE = "status IN ('open', 'claimed')"
CHECKS: tuple[tuple[str, str], ...] = (
    ("ck_risk_reviews_status", "status IN ('open', 'claimed', 'verified')"),
    (
        "ck_risk_reviews_reason",
        (
            "reason IN ('POLICY_GAP', 'MISSING_CONTEXT', 'INVALID_DATA', 'STALE', 'INCOMPLETE', 'UNVERIFIED', 'SPLIT', "
            "'PENDING_CONFIRMATION')"
        ),
    ),
    ("ck_risk_reviews_suggested_route", "suggested_route IN ('APPROVAL', 'ESCALATE_L2')"),
    ("ck_risk_reviews_versions", "version >= 1 AND dossier_version >= 1"),
    ("ck_risk_reviews_calls", "calls BETWEEN 0 AND 10"),
    (
        "ck_risk_reviews_votes",
        (
            "(votes_approval IS NULL AND votes_escalate_l2 IS NULL AND suggested_route IS NULL) "
            "OR (votes_approval IS NOT NULL AND votes_escalate_l2 IS NOT NULL "
            "AND votes_approval >= 0 AND votes_escalate_l2 >= 0 AND votes_approval + votes_escalate_l2 = 5)"
        ),
    ),
    ("ck_risk_reviews_claimed_pair", "(claimed_by IS NULL) = (claimed_at IS NULL)"),
    ("ck_risk_reviews_claimed_iff_not_open", "(status = 'open') = (claimed_by IS NULL)"),
    (
        "ck_risk_reviews_verified_complete",
        "(status = 'verified') = (verified_by IS NOT NULL AND verified_at IS NOT NULL AND bindings IS NOT NULL)",
    ),
)


def _replace_kind_check(values: Sequence[str]) -> None:
    op.drop_constraint(op.f(KIND_CHECK), EFFECTS, type_="check")
    op.create_check_constraint(op.f(KIND_CHECK), EFFECTS, "kind IN (" + ", ".join(f"'{v}'" for v in values) + ")")


def upgrade() -> None:
    op.create_table(
        REVIEWS,
        sa.Column("review_id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("ticket_id", sa.String(length=64), nullable=False),
        sa.Column("requested_for", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'open'"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("dossier_version", sa.Integer(), nullable=False),
        sa.Column("dossier_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("dossier", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("policy_version", sa.String(length=16), nullable=True),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("calls", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("votes_approval", sa.Integer(), nullable=True),
        sa.Column("votes_escalate_l2", sa.Integer(), nullable=True),
        sa.Column("suggested_route", sa.String(length=16), nullable=True),
        sa.Column("no_assignee", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("overdue_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claimed_by", sa.String(length=64), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by", sa.String(length=64), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("bindings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        *(sa.CheckConstraint(rule, name=op.f(name)) for name, rule in CHECKS),
        sa.ForeignKeyConstraint(["ticket_id"], ["tickets.ticket_id"], name=op.f("fk_risk_reviews_ticket_id_tickets")),
        sa.ForeignKeyConstraint(["claimed_by"], ["users.user_id"], name=op.f("fk_risk_reviews_claimed_by_users")),
        sa.ForeignKeyConstraint(["verified_by"], ["users.user_id"], name=op.f("fk_risk_reviews_verified_by_users")),
        sa.PrimaryKeyConstraint("review_id", name=op.f("pk_risk_reviews")),
    )
    op.create_index("ux_risk_reviews_one_active", REVIEWS, ["ticket_id"], unique=True, postgresql_where=sa.text(ACTIVE))
    op.create_index("ux_risk_reviews_ticket_dossier", REVIEWS, ["ticket_id", "dossier_version"], unique=True)
    op.create_index("ix_risk_reviews_active_deadline", REVIEWS, ["deadline"], postgresql_where=sa.text(ACTIVE))
    op.execute(f"GRANT {RW_PRIVILEGES} ON {REVIEWS} TO app_rw")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {REVIEWS_SEQUENCE} TO app_rw")
    _replace_kind_check((*OLD_KINDS, *NEW_KINDS))


def downgrade() -> None:
    bind = op.get_bind()
    kinds = ", ".join(f"'{v}'" for v in NEW_KINDS)
    effects: int = bind.execute(sa.text(f"SELECT count(*) FROM {EFFECTS} WHERE kind IN ({kinds})")).scalar_one()
    reviews: int = bind.execute(sa.text(f"SELECT count(*) FROM {REVIEWS}")).scalar_one()
    if effects or reviews:
        raise RuntimeError(
            f"Không hạ được migration 0019: đã có {reviews} hồ sơ {REVIEWS} và {effects} dòng {EFFECTS} {'/'.join(NEW_KINDS)}. "
            "Xoá đi là mất lịch sử xác minh — giữ DB ở 0019, hoặc dựng lại DB trống."
        )
    _replace_kind_check(OLD_KINDS)
    op.drop_table(REVIEWS)  # chỉ mục, sequence, GRANT mất theo bảng
