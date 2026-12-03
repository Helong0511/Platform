"""CPS Retry Outbox 在真实 MySQL 8.0 / REPEATABLE READ 下的多 Worker fencing 集成测试。

仅允许 GitHub Actions 临时 loopback platform_ci 使用；每个测试创建独立数据库。
不访问真实下游，不启用自动补发 Worker，不连接生产资源。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import uuid
from decimal import Decimal
from urllib.parse import quote_plus

import pymysql
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.utils import get_app_now_sql_expression

import app.services.cps_retry_outbox_worker as retry_worker
from app.models.models import (
    CPSForwardDecision,
    CPSForwardRetryAttempt,
    CPSForwardRetryOutbox,
    CPSForwardReviewAudit,
)


MYSQL_HOST = os.getenv("MYSQL_INTEGRATION_HOST")
MYSQL_DATABASE = os.getenv("MYSQL_INTEGRATION_DATABASE", "platform_ci")
MYSQL_PORT = int(os.getenv("MYSQL_INTEGRATION_PORT", "3306"))
MYSQL_USER = os.getenv("MYSQL_INTEGRATION_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_INTEGRATION_PASSWORD", "")


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    try:
        return ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return host.strip().lower() == "localhost"


_SAFE_MYSQL_TARGET = (
    os.getenv("UNIT_TEST") == "1"
    and os.getenv("GITHUB_ACTIONS") == "true"
    and os.getenv("MYSQL_INTEGRATION_ALLOW_DESTRUCTIVE_TESTS") == "1"
    and _is_loopback_host(MYSQL_HOST)
    and MYSQL_DATABASE == "platform_ci"
)

if (
    os.getenv("GITHUB_ACTIONS") == "true"
    or (os.getenv("UNIT_TEST") == "1" and MYSQL_HOST)
) and not _SAFE_MYSQL_TARGET:
    raise RuntimeError(
        "拒绝执行 CPS Retry Outbox MySQL 集成测试：必须使用 loopback MySQL "
        "platform_ci，并显式启用 MYSQL_INTEGRATION_ALLOW_DESTRUCTIVE_TESTS=1"
    )

pytestmark = pytest.mark.skipif(
    not _SAFE_MYSQL_TARGET,
    reason="仅在 GitHub Actions 临时 MySQL platform_ci 服务中运行",
)


def _admin_connection(database: str | None = None):
    return pymysql.connect(
        host=MYSQL_HOST,
        port=MYSQL_PORT,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=database or MYSQL_DATABASE,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
        read_timeout=20,
        write_timeout=10,
    )


def _create_database() -> str:
    database = f"platform_ci_cps_retry_{uuid.uuid4().hex[:12]}"
    connection = _admin_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE `{database}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
    finally:
        connection.close()
    return database


def _drop_database(database: str) -> None:
    connection = _admin_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION lock_wait_timeout = 10")
            cursor.execute(f"DROP DATABASE IF EXISTS `{database}`")
    finally:
        connection.close()


def _create_minimal_schema(database: str) -> None:
    """只建 Worker 所需列；隔离库不连接下游，也不需要生产业务表。"""
    statements = [
        """
        CREATE TABLE cps_forward_decisions (
            id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            platform VARCHAR(50) NOT NULL,
            conversion_id VARCHAR(255) NOT NULL,
            event_name VARCHAR(100) NOT NULL DEFAULT '',
            advertiser_id INT NOT NULL,
            publisher_id INT NOT NULL,
            binding_config_id INT NULL,
            idempotency_key VARCHAR(64) NOT NULL,
            decision VARCHAR(24) NOT NULL,
            forward_status VARCHAR(24) NOT NULL,
            original_amount DECIMAL(24,6) NOT NULL,
            deducted_amount DECIMAL(24,6) NOT NULL DEFAULT 0,
            final_amount DECIMAL(24,6) NOT NULL,
            currency VARCHAR(10) NOT NULL,
            currency_source VARCHAR(100) NOT NULL DEFAULT 'legacy_unknown',
            volume_deduction_ratio DECIMAL(7,6) NOT NULL DEFAULT 0,
            amount_deduction_ratio DECIMAL(7,6) NOT NULL DEFAULT 0,
            rule_snapshot TEXT NOT NULL,
            target_snapshot_ciphertext TEXT NULL,
            target_snapshot_key_version VARCHAR(32) NULL,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ) ENGINE=InnoDB
        """,
        """
        CREATE TABLE cps_forward_retry_attempts (
            id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            decision_id BIGINT NOT NULL,
            attempt_number INT NOT NULL,
            request_key VARCHAR(64) NOT NULL,
            requested_by_user_id INT NOT NULL,
            approved_by_user_id INT NULL,
            status VARCHAR(24) NOT NULL,
            reason VARCHAR(1000) NOT NULL,
            evidence_reference VARCHAR(500) NOT NULL,
            approval_reason VARCHAR(1000) NULL,
            target_snapshot_ciphertext TEXT NOT NULL,
            target_snapshot_key_version VARCHAR(32) NOT NULL,
            target_fingerprint VARCHAR(64) NOT NULL,
            publisher_config_version BIGINT NOT NULL,
            final_amount DECIMAL(24,6) NOT NULL,
            currency VARCHAR(10) NOT NULL,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            approved_at DATETIME(6) NULL,
            updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ) ENGINE=InnoDB
        """,
        """
        CREATE TABLE cps_forward_retry_outbox (
            id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            attempt_id BIGINT NOT NULL,
            status VARCHAR(24) NOT NULL,
            available_at DATETIME(6) NOT NULL,
            lease_token VARCHAR(32) NULL,
            lease_owner VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL,
            fencing_epoch BIGINT UNSIGNED NOT NULL DEFAULT 0,
            lease_expires_at DATETIME(6) NULL,
            heartbeat_at DATETIME(6) NULL,
            dispatch_deadline_at DATETIME(6) NULL,
            dispatch_count INT NOT NULL DEFAULT 0,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            UNIQUE KEY uq_cps_retry_outbox_attempt (attempt_id),
            KEY idx_cps_retry_outbox_claim (status, available_at, id),
            KEY idx_cps_retry_outbox_lease (status, lease_expires_at)
        ) ENGINE=InnoDB
        """,
        """
        CREATE TABLE cps_forward_review_audits (
            id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            decision_id BIGINT NOT NULL,
            actor_user_id INT NOT NULL,
            outcome VARCHAR(32) NOT NULL,
            reason VARCHAR(1000) NOT NULL,
            evidence_reference VARCHAR(500) NULL,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            KEY idx_cps_review_decision_created (decision_id, created_at, id)
        ) ENGINE=InnoDB
        """,
        """
        CREATE TABLE cps_forward_retry_audits (
            id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            attempt_id BIGINT NOT NULL,
            actor_user_id INT NULL,
            actor_type VARCHAR(16) NOT NULL,
            action VARCHAR(24) NOT NULL,
            reason VARCHAR(1000) NOT NULL,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ) ENGINE=InnoDB
        """,
    ]
    connection = _admin_connection(database)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            for statement in statements:
                cursor.execute(statement)
    finally:
        connection.close()


async def _insert_approved_outbox(factory):
    fingerprint = "a" * 64
    rule_snapshot = json.dumps({
        "publisher_target_fingerprint": fingerprint,
        "publisher_target_config_version": 7,
    })
    async with factory() as db:
        decision = CPSForwardDecision(
            platform="integration-test",
            conversion_id=f"conversion-{uuid.uuid4().hex}",
            event_name="purchase",
            advertiser_id=101,
            publisher_id=202,
            idempotency_key=uuid.uuid4().hex + uuid.uuid4().hex,
            decision="forward",
            forward_status="unknown",
            original_amount=Decimal("10.000000"),
            deducted_amount=Decimal("0.000000"),
            final_amount=Decimal("10.000000"),
            currency="USD",
            currency_source="integration_test",
            volume_deduction_ratio=Decimal("0"),
            amount_deduction_ratio=Decimal("0"),
            rule_snapshot=rule_snapshot,
            target_snapshot_ciphertext="encrypted-target-snapshot",
            target_snapshot_key_version="key-v1",
        )
        db.add(decision)
        await db.flush()
        attempt = CPSForwardRetryAttempt(
            decision_id=decision.id,
            attempt_number=1,
            request_key=uuid.uuid4().hex + uuid.uuid4().hex,
            requested_by_user_id=1001,
            approved_by_user_id=1002,
            status="approved",
            reason="integration test only",
            evidence_reference="test-evidence://not-a-real-delivery",
            approval_reason="independent approval in isolated test",
            target_snapshot_ciphertext="encrypted-target-snapshot",
            target_snapshot_key_version="key-v1",
            target_fingerprint=fingerprint,
            publisher_config_version=7,
            final_amount=Decimal("10.000000"),
            currency="USD",
        )
        db.add(attempt)
        await db.flush()
        db.add(CPSForwardReviewAudit(
            decision_id=decision.id,
            actor_user_id=1003,
            outcome="confirmed_not_delivered",
            reason="isolated test fixture",
            evidence_reference="test-evidence://not-a-real-delivery",
        ))
        outbox = CPSForwardRetryOutbox(
            attempt_id=attempt.id,
            status="pending",
            available_at=get_app_now_sql_expression(offset_seconds=-5),
            dispatch_count=0,
            fencing_epoch=0,
        )
        db.add(outbox)
        await db.commit()
        return int(outbox.id), int(attempt.id), int(decision.id)


@pytest.mark.asyncio
async def test_mysql_repeatable_read_two_workers_claim_one_retry_outbox_once(monkeypatch):
    """两个独立 MySQL Session 并发 claim 同一 outbox，只允许一个获得 fencing lease。"""
    database = _create_database()
    engine = None
    try:
        user = quote_plus(MYSQL_USER)
        password = quote_plus(MYSQL_PASSWORD)
        engine = create_async_engine(
            f"mysql+aiomysql://{user}:{password}@{MYSQL_HOST}:{MYSQL_PORT}/{database}"
            "?charset=utf8mb4&isolation_level=REPEATABLE_READ",
            pool_size=4,
            max_overflow=0,
            pool_pre_ping=True,
        )
        _create_minimal_schema(database)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(retry_worker, "AsyncSessionLocal", factory)
        outbox_id, attempt_id, decision_id = await _insert_approved_outbox(factory)

        first, second = await asyncio.gather(
            retry_worker._claim_next_outbox(),
            retry_worker._claim_next_outbox(),
        )
        claims = [claim for claim in (first, second) if claim is not None]
        assert len(claims) == 1
        claim = claims[0]
        assert claim[:3] == (outbox_id, attempt_id, decision_id)
        assert len(claim[3]) == 32
        assert claim[4]
        assert claim[5] == 1

        async with factory() as db:
            outbox = await db.get(CPSForwardRetryOutbox, outbox_id)
            assert outbox.status == "processing"
            assert outbox.dispatch_count == 1
            assert outbox.fencing_epoch == 1
            assert outbox.lease_token == claim[3]
            assert outbox.lease_owner == claim[4]
            assert outbox.lease_expires_at is not None
            assert outbox.dispatch_deadline_at is not None

        # 第二次 claim 不得再次取得同一 processing 记录。
        assert await retry_worker._claim_next_outbox() is None
    finally:
        if engine is not None:
            await engine.dispose()
        _drop_database(database)


@pytest.mark.asyncio
async def test_mysql_expired_lease_rejects_late_worker_and_parks_unknown(monkeypatch):
    """旧 Worker 在租约过期后不能 finalize；恢复器停车 unknown，绝不重发。"""
    database = _create_database()
    engine = None
    try:
        user = quote_plus(MYSQL_USER)
        password = quote_plus(MYSQL_PASSWORD)
        engine = create_async_engine(
            f"mysql+aiomysql://{user}:{password}@{MYSQL_HOST}:{MYSQL_PORT}/{database}"
            "?charset=utf8mb4&isolation_level=REPEATABLE_READ",
            pool_size=4,
            max_overflow=0,
            pool_pre_ping=True,
        )
        _create_minimal_schema(database)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(retry_worker, "AsyncSessionLocal", factory)
        outbox_id, attempt_id, decision_id = await _insert_approved_outbox(factory)
        claim = await retry_worker._claim_next_outbox()
        assert claim is not None
        assert claim[:3] == (outbox_id, attempt_id, decision_id)

        async with factory() as db:
            await db.execute(text(
                "UPDATE cps_forward_retry_outbox "
                "SET lease_expires_at = UTC_TIMESTAMP(6) - INTERVAL 5 SECOND, "
                "dispatch_deadline_at = UTC_TIMESTAMP(6) - INTERVAL 1 SECOND "
                "WHERE id = :id"
            ), {"id": outbox_id})
            await db.commit()

        accepted = await retry_worker._finalize_outbox(
            outbox_id=outbox_id,
            attempt_id=attempt_id,
            lease_token=claim[3],
            lease_owner=claim[4],
            fencing_epoch=claim[5],
            outcome="sent",
        )
        assert accepted is False

        async with factory() as db:
            sent_count, unknown_count = await retry_worker._recover_expired_processing(db)
            await db.commit()
            assert (sent_count, unknown_count) == (0, 1)

        async with factory() as db:
            outbox = await db.get(CPSForwardRetryOutbox, outbox_id)
            attempt = await db.get(CPSForwardRetryAttempt, attempt_id)
            decision = await db.get(CPSForwardDecision, decision_id)
            assert outbox.status == "unknown"
            assert outbox.dispatch_count == 1
            assert outbox.lease_token is None
            assert outbox.lease_owner is None
            assert outbox.lease_expires_at is None
            assert outbox.heartbeat_at is None
            assert outbox.dispatch_deadline_at is None
            assert attempt.status == "unknown"
            assert decision.forward_status == "unknown"
    finally:
        if engine is not None:
            await engine.dispose()
        _drop_database(database)


@pytest.mark.asyncio
async def test_mysql_processing_lease_with_missing_heartbeat_is_recovered(monkeypatch):
    """心跳字段意外缺失时，即使租约时间尚未到期，也必须 fail-closed 停车。"""
    database = _create_database()
    engine = None
    try:
        user = quote_plus(MYSQL_USER)
        password = quote_plus(MYSQL_PASSWORD)
        engine = create_async_engine(
            f"mysql+aiomysql://{user}:{password}@{MYSQL_HOST}:{MYSQL_PORT}/{database}"
            "?charset=utf8mb4&isolation_level=REPEATABLE_READ",
            pool_size=4,
            max_overflow=0,
            pool_pre_ping=True,
        )
        _create_minimal_schema(database)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(retry_worker, "AsyncSessionLocal", factory)
        outbox_id, attempt_id, decision_id = await _insert_approved_outbox(factory)
        claim = await retry_worker._claim_next_outbox()
        assert claim is not None
        assert claim[:3] == (outbox_id, attempt_id, decision_id)

        async with factory() as db:
            await db.execute(text(
                "UPDATE cps_forward_retry_outbox SET heartbeat_at = NULL WHERE id = :id"
            ), {"id": outbox_id})
            await db.commit()

        async with factory() as db:
            sent_count, unknown_count = await retry_worker._recover_expired_processing(db)
            await db.commit()
            assert (sent_count, unknown_count) == (0, 1)

        async with factory() as db:
            outbox = await db.get(CPSForwardRetryOutbox, outbox_id)
            attempt = await db.get(CPSForwardRetryAttempt, attempt_id)
            decision = await db.get(CPSForwardDecision, decision_id)
            assert outbox.status == "unknown"
            assert outbox.dispatch_count == 1
            assert outbox.lease_token is None
            assert outbox.heartbeat_at is None
            assert attempt.status == "unknown"
            assert decision.forward_status == "unknown"
    finally:
        if engine is not None:
            await engine.dispose()
        _drop_database(database)
