"""CPS 双人审批补发 Outbox Worker。

安全边界：
- 默认关闭；仅消费已审批、原决策仍 unknown 且最新人工证据确认未送达的独立 Outbox。
- 过期 processing 租约收敛为 unknown，绝不重新入队。
- 每个 attempt 最多发起一次 HTTP；任何发送后不确定结果都停车等待人工核对。
"""
from __future__ import annotations

import json
import logging
import os
import secrets
from datetime import timedelta
from typing import Optional

from sqlalchemy import or_, select

from app.core.database import AsyncSessionLocal
from app.core.utils import get_app_now_naive, get_app_now_sql_expression
from app.models.models import (
    CPSForwardDecision,
    CPSForwardReviewAudit,
    CPSForwardRetryAttempt,
    CPSForwardRetryOutbox,
    PostbackConversion,
)
from app.services.cps_retry_approval import cps_retry_attempt_matches_decision

logger = logging.getLogger(__name__)

CPS_RETRY_OUTBOX_LEASE_SECONDS = 120
CPS_RETRY_OUTBOX_RECOVERY_BATCH_SIZE = 100
CPS_RETRY_OUTBOX_DEFAULT_BATCH_SIZE = 1
CPS_RETRY_OUTBOX_MAX_BATCH_SIZE = 5


def cps_retry_outbox_worker_enabled() -> bool:
    """生产默认关闭；完成迁移、密钥/目标配置和验收后才显式开启。"""
    return os.getenv("CPS_CONTROLLED_RETRY_WORKER_ENABLED", "").strip().lower() in {
        "1", "true", "yes", "on",
    }


async def _latest_review(db, decision_id: int):
    result = await db.execute(
        select(CPSForwardReviewAudit)
        .where(CPSForwardReviewAudit.decision_id == decision_id)
        .order_by(CPSForwardReviewAudit.created_at.desc(), CPSForwardReviewAudit.id.desc())
        .limit(1)
    )
    return result.scalars().first()


async def _recover_expired_processing(db) -> int:
    """租约过期后停车；若原决策已确认 sent，则只修复 Outbox 状态，不重复发送。"""
    rows = (await db.execute(
        select(CPSForwardRetryOutbox)
        .where(
            CPSForwardRetryOutbox.status == "processing",
            or_(
                CPSForwardRetryOutbox.lease_expires_at.is_(None),
                CPSForwardRetryOutbox.lease_expires_at <= get_app_now_sql_expression(),
            ),
        )
        .order_by(CPSForwardRetryOutbox.id.asc())
        .limit(CPS_RETRY_OUTBOX_RECOVERY_BATCH_SIZE)
        .with_for_update(skip_locked=True)
    )).scalars().all()
    recovered = 0
    for outbox in rows:
        attempt = await db.scalar(
            select(CPSForwardRetryAttempt)
            .where(CPSForwardRetryAttempt.id == outbox.attempt_id)
            .with_for_update()
        )
        decision = None
        if attempt is not None:
            decision = await db.scalar(
                select(CPSForwardDecision)
                .where(CPSForwardDecision.id == attempt.decision_id)
                .with_for_update()
            )
        if decision is not None and decision.forward_status == "sent":
            outbox.status = "sent"
            if attempt is not None:
                attempt.status = "sent"
        else:
            outbox.status = "unknown"
            if attempt is not None and attempt.status == "approved":
                attempt.status = "unknown"
        outbox.lease_token = None
        outbox.lease_expires_at = None
        recovered += 1
    return recovered


