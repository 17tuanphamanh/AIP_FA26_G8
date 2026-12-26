"""models.py khớp app.domain và khớp phần grant của migration — không cần DB."""

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest
from app.db.models import Base
from app.domain.exit_codes import BlockReason, CloseReason, ExitCode
from app.domain.states import ALL_STATES
from sqlalchemy import BigInteger, CheckConstraint, DateTime, String, Table

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "app/db/alembic/versions/0001_init_22_bang_role_trigger.py"
)


MIGRATION_0010 = MIGRATION.parent / "0010_rate_limits.py"  # gói 2b (D-54 a) — bảng thứ 23 `rate_hits`
MIGRATION_0012 = MIGRATION.parent / "0012_email_outbox.py"  # notify-email — bảng thứ 24 `email_outbox` + `users.email`
MIGRATION_0013 = MIGRATION.parent / "0013_m5_strategy_runtime.py"  # D-67 — bảng thứ 25 `m5_strategy_changes` + 2 cột `tickets`
MIGRATION_0014 = MIGRATION.parent / "0014_ticket_hidden.py"  # P3 menu ⋯ "Xóa" — bảng thứ 26 `ticket_hidden`
MIGRATION_0019 = MIGRATION.parent / "0019_risk_reviews.py"  # D-104 R2 — bảng thứ 27 `risk_reviews` + `side_effects.kind`
MIGRATION_0020 = MIGRATION.parent / "0020_technical_l2_tu_choi_theo_luat.py"  # D-104 R3A — chỉ nới 4 CHECK, không bảng mới


def _migration(path: Path = MIGRATION) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"migration_{path.name[:4]}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check(table: str, column: str) -> str:
    t: Table = Base.metadata.tables[table]
    for c in t.constraints:
        if isinstance(c, CheckConstraint) and str(c.name).endswith(f"_{column}"):
            return str(c.sqltext)
    raise AssertionError(f"không có CHECK cho {table}.{column}")


def test_24_tables() -> None:
    """Gói 2b (PLAN-2B1 G8 #1, Q-2B1-6; đặc tả 4.8 "bảng thứ 23"): 22 bảng gốc + `rate_hits` (migration 0010). Notify-email: bảng thứ
    24 `email_outbox` (migration 0012). D-67: bảng thứ 25 `m5_strategy_changes` (migration 0013). P3 menu ⋯: bảng thứ 26
    `ticket_hidden` (migration 0014). D-104 R2: bảng thứ 27 `risk_reviews` (migration 0019) — giữ tên test."""
    assert len(Base.metadata.tables) == 27
    assert "risk_reviews" in Base.metadata.tables
    assert "ticket_hidden" in Base.metadata.tables
    assert "rate_hits" in Base.metadata.tables
    assert "email_outbox" in Base.metadata.tables
    assert "m5_strategy_changes" in Base.metadata.tables


@pytest.mark.parametrize("table", ["tickets", "audit_logs"])
def test_codes_come_from_domain(table: str) -> None:
    for code in ExitCode:
        assert f"'{code.value}'" in _check(table, "exit_code")
    for reason in CloseReason:
        assert f"'{reason.value}'" in _check(table, "close_reason")
    for block in BlockReason:
        assert f"'{block.value}'" in _check(table, "block_reason")
    assert _check(table, "final_state").count("'S_") == 4


def test_audit_status_columns_cover_14_states() -> None:
    for column in ("from_status", "to_status"):
        text = _check("audit_logs", column)
        assert text.count("'S_") == 14
        assert all(f"'{s}'" in text for s in ALL_STATES)


def test_no_password_column_anywhere() -> None:
    for table in Base.metadata.tables.values():
        assert not [c.name for c in table.columns if "password" in c.name], table.name


def test_tickets_store_redacted_request_only() -> None:
    cols = set(Base.metadata.tables["tickets"].columns.keys())
    assert "redacted_request" in cols and "raw_request" not in cols  # D-07 (A1)
    assert len(cols) == 23  # 20 cột nguồn + is_parent (A2) + D-67 `strategy`, `source` (migration 0013)


