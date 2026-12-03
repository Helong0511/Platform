"""CPS 双人审批补发 Outbox Worker。

安全边界：
- 默认关闭；只消费双人审批通过、原决策仍 unknown 且最近证据确认未送达的独立 Outbox。
- 所有状态锁按 decision -> attempt -> outbox 顺序获取，避免与人工核对/审批形成死锁。
- 过期 processing 租约收敛为 unknown（若原决策已持久化 sent 则修复为 sent），绝不重新入队。
- 每个 attempt 最多发起一次 HTTP；发送后不确定结果停车等待人工核对。
"""
from __future__ import annotations

import logging
import os
import secrets

from sqlalchemy import func, or_, select

from app.core.database import AsyncSessionLocal
from app.core.utils import get_app_now_sql_expression
from app.models.models import (
    CPSForwardDecision,
    CPSForwardReviewAudit,
    CPSForwardRetryAttempt,
    CPSForwardRetryAudit,
    CPSForwardRetryOutbox,
    PostbackConversion,
)
from app.services.cps_retry_approval import cps_retry_attempt_matches_decision

logger = logging.getLogger(__name__)

CPS_RETRY_OUTBOX_LEASE_SECONDS = 120
CPS_RETRY_OUTBOX_RECOVERY_BATCH_SIZE = 100
CPS_RETRY_OUTBOX_DEFAULT_BATCH_SIZE = 1
CPS_RETRY_OUTBOX_MAX_BATCH_SIZE = 5
_PROCESS_WORKER_NONCE = secrets.token_hex(8)


def _worker_lease_owner() -> str:
    configured = os.getenv("CPS_CONTROLLED_RETRY_WORKER_ID", "").strip()
    candidate = configured or f"worker-{os.getpid()}-{_PROCESS_WORKER_NONCE}"
    if not (1 <= len(candidate) <= 128) or any(ord(ch) < 33 or ord(ch) > 126 for ch in candidate):
        candidate = f"worker-{os.getpid()}"
    return candidate