async def _claim_next_outbox() -> tuple[int, int, int, str] | None:
    """只 claim 一条，确保每条任务的完整 lease 时间预算从即将发送时开始。"""
    async with AsyncSessionLocal() as db:
        await _recover_expired_processing(db)
        outbox = await db.scalar(
            select(CPSForwardRetryOutbox)
            .where(
                CPSForwardRetryOutbox.status == "pending",
                CPSForwardRetryOutbox.available_at <= get_app_now_sql_expression(),
            )
            .order_by(CPSForwardRetryOutbox.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if outbox is None:
            await db.commit()
            return None

        attempt = await db.scalar(
            select(CPSForwardRetryAttempt)
            .where(CPSForwardRetryAttempt.id == outbox.attempt_id)
            .with_for_update()
        )
        decision = None
        latest_review = None
        if attempt is not None:
            decision = await db.scalar(
                select(CPSForwardDecision)
                .where(CPSForwardDecision.id == attempt.decision_id)
                .with_for_update()
            )
            if decision is not None:
                latest_review = await _latest_review(db, decision.id)

        if not cps_retry_attempt_matches_decision(attempt, decision, latest_review):
            outbox.status = "failed"
            outbox.lease_token = None
            outbox.lease_expires_at = None
            if attempt is not None and attempt.status == "approved":
                attempt.status = "failed"
            await db.commit()
            logger.warning(
                "CPS retry Outbox preflight rejected: outbox_id=%s",
                outbox.id,
            )
            return (-1, -1, -1, "")

        token = secrets.token_hex(16)
        outbox.status = "processing"
        outbox.lease_token = token
        outbox.lease_expires_at = get_app_now_sql_expression(CPS_RETRY_OUTBOX_LEASE_SECONDS)
        outbox.dispatch_count = int(outbox.dispatch_count or 0) + 1
        claimed = (int(outbox.id), int(attempt.id), int(decision.id), token)
        await db.commit()
        return claimed


async def _find_conversion(db, decision: CPSForwardDecision) -> Optional[PostbackConversion]:
    query = select(PostbackConversion).where(
        PostbackConversion.platform == decision.platform,
        PostbackConversion.conversion_id == decision.conversion_id,
    )
    if decision.event_name:
        query = query.where(PostbackConversion.event_name == decision.event_name)
    else:
        query = query.where(
            or_(
                PostbackConversion.event_name == "",
                PostbackConversion.event_name.is_(None),
            )
        )
    rows = (await db.execute(query.order_by(PostbackConversion.id.asc()).limit(2))).scalars().all()
    # 多条候选说明历史身份不唯一，必须停车，不能猜测金额/点击归因来源。
    return rows[0] if len(rows) == 1 else None


async def _finalize_outbox(
    *,
    outbox_id: int,
    attempt_id: int,
    lease_token: str,
    outcome: str,
) -> bool:
    """只允许持有原 lease token 的 Worker 完成；丢失租约的旧 Worker 不得覆盖状态。"""
    if outcome not in {"sent", "failed", "unknown"}:
        raise ValueError("unsupported CPS retry outbox outcome")
    async with AsyncSessionLocal() as db:
        outbox = await db.scalar(
            select(CPSForwardRetryOutbox)
            .where(
                CPSForwardRetryOutbox.id == outbox_id,
                CPSForwardRetryOutbox.attempt_id == attempt_id,
                CPSForwardRetryOutbox.status == "processing",
                CPSForwardRetryOutbox.lease_token == lease_token,
            )
            .with_for_update()
        )
        if outbox is None:
            await db.rollback()
            return False
        attempt = await db.scalar(
            select(CPSForwardRetryAttempt)
            .where(CPSForwardRetryAttempt.id == attempt_id)
            .with_for_update()
        )
        if attempt is None:
            await db.rollback()
            return False
        outbox.status = outcome
        attempt.status = outcome
        outbox.lease_token = None
        outbox.lease_expires_at = None
        await db.commit()
        return True


async def _decision_is_sent(decision_id: int) -> bool:
    async with AsyncSessionLocal() as db:
        decision = await db.get(CPSForwardDecision, decision_id)
        return bool(decision and decision.forward_status == "sent")


async def _process_claimed_outbox(
    outbox_id: int,
    attempt_id: int,
    decision_id: int,
    lease_token: str,
) -> str:
    """重新复核租约/证据后调用专用 CPS Forwarder；不触碰普通队列。"""
    from app.core.postback.forwarder import PostbackForwarder

    async with AsyncSessionLocal() as db:
        outbox = await db.scalar(
            select(CPSForwardRetryOutbox)
            .where(
                CPSForwardRetryOutbox.id == outbox_id,
                CPSForwardRetryOutbox.attempt_id == attempt_id,
                CPSForwardRetryOutbox.status == "processing",
                CPSForwardRetryOutbox.lease_token == lease_token,
                CPSForwardRetryOutbox.lease_expires_at > get_app_now_sql_expression(),
            )
            .with_for_update()
        )
        attempt = await db.scalar(
            select(CPSForwardRetryAttempt)
            .where(CPSForwardRetryAttempt.id == attempt_id)
            .with_for_update()
        )
        decision = await db.scalar(
            select(CPSForwardDecision)
            .where(CPSForwardDecision.id == decision_id)
            .with_for_update()
        )
        latest_review = await _latest_review(db, decision_id)
        if (
            outbox is None
            or attempt is None
            or decision is None
            or attempt.decision_id != decision_id
            or not cps_retry_attempt_matches_decision(attempt, decision, latest_review)
        ):
            await db.rollback()
            return "failed"

        conversion = await _find_conversion(db, decision)
        if conversion is None:
            # 发送前无法唯一还原原转化源，确定没有发出 HTTP，可标记 failed。
            await db.rollback()
            return "failed"

        publisher_id = int(decision.publisher_id)
        await db.commit()

        # Forwarder 会再次锁定并核验 attempt/outbox/token，普通 Worker 仍无法处理 unknown。
        result = await PostbackForwarder.forward_to_publisher(
            conversion=conversion,
            db=db,
            target_publisher_id=publisher_id,
            cps_decision_id=decision_id,
            cps_retry_attempt_id=attempt_id,
            cps_retry_lease_token=lease_token,
        )
        await db.commit()
        if result is None:
            return "failed"

    return "sent" if await _decision_is_sent(decision_id) else "unknown"


async def process_cps_retry_outbox_batch(
    *,
    batch_size: int = CPS_RETRY_OUTBOX_DEFAULT_BATCH_SIZE,
) -> dict[str, int]:
    """消费经双人审批的补发 Outbox；默认关闭，未知结果绝不自动重试。"""
    if batch_size < 1 or batch_size > CPS_RETRY_OUTBOX_MAX_BATCH_SIZE:
        raise ValueError(
            f"batch_size must be between 1 and {CPS_RETRY_OUTBOX_MAX_BATCH_SIZE}"
        )
    stats = {
        "enabled": 1 if cps_retry_outbox_worker_enabled() else 0,
        "claimed": 0,
        "sent": 0,
        "failed": 0,
        "unknown": 0,
        "expired_parked": 0,
        "lease_lost": 0,
    }
    if not stats["enabled"]:
        return stats

    for _ in range(batch_size):
        claim = await _claim_next_outbox()
        if claim is None:
            break
        outbox_id, attempt_id, decision_id, token = claim
        if outbox_id < 0:
            stats["failed"] += 1
            continue
        stats["claimed"] += 1
        try:
            outcome = await _process_claimed_outbox(
                outbox_id, attempt_id, decision_id, token
            )
        except Exception as exc:
            # 发送调用抛错时无法证明下游未处理；除非数据库已持久化 sent，否则停车 unknown。
            logger.warning(
                "CPS retry Outbox dispatch uncertain: outbox_id=%s error_type=%s",
                outbox_id,
                type(exc).__name__,
            )
            outcome = "sent" if await _decision_is_sent(decision_id) else "unknown"

        finalized = await _finalize_outbox(
            outbox_id=outbox_id,
            attempt_id=attempt_id,
            lease_token=token,
            outcome=outcome,
        )
        if not finalized:
            stats["lease_lost"] += 1
        else:
            stats[outcome] += 1

    return stats
