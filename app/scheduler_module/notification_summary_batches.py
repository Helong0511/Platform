"""汇总通知批次的数据库幂等与发送状态机。

关键安全约束：进入 sending 必须先提交数据库；租约过期的 sending 只能转 unknown，
不能自动回到 pending，因为 Telegram 可能已经接收但响应/本地 ACK 丢失。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Iterable

from sqlalchemy import select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import get_app_now_naive, get_app_now_sql_expression
from app.models.postback import NotificationSummaryBatch


def build_notification_summary_batch_key(queue_key: str, payloads: Iterable[dict[str, Any]]) -> str:
    """按队列 key 与完整 payload 快照生成稳定幂等键。"""
    canonical_payloads = [
        json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for item in payloads
    ]
    canonical = json.dumps(
        {"queue_key": queue_key, "payloads": canonical_payloads},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def create_or_get_notification_summary_batch(
    db: AsyncSession,
    *,
    batch_key: str,
    queue_key: str,
    frequency: str,
    client_id: int | None,
    product_id: int | None,
    telegram_chat_id: str,
    payloads: list[dict[str, Any]],
    message_text: str,
) -> NotificationSummaryBatch:
    """唯一键 upsert，保证重复领取同一批消息时只对应一条数据库批次。"""
    if frequency not in {"hourly", "daily"}:
        raise ValueError("frequency 必须为 hourly 或 daily")
    if len(batch_key) != 64:
        raise ValueError("batch_key 必须为 SHA-256 十六进制摘要")
    now = get_app_now_naive()
    statement = mysql_insert(NotificationSummaryBatch).values(
        batch_key=batch_key,
        queue_key=queue_key,
        frequency=frequency,
        client_id=client_id,
        product_id=product_id,
        telegram_chat_id=telegram_chat_id,
        payload_json=json.dumps(payloads, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        message_text=message_text,
        status="pending",
        attempt_count=0,
        created_at=now,
        updated_at=now,
    )
    await db.execute(
        statement.on_duplicate_key_update(batch_key=statement.inserted.batch_key)
    )
    result = await db.execute(
        select(NotificationSummaryBatch).where(
            NotificationSummaryBatch.batch_key == batch_key
        )
    )
    batch = result.scalar_one()
    await db.commit()
    await db.refresh(batch)
    return batch


async def mark_notification_summary_sending(
    db: AsyncSession,
    *,
    batch_id: int,
    lease_seconds: int = 300,
) -> str | None:
    """仅 pending 可领取；先提交 sending 状态，再允许调用 Telegram。"""
    if lease_seconds <= 0:
        raise ValueError("lease_seconds 必须大于 0")
    token = uuid.uuid4().hex
    # 租约必须使用数据库统一时钟，不能依赖不同 Worker 的本机时钟。
    result = await db.execute(
        update(NotificationSummaryBatch)
        .where(
            NotificationSummaryBatch.id == batch_id,
            NotificationSummaryBatch.status == "pending",
        )
        .values(
            status="sending",
            attempt_count=NotificationSummaryBatch.attempt_count + 1,
            lease_token=token,
            lease_expires_at=get_app_now_sql_expression(lease_seconds),
            updated_at=get_app_now_sql_expression(),
            last_error_type=None,
        )
    )
    await db.commit()
    return token if result.rowcount == 1 else None


async def mark_notification_summary_sent(
    db: AsyncSession,
    *,
    batch_id: int,
    lease_token: str,
    telegram_message_id: int | None = None,
) -> bool:
    """只有持有当前租约令牌的 Worker 才能确认 sent。"""
    result = await db.execute(
        update(NotificationSummaryBatch)
        .where(
            NotificationSummaryBatch.id == batch_id,
            NotificationSummaryBatch.status == "sending",
            NotificationSummaryBatch.lease_token == lease_token,
        )
        .values(
            status="sent",
            sent_at=get_app_now_sql_expression(),
            telegram_message_id=telegram_message_id,
            lease_token=None,
            lease_expires_at=None,
            updated_at=get_app_now_sql_expression(),
            last_error_type=None,
        )
    )
    await db.commit()
    return result.rowcount == 1


async def mark_notification_summary_unknown(
    db: AsyncSession,
    *,
    batch_id: int,
    lease_token: str,
    error_type: str,
) -> bool:
    """外部发送结果不确定时终止自动重发，等待人工核实。"""
    safe_error_type = (error_type or "unknown")[:128]
    result = await db.execute(
        update(NotificationSummaryBatch)
        .where(
            NotificationSummaryBatch.id == batch_id,
            NotificationSummaryBatch.status == "sending",
            NotificationSummaryBatch.lease_token == lease_token,
        )
        .values(
            status="unknown",
            lease_token=None,
            lease_expires_at=None,
            updated_at=get_app_now_sql_expression(),
            last_error_type=safe_error_type,
        )
    )
    await db.commit()
    return result.rowcount == 1


async def reconcile_expired_notification_summary_sends(
    db: AsyncSession,
) -> int:
    """将过期 sending 标记为 unknown；绝不重新入 pending 或自动重发。"""
    # 比较和更新时间都使用数据库时钟，避免时钟漂移导致租约被提前或延后回收。
    db_now = get_app_now_sql_expression()
    result = await db.execute(
        update(NotificationSummaryBatch)
        .where(
            NotificationSummaryBatch.status == "sending",
            NotificationSummaryBatch.lease_expires_at <= db_now,
        )
        .values(
            status="unknown",
            lease_token=None,
            lease_expires_at=None,
            updated_at=db_now,
            last_error_type="lease_expired_during_send",
        )
    )
    await db.commit()
    return max(int(result.rowcount or 0), 0)
