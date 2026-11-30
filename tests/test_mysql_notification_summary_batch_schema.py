"""真实 MySQL 8 集成测试：汇总通知批次唯一键与状态约束。"""
from __future__ import annotations

import ipaddress
import os

import pytest
from sqlalchemy import insert
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.models.postback import NotificationSummaryBatch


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

OST = os.getenv("MYSQL_INTEGRATION_HOST")
DATABASE = os.getenv("MYSQL_INTEGRATION_DATABASE", "platform_ci")
_SAFE_MYSQL_CI = (
    os.getenv("UNIT_TEST") == "1"
    and os.getenv("GITHUB_ACTIONS") == "true"
    and os.getenv("MYSQL_INTEGRATION_ALLOW_DESTRUCTIVE_TESTS") == "1"
    and HOST
    and DATABASE == "platform_ci"
    and (
        HOST.strip().lower() == "localhost"
        or _is_loopback_host(HOST)
    )
)


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return False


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
        with pytest.raises(IntegrityError):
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
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    insert(NotificationSummaryBatch).values(**invalid_lease)
                )
    finally:
        await _drop_table(engine)
        await engine.dispose()