def test_migration_grants_cover_every_table() -> None:
    """Gói 2b (PLAN-2B1 G8 #2): quyền `app_rw` = CRUD + append-only của `0001` HỢP `RW_TABLES` của `0010` (`rate_hits`) HỢP
    `RW_TABLES` của `0012` (`email_outbox`, notify-email) HỢP `RW_TABLES` của `0013` (`m5_strategy_changes`, D-67) HỢP `RW_TABLES`
    của `0014` (`ticket_hidden`, P3 menu ⋯) HỢP `RW_TABLES` của `0019` (`risk_reviews`, D-104 R2 — không DELETE)."""
    m, m10, m12, m13 = _migration(), _migration(MIGRATION_0010), _migration(MIGRATION_0012), _migration(MIGRATION_0013)
    m14, m19 = _migration(MIGRATION_0014), _migration(MIGRATION_0019)
    assert tuple(m10.RW_TABLES) == ("rate_hits",)
    assert tuple(m12.RW_TABLES) == ("email_outbox",)
    assert tuple(m13.RW_TABLES) == ("m5_strategy_changes",)
    assert tuple(m14.RW_TABLES) == ("ticket_hidden",)
    assert tuple(m19.RW_TABLES) == ("risk_reviews",) and m19.RW_PRIVILEGES == "SELECT, INSERT, UPDATE"
    assert set(m.RW_CRUD_TABLES) | set(m.APPEND_ONLY) | set(m10.RW_TABLES) | set(m12.RW_TABLES) | set(m13.RW_TABLES) | set(
        m14.RW_TABLES
    ) | set(m19.RW_TABLES) == set(Base.metadata.tables)
    assert "risk_reviews" not in m.MONITOR_TABLES  # D-104 R2: không cấp app_monitor
    assert "ticket_hidden" not in m.MONITOR_TABLES  # tuỳ chọn hiển thị của từng người — không cấp app_monitor
    assert "m5_strategy_changes" not in m.MONITOR_TABLES  # D-67: không cấp app_monitor
    assert "email_outbox" not in m.MONITOR_TABLES  # body là nội dung tin: không cấp app_monitor
    assert not set(m.RW_CRUD_TABLES) & set(m.APPEND_ONLY)
    assert not (set(m.RW_CRUD_TABLES) | set(m.APPEND_ONLY)) & set(m10.RW_TABLES)  # rate_hits không phải bảng của 0001
    assert "rate_hits" not in m.MONITOR_TABLES  # 4.8: không cấp app_monitor
    assert set(m.MONITOR_TABLES) <= set(Base.metadata.tables)
    assert len(m.EXIT_CODE_PRIORITY) == len(ExitCode)


def test_kb_eval_statuses_match_migration_0006() -> None:
    from app.db.models import KB_EVAL_STATUSES

    assert KB_EVAL_STATUSES == ("evaluated", "unevaluated")
    assert _check("kb_versions", "eval_status") == "eval_status IN ('evaluated', 'unevaluated')"
    source = (MIGRATION.parent / "0006_kb_content_hash.py").read_text(encoding="utf-8")
    assert "\"eval_status IN ('evaluated', 'unevaluated')\"" in source


def test_side_effect_kinds_match_migration_0007() -> None:
    from app.db.models import SIDE_EFFECT_KINDS

    # D-104 R2: 0019 thêm `risk_review_create` ở CUỐI; phần tới 0007 giữ nguyên
    m19 = _migration(MIGRATION_0019)
    assert (tuple(m19.OLD_KINDS), tuple(m19.NEW_KINDS)) == (SIDE_EFFECT_KINDS[:-1], ("risk_review_create",))
    kinds_0007 = SIDE_EFFECT_KINDS[:-1]
    assert kinds_0007[-1] == "security_event" and len(kinds_0007) == 9
    source = (MIGRATION.parent / "0007_side_effects_security_event.py").read_text(encoding="utf-8")
    assert 'NEW_KINDS = ("security_event",)' in source
    for kind in kinds_0007[:-1]:
        assert f'"{kind}"' in source  # OLD_KINDS tĩnh đủ 8 giá trị cũ
    assert SIDE_EFFECT_KINDS[-1] == "risk_review_create"
    assert _check("side_effects", "kind") == "kind IN (" + ", ".join(f"'{k}'" for k in SIDE_EFFECT_KINDS) + ")"


