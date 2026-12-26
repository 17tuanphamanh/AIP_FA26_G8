"""Migration 0020 (D-104 R3A, nhánh M5 rework) trên Postgres 16 thật — khuôn `test_migration_0015_it_help.py`.

- Lên 0020: bốn CHECK (`policy_rules.rule_type`, `audit_logs.policy_decision`, `tickets.close_reason`, `audit_logs.close_reason`) nhận thêm
  `technical_l2` / `rejected_by_policy`; giá trị lạ vẫn bị chặn; dòng cũ (`deny`, `rejected_by_approver`) không đổi.
- Trước 0020 (ở 0019) hai giá trị mới bị CHECK chặn — đối chứng: migration là thứ mở đường.
- Xuống 0019 khi CHƯA có dòng giá trị mới → CHECK về đúng như trước; lên lại → như lần đầu.
- Xuống khi ĐÃ có dòng giá trị mới → `RuntimeError`, DB giữ nguyên 0020 (`audit_logs` chỉ ghi thêm nên không xoá dòng để hạ).
"""

from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError
from tests.integration.pg import PgUrls, alembic_config, fresh_database

NEW_VALUE = {
    "ck_policy_rules_rule_type": "technical_l2",
    "ck_audit_logs_policy_decision": "technical_l2",
    "ck_tickets_close_reason": "rejected_by_policy",
    "ck_audit_logs_close_reason": "rejected_by_policy",
}


def _defs(engine: Engine) -> dict[str, str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = ANY(:names)"),
            {"names": list(NEW_VALUE)},
        ).all()
    return {str(r[0]): str(r[1]) for r in rows}


def _scalar(engine: Engine, sql: str, **params: Any) -> Any:
    with engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def _seed_user(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (user_id, username, role) VALUES ('nv-r3a', 'nv.r3a', 'employee')"))


def _ticket(engine: Engine, ticket_id: str, close_reason: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO tickets (ticket_id, requester_id, requester_role, redacted_request, final_state, close_reason) "
                          "VALUES (:t, 'nv-r3a', 'employee', 'yêu cầu thử', 'S_REJECTED', :r)"),
                     {"t": ticket_id, "r": close_reason})  # fmt: skip


def _audit(engine: Engine, ticket_id: str, decision: str, close_reason: str | None = None) -> None:
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO audit_logs (ticket_id, step, event, loop_seq, policy_decision, close_reason) "
                          "VALUES (:t, 'B13/B14', 'risk_decided', 0, :d, :r)"),
                     {"t": ticket_id, "d": decision, "r": close_reason})  # fmt: skip


def test_0020_up_widens_four_checks_only_by_the_new_values(pg: PgUrls) -> None:
    with fresh_database(pg) as db:
        cfg = alembic_config(db)
        command.upgrade(cfg, "0019")
        owner = create_engine(db.role("app_migrate"))
        try:
            _seed_user(owner)
            before = _defs(owner)
            assert set(before) == set(NEW_VALUE)
            assert not [n for n, value in NEW_VALUE.items() if value in before[n]]
            _ticket(owner, "t-old", "rejected_by_approver")
            _audit(owner, "t-old", "deny")  # dòng lịch sử
            for bad in (lambda: _ticket(owner, "t-new", "rejected_by_policy"), lambda: _audit(owner, "t-old", "technical_l2")):
                with pytest.raises(IntegrityError):
                    bad()

            command.upgrade(cfg, "0020")
            assert _scalar(owner, "SELECT version_num FROM alembic_version") == "0020"
            after = _defs(owner)
            for name, value in NEW_VALUE.items():
                assert value in after[name], name
            _ticket(owner, "t-new", "rejected_by_policy")
            _audit(owner, "t-new", "deny", "rejected_by_policy")
            _audit(owner, "t-new", "technical_l2")
            for bad in (lambda: _ticket(owner, "t-x", "rejected_by_robot"), lambda: _audit(owner, "t-new", "l2")):
                with pytest.raises(IntegrityError):  # giá trị lạ vẫn bị chặn
                    bad()
            assert _scalar(owner, "SELECT close_reason FROM tickets WHERE ticket_id = 't-old'") == "rejected_by_approver"
            assert _scalar(owner, "SELECT policy_decision FROM audit_logs WHERE ticket_id = 't-old'") == "deny"
        finally:
            owner.dispose()


def test_0020_down_up_without_new_rows(pg: PgUrls) -> None:
    with fresh_database(pg) as db:
        cfg = alembic_config(db)
        command.upgrade(cfg, "0019")
        owner = create_engine(db.role("app_migrate"))
        try:
            at_0019 = _defs(owner)
            command.upgrade(cfg, "0020")
            at_0020 = _defs(owner)
            assert at_0020 != at_0019
            command.downgrade(cfg, "0019")
            assert _defs(owner) == at_0019
            command.upgrade(cfg, "0020")
            assert _defs(owner) == at_0020
        finally:
            owner.dispose()


@pytest.mark.parametrize("where", ["tickets", "audit_logs"])
def test_0020_downgrade_refuses_when_new_values_exist(pg: PgUrls, where: str) -> None:
    with fresh_database(pg) as db:
        cfg = alembic_config(db)
        command.upgrade(cfg, "0020")
        owner = create_engine(db.role("app_migrate"))
        try:
            _seed_user(owner)
            _ticket(owner, "t-r3a", "rejected_by_policy" if where == "tickets" else "rejected_by_approver")
            if where == "audit_logs":
                _audit(owner, "t-r3a", "technical_l2")
            before = _defs(owner)
            with pytest.raises(RuntimeError, match="Không hạ được migration 0020"):
                command.downgrade(cfg, "0019")
            assert _scalar(owner, "SELECT version_num FROM alembic_version") == "0020"
            assert _defs(owner) == before  # dừng TRƯỚC khi đổi CHECK nào
        finally:
            owner.dispose()
