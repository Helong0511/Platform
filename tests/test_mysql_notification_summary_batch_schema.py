"""真实 MySQL 8 集成测试：汇总通知批次唯一键与状态约束。"""
from __future__ import annotations

import ipaddress
import os

import pytest
from sqlalchemy import insert
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models.postback import NotificationSummaryBatch
from app.scheduler_module import notification_summary_batches as batch_service


HOST = os.getenv("MYSQL_INTEGRATION_HOST")
DATABASE = os.getenv("MYSQL_INTEGRATION_DATABASE", "platform_ci")


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return False


_SAFE_MYSQL_CI = (
    os.getenv("UNIT_TEST") == "1"
    and os.getenv("GITHUB_ACTIONS") == "true"
    and os.getenv("MYSQL_INTEGRATION_ALLOW_DESTRUCTIVE_TESTS") == "1"
    and bool(HOST)
    and DATABASE == "platform_ci"
    and _is_loopback_host(HOST)
)

if (
    os.getenv("GITHUB_ACTIONS") == "true"
    or (os.getenv("UNIT_TEST") == "1" and HOST)
) and not _SAFE_MYSQL_CI:
    raise RuntimeError(
        "拒绝执行通知汇总批次 MySQL 测试：必须使用 loopback 主机、platform_ci 数据库并显式允许破坏性测试"
    )

pytestmark = pytest.mark.skipif(
    not _SAFE_MYSQL_CI,
    reason="仅在 GitHub Actions 本机隔离 MySQL 8 服务中运行",
)


def _engine():
    url = URL.create(
        "mysql+aiomysql",
        username=os.getenv("MYSQL_INTEGRATION_USER", "root"),
        password=os.getenv("MYSQL_INTEGRATION_PASSWORD", ""),
        host=HOST,
        port=int(os.getenv("MYSQL_INTEGRATION_PORT", "3306")),
        database=DATABASE,
        query={"charset": "utf8mb4"},
    )
    return create_async_engine(url, pool_pre_ping=True, pool_size=2, max_overflow=0)


async def _reset_table(engine):
    async with engine.begin() as connection:
        await connection.run_sync(NotificationSummaryBatch.__table__.drop, checkfirst=True)
        await connection.run_sync(NotificationSummaryBatch.__table__.create)


async def _drop_table(engine):
    async with engine.begin() as connection:
        await connection.run_sync(NotificationSummaryBatch.__table__.drop, checkfirst=True)


@pytest.mark.asyncio
async def test_mysql_notification_summary_batch_enforces_unique_key_and_state_checks():
    engine = _engine()
    values = {
        "batch_key": "a" * 64,
        "queue_key": "notification_queue:hourly:1",
        "frequency": "hourly",
        "client_id": None,
        "product_id": None,
        "telegram_chat_id": "ci-chat",
        "payload_json": '[{"conversion_id":1}]',
        "status": "pending",
        "attempt_count": 0,
    }
    try:
        await _reset_table(engine)
        async with engine.begin() as connection:
            await connection.execute(insert(NotificationSummaryBatch).values(**values))

        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(insert(NotificationSummaryBatch).values(**values))

        invalid_status = dict(values, batch_key="b" * 64, status="completed")
        # MySQL 8 对 CHECK 约束违例由驱动映射为 OperationalError，
        # 而非 IntegrityError；统一断言 DBAPIError 才能覆盖真实服务端行为。
        with pytest.raises(DBAPIError):
            async with engine.begin() as connection:
                await connection.execute(
                    insert(NotificationSummaryBatch).values(**invalid_status)
                )

        invalid_lease = dict(
            values,
            batch_key="c" * 64,
            lease_token="d" * 32,
            lease_expires_at=None,
        )
        with pytest.raises(DBAPIError):
            async with engine.begin() as connection:
                await connection.execute(
                    insert(NotificationSummaryBatch).values(**invalid_lease)
                )
    finally:
        await _drop_table(engine)
        await engine.dispose()