def cps_retry_outbox_worker_enabled() -> bool:
    """生产默认关闭；完成迁移、凭据/目标配置和验收后才显式开启。"""
    return os.getenv("CPS_CONTROLLED_RETRY_WORKER_ENABLED", "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def cps_retry_outbox_recovery_only_enabled() -> bool:
    """允许运维只恢复过期租约，不认领/发送新的 pending Outbox。"""
    return os.getenv("CPS_CONTROLLED_RETRY_OUTBOX_RECOVERY_ONLY", "").strip().lower() in {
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


async def _recover_expired_processing(db) -> tuple[int, int]:
    """按 decision -> attempt -> outbox 顺序恢复过期租约，不重新发送。"""
    candidates = (await db.execute(
        select(CPSForwardRetryOutbox.id, CPSForwardRetryOutbox.attempt_id)
        .where(
            CPSForwardRetryOutbox.status == "processing",
            or_(
                CPSForwardRetryOutbox.lease_token.is_(None),
                func.length(CPSForwardRetryOutbox.lease_token) != 32,
                CPSForwardRetryOutbox.lease_owner.is_(None),
                CPSForwardRetryOutbox.fencing_epoch <= 0,
                CPSForwardRetryOutbox.heartbeat_at.is_(None),
                CPSForwardRetryOutbox.lease_expires_at.is_(None),
                CPSForwardRetryOutbox.lease_expires_at <= get_app_now_sql_expression(),
                CPSForwardRetryOutbox.dispatch_deadline_at.is_(None),
                CPSForwardRetryOutbox.dispatch_deadline_at <= get_app_now_sql_expression(),
            ),
        )
        .order_by(CPSForwardRetryOutbox.id.asc())
        .limit(CPS_RETRY_OUTBOX_RECOVERY_BATCH_SIZE)
    )).all()
    sent_count = 0
    unknown_count = 0

    for outbox_id, attempt_id in candidates:
        attempt_preview = await db.get(CPSForwardRetryAttempt, attempt_id)
        if attempt_preview is None:
            continue
        decision = await db.scalar(
            select(CPSForwardDecision)
            .where(CPSForwardDecision.id == attempt_preview.decision_id)
            .with_for_update(skip_locked=True)
        )
        if decision is None:
            continue
        attempt = await db.scalar(
            select(CPSForwardRetryAttempt)
            .where(CPSForwardRetryAttempt.id == attempt_id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if attempt is None:
            continue
        outbox = await db.scalar(
            select(CPSForwardRetryOutbox)
            .where(
                CPSForwardRetryOutbox.id == outbox_id,
                CPSForwardRetryOutbox.status == "processing",
                or_(
                    CPSForwardRetryOutbox.lease_token.is_(None),
                    func.length(CPSForwardRetryOutbox.lease_token) != 32,
                    CPSForwardRetryOutbox.lease_owner.is_(None),
                    CPSForwardRetryOutbox.fencing_epoch <= 0,
                    CPSForwardRetryOutbox.heartbeat_at.is_(None),
                    CPSForwardRetryOutbox.lease_expires_at.is_(None),
                    CPSForwardRetryOutbox.lease_expires_at <= get_app_now_sql_expression(),
                    CPSForwardRetryOutbox.dispatch_deadline_at.is_(None),
                    CPSForwardRetryOutbox.dispatch_deadline_at <= get_app_now_sql_expression(),
                ),
            )
            .with_for_update(skip_locked=True)
        )
        if outbox is None:
            continue

        if decision.forward_status == "sent":
            outbox.status = "sent"
            attempt.status = "sent"
            sent_count += 1
            audit_action = "sent"
            audit_reason = "租约过期恢复时原决策已持久化 sent；仅修复 Outbox，不重复发送"
        else:
            outbox.status = "unknown"
            attempt.status = "unknown"
            unknown_count += 1
            audit_action = "lease_expired"
            audit_reason = "processing 租约过期，已停车 unknown；需要人工核对下游"
        db.add(CPSForwardRetryAudit(
            attempt_id=attempt.id,
            actor_user_id=None,
            actor_type="system",
            action=audit_action,
            reason=audit_reason,
        ))
        outbox.lease_token = None
        outbox.lease_owner = None
        outbox.lease_expires_at = None
        outbox.heartbeat_at = None
        outbox.dispatch_deadline_at = None

    return sent_count, unknown_count


async def _claim_next_outbox() -> tuple[int, int, int, str, str, int] | None:
    """每次只 claim 一条；先锁 decision，再锁 attempt/outbox。"""
    async with AsyncSessionLocal() as db:
        candidates = (await db.execute(
            select(CPSForwardRetryOutbox.id, CPSForwardRetryOutbox.attempt_id)
            .where(
                CPSForwardRetryOutbox.status == "pending",
                CPSForwardRetryOutbox.available_at <= get_app_now_sql_expression(),
            )
            .order_by(CPSForwardRetryOutbox.id.asc())
            .limit(20)
        )).all()

        for outbox_id, attempt_id in candidates:
            attempt_preview = await db.get(CPSForwardRetryAttempt, attempt_id)
            if attempt_preview is None:
                continue
            decision = await db.scalar(
                select(CPSForwardDecision)
                .where(CPSForwardDecision.id == attempt_preview.decision_id)
                .with_for_update(skip_locked=True)
            )
            if decision is None:
                continue
            attempt = await db.scalar(
                select(CPSForwardRetryAttempt)
                .where(CPSForwardRetryAttempt.id == attempt_id)
                .with_for_update(skip_locked=True)
            )
            if attempt is None:
                continue
            outbox = await db.scalar(
                select(CPSForwardRetryOutbox)
                .where(
                    CPSForwardRetryOutbox.id == outbox_id,
                    CPSForwardRetryOutbox.status == "pending",
                    CPSForwardRetryOutbox.available_at <= get_app_now_sql_expression(),
                )
                .with_for_update(skip_locked=True)
            )
            if outbox is None:
                continue

            latest_review = await _latest_review(db, decision.id)
            if int(outbox.dispatch_count or 0) != 0:
                outbox.status = "unknown"
                outbox.lease_token = None
                outbox.lease_owner = None
                outbox.lease_expires_at = None
                outbox.heartbeat_at = None
                outbox.dispatch_deadline_at = None
                attempt.status = "unknown"
                db.add(CPSForwardRetryAudit(
                    attempt_id=attempt.id,
                    actor_user_id=None,
                    actor_type="system",
                    action="unknown",
                    reason="attempt 已有 dispatch_count；拒绝第二次 HTTP，转人工核对",
                ))
                await db.commit()
                return (-2, -1, -1, "", "", 0)
            if not cps_retry_attempt_matches_decision(attempt, decision, latest_review):
                outbox.status = "failed"
                outbox.lease_token = None
                outbox.lease_owner = None
                outbox.lease_expires_at = None
                outbox.heartbeat_at = None
                outbox.dispatch_deadline_at = None
                if attempt.status in {"approved", "awaiting_approval"}:
                    attempt.status = "failed"
                db.add(CPSForwardRetryAudit(
                    attempt_id=attempt.id,
                    actor_user_id=None,
                    actor_type="system",
                    action="failed",
                    reason="发送前校验失败；未发起 HTTP 请求",
                ))
                await db.commit()
                logger.warning("CPS retry Outbox preflight rejected: outbox_id=%s", outbox_id)
                return (-1, -1, -1, "", "", 0)

            token = secrets.token_hex(16)
            owner = _worker_lease_owner()
            epoch = int(outbox.fencing_epoch or 0) + 1
            if epoch > 9223372036854775807:
                outbox.status = "unknown"
                outbox.lease_token = None
                outbox.lease_owner = None
                outbox.lease_expires_at = None
                outbox.heartbeat_at = None
                outbox.dispatch_deadline_at = None
                attempt.status = "unknown"
                db.add(CPSForwardRetryAudit(
                    attempt_id=attempt.id,
                    actor_user_id=None,
                    actor_type="system",
                    action="unknown",
                    reason="fencing epoch 达到安全上限；拒绝继续领取并停车人工处理",
                ))
                await db.commit()
                return (-2, -1, -1, "", "", 0)
            outbox.status = "processing"
            outbox.lease_token = token
            outbox.lease_owner = owner
            outbox.fencing_epoch = epoch
            outbox.heartbeat_at = get_app_now_sql_expression()
            outbox.lease_expires_at = get_app_now_sql_expression(CPS_RETRY_OUTBOX_LEASE_SECONDS)
            outbox.dispatch_deadline_at = get_app_now_sql_expression(CPS_RETRY_OUTBOX_LEASE_SECONDS)
            outbox.dispatch_count = int(outbox.dispatch_count or 0) + 1
            claimed = (int(outbox.id), int(attempt.id), int(decision.id), token, owner, epoch)
            await db.commit()
            return claimed

        await db.commit()
        return None


async def _find_conversion(db, decision: CPSForwardDecision) -> PostbackConversion | None:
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


async def _process_claimed_outbox(
    outbox_id: int,
    attempt_id: int,
    decision_id: int,
    lease_token: str,
    lease_owner: str,
    fencing_epoch: int,
) -> str:
    """发送前按统一锁顺序复核；HTTP 由原 CPS Forwarder 执行。"""
    from app.core.postback.forwarder import PostbackForwarder

    async with AsyncSessionLocal() as db:
        decision = await db.scalar(
            select(CPSForwardDecision)
            .where(CPSForwardDecision.id == decision_id)
            .with_for_update()
        )
        attempt = await db.scalar(
            select(CPSForwardRetryAttempt)
            .where(CPSForwardRetryAttempt.id == attempt_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        outbox = await db.scalar(
            select(CPSForwardRetryOutbox)
            .where(
                CPSForwardRetryOutbox.id == outbox_id,
                CPSForwardRetryOutbox.attempt_id == attempt_id,
                CPSForwardRetryOutbox.status == "processing",
                CPSForwardRetryOutbox.lease_token == lease_token,
                CPSForwardRetryOutbox.lease_owner == lease_owner,
                CPSForwardRetryOutbox.fencing_epoch == fencing_epoch,
                CPSForwardRetryOutbox.lease_expires_at > get_app_now_sql_expression(),
                CPSForwardRetryOutbox.dispatch_deadline_at > get_app_now_sql_expression(),
            )
            .with_for_update()
        )
        latest_review = await _latest_review(db, decision_id)
        if outbox is not None and int(outbox.dispatch_count or 0) != 1:
            await db.rollback()
            return "unknown"
        if (
            decision is None
            or attempt is None
            or outbox is None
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

        # Forwarder 会再次锁 decision -> attempt -> outbox/token；普通 Worker 仍无法处理 unknown。
        result = await PostbackForwarder.forward_to_publisher(
            conversion=conversion,
            db=db,
            target_publisher_id=publisher_id,
            cps_decision_id=decision_id,
            cps_retry_attempt_id=attempt_id,
            cps_retry_lease_token=lease_token,
            cps_retry_lease_owner=lease_owner,
            cps_retry_fencing_epoch=fencing_epoch,
        )
        await db.commit()
        if result is None:
            return "failed"

    return "sent" if await _decision_is_sent(decision_id) else "unknown"


async def _decision_is_sent(decision_id: int) -> bool:
    async with AsyncSessionLocal() as db:
        decision = await db.get(CPSForwardDecision, decision_id)
        return bool(decision and decision.forward_status == "sent")


async def _finalize_outbox(
    *,
    outbox_id: int,
    attempt_id: int,
    lease_token: str,
    lease_owner: str,
    fencing_epoch: int,
    outcome: str,
) -> bool:
    """只允许持有原 lease token 且 lease 未过期的 Worker 完成。"""
    if outcome not in {"sent", "failed", "unknown"}:
        raise ValueError("unsupported CPS retry outbox outcome")
    async with AsyncSessionLocal() as db:
        attempt_preview = await db.get(CPSForwardRetryAttempt, attempt_id)
        if attempt_preview is None:
            await db.rollback()
            return False
        decision = await db.scalar(
            select(CPSForwardDecision)
            .where(CPSForwardDecision.id == attempt_preview.decision_id)
            .with_for_update()
        )
        if decision is None:
            await db.rollback()
            return False
        attempt = await db.scalar(
            select(CPSForwardRetryAttempt)
            .where(CPSForwardRetryAttempt.id == attempt_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        outbox = await db.scalar(
            select(CPSForwardRetryOutbox)
            .where(
                CPSForwardRetryOutbox.id == outbox_id,
                CPSForwardRetryOutbox.attempt_id == attempt_id,
                CPSForwardRetryOutbox.status == "processing",
                CPSForwardRetryOutbox.lease_token == lease_token,
                CPSForwardRetryOutbox.lease_owner == lease_owner,
                CPSForwardRetryOutbox.fencing_epoch == fencing_epoch,
                CPSForwardRetryOutbox.lease_expires_at > get_app_now_sql_expression(),
                CPSForwardRetryOutbox.dispatch_deadline_at > get_app_now_sql_expression(),
            )
            .with_for_update()
        )
        if attempt is None or outbox is None:
            await db.rollback()
            return False
        if decision.forward_status == "sent":
            outcome = "sent"
        outbox.status = outcome
        attempt.status = outcome
        audit_reason = {
            "sent": "受控补发已完成，原 CPS 决策已持久化 sent",
            "failed": "发送前条件不满足或原转化源无法唯一还原；未发起 HTTP 请求",
            "unknown": "发送结果无法确定，已停车并要求人工核对下游",
        }[outcome]
        db.add(CPSForwardRetryAudit(
            attempt_id=attempt.id,
            actor_user_id=None,
            actor_type="system",
            action=outcome,
            reason=audit_reason,
        ))
        outbox.lease_token = None
        outbox.lease_owner = None
        outbox.lease_expires_at = None
        outbox.heartbeat_at = None
        outbox.dispatch_deadline_at = None
        await db.commit()
        return True


async def process_cps_retry_outbox_batch(
    *,
    batch_size: int = CPS_RETRY_OUTBOX_DEFAULT_BATCH_SIZE,
) -> dict[str, int]:
    """消费双人审批 Outbox；默认关闭，unknown 永不自动重试。"""
    if batch_size < 1 or batch_size > CPS_RETRY_OUTBOX_MAX_BATCH_SIZE:
        raise ValueError(f"batch_size must be between 1 and {CPS_RETRY_OUTBOX_MAX_BATCH_SIZE}")
    stats = {
        "enabled": 1 if cps_retry_outbox_worker_enabled() else 0,
        "recovery_only": 1 if cps_retry_outbox_recovery_only_enabled() else 0,
        "claimed": 0,
        "sent": 0,
        "failed": 0,
        "unknown": 0,
        "expired_parked": 0,
        "lease_lost": 0,
    }
    if not stats["enabled"] and not stats["recovery_only"]:
        return stats

    async with AsyncSessionLocal() as db:
        recovered_sent, recovered_unknown = await _recover_expired_processing(db)
        await db.commit()
    stats["sent"] += recovered_sent
    stats["unknown"] += recovered_unknown
    stats["expired_parked"] += recovered_unknown
    if not stats["enabled"]:
        return stats

    for _ in range(batch_size):
        claim = await _claim_next_outbox()
        if claim is None:
            break
        outbox_id, attempt_id, decision_id, token, owner, epoch = claim
        if outbox_id == -2:
            stats["unknown"] += 1
            continue
        if outbox_id < 0:
            stats["failed"] += 1
            continue
        stats["claimed"] += 1
        try:
            outcome = await _process_claimed_outbox(
                outbox_id, attempt_id, decision_id, token, owner, epoch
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
            lease_owner=owner,
            fencing_epoch=epoch,
            outcome=outcome,
        )
        if not finalized:
            stats["lease_lost"] += 1
        else:
            stats[outcome] += 1

    return stats