def test_decisions_and_close_reasons_match_migration_0020() -> None:
    """D-104 R3A: `0020` nối sau `0019`; danh sách tĩnh cũ + mới = tập giá trị của model (= domain) ở đủ bốn CHECK."""
    from app.db.models import CLOSE_REASONS, POLICY_DECISIONS

    m20 = _migration(MIGRATION_0020)
    assert (m20.revision, m20.down_revision) == ("0020", "0019")
    assert (tuple(m20.NEW_DECISIONS), tuple(m20.NEW_CLOSE_REASONS)) == (("technical_l2",), ("rejected_by_policy",))
    assert {*m20.OLD_DECISIONS, *m20.NEW_DECISIONS} == set(POLICY_DECISIONS)
    assert {*m20.OLD_CLOSE_REASONS, *m20.NEW_CLOSE_REASONS} == set(CLOSE_REASONS) == {r.value for r in CloseReason}
    assert [(t, c) for t, c, _, _ in m20.CHANGES] == [
        ("policy_rules", "rule_type"), ("audit_logs", "policy_decision"), ("tickets", "close_reason"), ("audit_logs", "close_reason"),
    ]  # fmt: skip
    for table, column, old, new in m20.CHANGES:
        assert set(re.findall(r"'(\w+)'", _check(table, column))) == {*old, *new}, (table, column)
        col = Base.metadata.tables[table].c[column]
        assert isinstance(col.type, String) and max(len(v) for v in new) <= (col.type.length or 0)  # vừa cột, không cần đổi kiểu
    source = MIGRATION.read_text(encoding="utf-8")
    for value in (*m20.OLD_DECISIONS, *m20.OLD_CLOSE_REASONS):  # giá trị cũ = đúng của 0001 (downgrade về lại y như trước)
        assert f"'{value}'" in source


# ---- Gói 2b — chống spam (D-54 a; đặc tả 4.8, 4.10 "Dữ liệu"; PLAN-2B1 U19) ------------------------------------------------------


def test_security_event_types_match_migration_0010() -> None:
    """U19: `rate_limited` là loại của `0010`; `0010` có `NEW_TYPES = ("rate_limited",)` và `OLD_TYPES` tĩnh đủ 15 giá trị cũ (khuôn
    `0002`/`0007`). Lô Q7 (11/11): `0016` thêm `retention_run` ở CUỐI — `OLD_EVENT_TYPES` của 0016 = 16 loại tới 0010; CHECK model khớp."""
    from app.db.models import SECURITY_EVENT_TYPES

    assert SECURITY_EVENT_TYPES[-1] == "retention_run" and len(SECURITY_EVENT_TYPES) == 17
    assert SECURITY_EVENT_TYPES[-2] == "rate_limited" and SECURITY_EVENT_TYPES[-3] == "mfa_reset"
    upto_0010 = SECURITY_EVENT_TYPES[:-1]
    source = MIGRATION_0010.read_text(encoding="utf-8")
    assert re.search(r'^NEW_TYPES(\s*:[^=\n]+)?\s*=\s*\("rate_limited",\)', source, re.MULTILINE)  # viết tĩnh
    for kind in upto_0010[:-1]:
        assert f'"{kind}"' in source  # OLD_TYPES viết tĩnh — migration không đổi theo models
    m10 = _migration(MIGRATION_0010)
    assert tuple(m10.OLD_TYPES) == upto_0010[:-1] and tuple(m10.NEW_TYPES) == ("rate_limited",)
    m16 = _migration(MIGRATION_0010.with_name("0016_ghi_them_khoa_final_totp.py"))
    assert tuple(m16.OLD_EVENT_TYPES) == upto_0010 and tuple(m16.NEW_EVENT_TYPES) == ("retention_run",)
    expected = "event_type IN (" + ", ".join(f"'{k}'" for k in SECURITY_EVENT_TYPES) + ")"
    assert _check("security_events", "event_type") == expected


def test_migration_0010_revision_and_leaf_columns() -> None:
    """U19 (+ 4.10 "Dữ liệu"): `0010` nối sau `0009`; cột `v_leaf` mới = 9 cột của `0008` (không sửa `0008`) + `requester_id` ở CUỐI."""
    m10 = _migration(MIGRATION_0010)
    m8 = _migration(MIGRATION.parent / "0008_monitor_views.py")
    assert (m10.revision, m10.down_revision) == ("0010", "0009")
    assert tuple(m10.LEAF_COLUMNS) == (*m8.LEAF_COLUMNS, "requester_id")
    assert len(m8.LEAF_COLUMNS) == 9 and "requester_id" not in m8.LEAF_COLUMNS
    assert "security_invoker = true" in MIGRATION_0010.read_text(encoding="utf-8")  # CREATE OR REPLACE thay mọi option