@pytest.mark.asyncio
async def test_mysql_summary_batch_is_idempotent_and_send_state_is_fenced():
    engine = _engine()
    from datetime import datetime

    now = datetime(2026, 11, 30, 12, 0, 0)
    monkeypatch.setattr(batch_service, "get_app_now_naive", lambda: now)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    payloads = [{"conversion_id": 101, "product_id": 5, "payout": 2.5}]
    try:
        await _reset_table(engine)
        async with factory() as db:
            first = await batch_service.create_or_get_notification_summary_batch(
                db,
                batch_key="e" * 64,
                queue_key="notification_queue:hourly:10",
                frequency="hourly",
                client_id=None,
                product_id=None,
                telegram_chat_id="ci-chat",
                payloads=payloads,
                message_text="summary",
            )
            first_id = first.id

        async with factory() as db:
            duplicate = await batch_service.create_or_get_notification_summary_batch(
                db,
                batch_key="e" * 64,
                queue_key="notification_queue:hourly:10",
                frequency="hourly",
                client_id=None,
                product_id=None,
                telegram_chat_id="ci-chat",
                payloads=payloads,
                message_text="should-not-overwrite",
            )
            assert duplicate.id == first_id
            assert duplicate.message_text == "summary"

        async with factory() as db:
            token = await batch_service.mark_notification_summary_sending(
                db, batch_id=first_id, lease_seconds=30
            )
        assert token and len(token) == 32

        async with factory() as db:
            assert await batch_service.mark_notification_summary_sent(
                db, batch_id=first_id, lease_token="f" * 32
            ) is False
            assert await batch_service.mark_notification_summary_unknown(
                db, batch_id=first_id, lease_token=token, error_type="TimeoutError"
            ) is True
            assert await batch_service.mark_notification_summary_sending(
                db, batch_id=first_id, lease_seconds=30
            ) is None

        async with factory() as db:
            stored = await db.get(NotificationSummaryBatch, first_id)
            assert stored.status == "unknown"
            assert stored.last_error_type == "TimeoutError"
            assert stored.lease_token is None

        async with factory() as db:
            sent_batch = await batch_service.create_or_get_notification_summary_batch(
                db,
                batch_key="7" * 64,
                queue_key="notification_queue:hourly:10",
                frequency="hourly",
                client_id=None,
                product_id=None,
                telegram_chat_id="ci-chat",
                payloads=[{"conversion_id": 102}],
                message_text="sent summary",
            )
            sent_batch_id = sent_batch.id
        async with factory() as db:
            sent_token = await batch_service.mark_notification_summary_sending(
                db, batch_id=sent_batch_id, lease_seconds=30
            )
        async with factory() as db:
            assert await batch_service.mark_notification_summary_sent(
                db, batch_id=sent_batch_id, lease_token=sent_token, telegram_message_id=12345
            ) is True
            sent = await db.get(NotificationSummaryBatch, sent_batch_id)
            assert sent.status == "sent"
            assert sent.telegram_message_id == 12345
            assert sent.sent_at is not None
            assert sent.lease_token is None
    finally:
        await _drop_table(engine)
        await engine.dispose()


@pytest.mark.asyncio
async def test_mysql_expired_sending_batch_becomes_unknown_not_pending():
    engine = _engine()
    from datetime import datetime, timedelta

    now = datetime(2026, 11, 30, 12, 0, 0)
    monkeypatch.setattr(batch_service, "get_app_now_naive", lambda: now)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        await _reset_table(engine)
        async with factory() as db:
            batch = await batch_service.create_or_get_notification_summary_batch(
                db,
                batch_key="9" * 64,
                queue_key="notification_queue:daily:11",
                frequency="daily",
                client_id=None,
                product_id=None,
                telegram_chat_id="ci-chat",
                payloads=[{"conversion_id": 202}],
                message_text="daily",
            )
            batch_id = batch.id
        async with factory() as db:
            token = await batch_service.mark_notification_summary_sending(
                db, batch_id=batch_id, lease_seconds=5
            )
        assert token

        from sqlalchemy import update
        from app.core.utils import get_app_now_sql_expression

        async with factory() as db:
            await db.execute(
                update(NotificationSummaryBatch)
                .where(NotificationSummaryBatch.id == batch_id)
                .values(lease_expires_at=get_app_now_sql_expression(-10))
            )
            await db.commit()
        async with factory() as db:
            assert await batch_service.reconcile_expired_notification_summary_sends(db) == 1
            stored = await db.get(NotificationSummaryBatch, batch_id)
            assert stored.status == "unknown"
            assert stored.last_error_type == "lease_expired_during_send"
            assert stored.lease_token is None
    finally:
        await _drop_table(engine)
        await engine.dispose()
