"""通知批次租约必须使用 MySQL 统一时钟，不能依赖 Worker 本机时间。"""
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import mysql

from app.scheduler_module import notification_summary_batches as batch_service


class _Result:
    rowcount = 1


class _Database:
    def __init__(self):
        self.statements = []
        self.commits = 0

    async def execute(self, statement):
        self.statements.append(statement)
        return _Result()

    async def commit(self):
        self.commits += 1


def _compiled(db):
    return [
        str(statement.compile(dialect=mysql.dialect())).upper()
        for statement in db.statements
    ]


@pytest.mark.asyncio
async def test_mark_sending_uses_database_clock_for_lease_and_update(monkeypatch):
    db = _Database()
    monkeypatch.setattr(
        batch_service.uuid, "uuid4", lambda: SimpleNamespace(hex="a" * 32)
    )

    token = await batch_service.mark_notification_summary_sending(
        db, batch_id=7, lease_seconds=45
    )

    sql = _compiled(db)[0]
    assert token == "a" * 32
    assert "UTC_TIMESTAMP()" in sql
    assert "TIMESTAMPADD" in sql
    assert "LEASE_EXPIRES_AT" in sql
    assert db.commits == 1


@pytest.mark.asyncio
async def test_sent_and_unknown_transitions_use_database_clock():
    db = _Database()

    assert await batch_service.mark_notification_summary_sent(
        db, batch_id=7, lease_token="b" * 32
    ) is True
    assert await batch_service.mark_notification_summary_unknown(
        db, batch_id=8, lease_token="c" * 32, error_type="TimeoutError"
    ) is True

    statements = _compiled(db)
    assert all("UTC_TIMESTAMP()" in sql for sql in statements)
    assert db.commits == 2


@pytest.mark.asyncio
async def test_expired_lease_reconciliation_compares_against_database_clock():
    db = _Database()

    assert await batch_service.reconcile_expired_notification_summary_sends(db) == 1

    sql = _compiled(db)[0]
    assert "UTC_TIMESTAMP()" in sql
    assert "TIMESTAMPADD" in sql
    assert "LEASE_EXPIRES_AT" in sql
    assert db.commits == 1