def test_rate_hits_model_columns_index_fk() -> None:
    """U19 (4.8): `rate_hits` = `hit_id` BIGINT tự tăng (khoá chính), `user_id` FK `users` NOT NULL, `created_at` timestamptz NOT NULL
    KHÔNG server_default (giờ lấy từ Clock của app); index (`user_id`, `created_at`); không chữ người dùng, không `ticket_id`."""
    t: Table = Base.metadata.tables["rate_hits"]
    assert list(t.columns.keys()) == ["hit_id", "user_id", "created_at"]
    hit, user, created = t.c.hit_id, t.c.user_id, t.c.created_at
    assert hit.primary_key and isinstance(hit.type, BigInteger) and hit.autoincrement in (True, "auto")
    assert [c.name for c in t.primary_key.columns] == ["hit_id"]
    assert isinstance(user.type, String) and user.type.length == 64 and not user.nullable
    assert {fk.target_fullname for fk in user.foreign_keys} == {"users.user_id"}
    assert isinstance(created.type, DateTime) and created.type.timezone and not created.nullable
    assert created.server_default is None and created.default is None
    indexes = {str(ix.name): [c.name for c in ix.columns] for ix in t.indexes}
    assert indexes == {"ix_rate_hits_user_created_at": ["user_id", "created_at"]}


def test_tickets_requester_created_at_index() -> None:
    """4.8 bộ A: index `tickets(requester_id, created_at)` của migration 0010."""
    t: Table = Base.metadata.tables["tickets"]
    indexes = {str(ix.name): [c.name for c in ix.columns] for ix in t.indexes}
    assert indexes["ix_tickets_requester_created_at"] == ["requester_id", "created_at"]
    assert len(t.columns) == 23  # 0010 không thêm cột vào tickets; D-67 (0013) thêm `strategy`, `source`


def test_migration_0010_downgrade_views_equal_0008() -> None:
    """Downgrade của 0010 tạo lại 3 view từ SQL chép tĩnh — phải đúng từng chữ như `VIEWS` của 0008 (cùng tên, cùng thứ tự)."""
    m10 = _migration(MIGRATION_0010)
    m8 = _migration(MIGRATION.parent / "0008_monitor_views.py")
    assert tuple(m10.VIEWS_0008) == tuple(m8.VIEWS)


# ---- notify-email (migration 0012) ----------------------------------------------------------------------------------------


def test_email_outbox_model_matches_migration_0012() -> None:
    """`kind`/`status` tĩnh ở `0012` = hằng của model; `users.email` VARCHAR(254) NULL; `effect_key` UNIQUE; không cột địa chỉ người
    nhận; `0012` nối sau `0011`; app_rw không có DELETE."""
    from app.db.models import EMAIL_KINDS, EMAIL_STATUSES

    m12 = _migration(MIGRATION_0012)
    assert (m12.revision, m12.down_revision) == ("0012", "0011")
    assert tuple(m12.KINDS) == EMAIL_KINDS and tuple(m12.STATUSES) == EMAIL_STATUSES
    assert "DELETE" not in m12.RW_PRIVILEGES
    assert _check("email_outbox", "kind") == "kind IN (" + ", ".join(f"'{k}'" for k in EMAIL_KINDS) + ")"
    assert _check("email_outbox", "status") == "status IN ('pending', 'sent', 'failed', 'skipped')"
    t: Table = Base.metadata.tables["email_outbox"]
    assert t.c.effect_key.unique and not t.c.effect_key.nullable
    assert t.c.ticket_id.nullable and not t.c.recipient_user_id.nullable
    assert not [c.name for c in t.columns if "address" in c.name or c.name in ("email", "to")]
    email = Base.metadata.tables["users"].c.email
    assert isinstance(email.type, String) and email.type.length == 254 and email.nullable


# ---- D-67 (migration 0013) ------------------------------------------------------------------------------------------------


def test_m5_strategy_model_matches_migration_0013() -> None:
    """D-67: `0013` nối sau `0012`; `tickets.source` CHECK = hằng model, NOT NULL mặc định 'real'; `tickets.strategy` NULL, không CHECK
    (tập hợp lệ ở `risk/strategy.py`); `m5_strategy_changes` chỉ ghi thêm (app_rw SELECT, INSERT; trigger chặn UPDATE/DELETE/TRUNCATE);
    `v_leaf` = cột của 0010 + `strategy`, `source` ở cuối; downgrade tạo lại 4 view đúng như 0008/0010/0011."""
    from app.db.models import TICKET_SOURCES

    m13 = _migration(MIGRATION_0013)
    m10 = _migration(MIGRATION_0010)
    m11 = _migration(MIGRATION.parent / "0011_monitor_child_notices.py")
    assert (m13.revision, m13.down_revision) == ("0013", "0012")
    assert tuple(m13.SOURCES) == TICKET_SOURCES == ("real", "sim", "eval")
    assert _check("tickets", "source") == "source IN ('real', 'sim', 'eval')"
    t: Table = Base.metadata.tables["tickets"]
    assert t.c.strategy.nullable and not t.c.source.nullable
    assert not [c for c in t.constraints if isinstance(c, CheckConstraint) and str(c.name).endswith("_strategy")]
    assert m13.RW_PRIVILEGES == "SELECT, INSERT"
    source = MIGRATION_0013.read_text(encoding="utf-8")
    assert "BEFORE UPDATE OR DELETE ON {CHANGES}" in source and "BEFORE TRUNCATE ON {CHANGES}" in source
    assert tuple(m13.LEAF_COLUMNS_0012) == tuple(m10.LEAF_COLUMNS)
    assert tuple(m13.LEAF_COLUMNS) == (*m10.LEAF_COLUMNS, "strategy", "source")
    views = dict(m13.VIEWS_0012)
    assert list(views) == ["v_leaf", "v_decisions", "v_l2_queue", "v_child_notices"]
    assert views["v_leaf"] == "SELECT " + ", ".join(f"t.{c}" for c in m10.LEAF_COLUMNS) + " FROM tickets t WHERE t.is_parent = false"
    assert views["v_decisions"] == dict(m10.VIEWS_0008)["v_decisions"]
    assert views["v_l2_queue"] == dict(m10.VIEWS_0008)["v_l2_queue"]
    assert views["v_child_notices"] == m11.VIEW_SQL
    e: Table = Base.metadata.tables["escalations"]
    assert e.c.close_note.nullable and _check("escalations", "close_note_len") == m13.CLOSE_NOTE_RULE  # ĐP bổ sung 26/10
    c = Base.metadata.tables["m5_strategy_changes"]
    assert [col.name for col in c.columns] == ["id", "strategy", "changed_by", "reason", "changed_at"]
    assert not any(col.nullable for col in c.columns)


# ---- P3 menu ⋯ "Xóa" = ẩn khỏi "Gần đây" (migration 0014) ------------------------------------------------------------------


def test_ticket_hidden_model_matches_migration_0014() -> None:
    """`0014` nối sau `0013`; bảng `ticket_hidden(user_id, ticket_id, hidden_at)` — PK (user_id, ticket_id), FK `ticket_id` →
    `tickets`, FK `user_id` → `users`, mọi cột NOT NULL; `app_rw` = SELECT, INSERT (ẩn idempotent bằng `ON CONFLICT DO NOTHING` — không
    cần UPDATE; chưa có "bỏ ẩn" nên không DELETE); không trigger; KHÔNG đổi bảng `tickets` (23 cột như 0013)."""
    m14 = _migration(MIGRATION_0014)
    assert (m14.revision, m14.down_revision) == ("0014", "0013")
    assert m14.RW_PRIVILEGES == "SELECT, INSERT"
    h: Table = Base.metadata.tables["ticket_hidden"]
    assert [c.name for c in h.columns] == ["user_id", "ticket_id", "hidden_at"]
    assert not any(c.nullable for c in h.columns)
    assert [c.name for c in h.primary_key.columns] == ["user_id", "ticket_id"]
    fks = {(fk.parent.name, fk.column.table.name, fk.column.name) for fk in h.foreign_keys}
    assert fks == {("user_id", "users", "user_id"), ("ticket_id", "tickets", "ticket_id")}
    assert isinstance(h.c.hidden_at.type, DateTime) and h.c.hidden_at.type.timezone
    assert h.c.hidden_at.server_default is not None
    source = MIGRATION_0014.read_text(encoding="utf-8")
    assert "CREATE TRIGGER" not in source.upper()
    assert "tickets" not in {t for t in re.findall(r'op\.(?:add_column|alter_column|drop_column)\(\s*"(\w+)"', source)}
    assert len(Base.metadata.tables["tickets"].columns) == 23
