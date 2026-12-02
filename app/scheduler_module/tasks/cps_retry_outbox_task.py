"""CPS 双人审批补发 Outbox 定时任务。"""
import logging
from datetime import datetime, timezone

from app.scheduler_module.task_names import CPS_CONTROLLED_RETRY_OUTBOX_TASK_NAME
from app.scheduler_module.task_result_store import set_task_result
from app.services.cps_retry_outbox_worker import process_cps_retry_outbox_batch

logger = logging.getLogger(__name__)


async def process_cps_retry_outbox_task():
    """每分钟检查一次；未显式开启环境开关时只报告 disabled，不触发发送。"""
    started = datetime.now(timezone.utc)
    try:
        stats = await process_cps_retry_outbox_batch(batch_size=1)
        duration = (datetime.now(timezone.utc) - started).total_seconds()
        message = (
            f"enabled={stats['enabled']} recovery_only={stats['recovery_only']} claimed={stats['claimed']} "
            f"sent={stats['sent']} failed={stats['failed']} "
            f"unknown={stats['unknown']} expired_parked={stats['expired_parked']} "
            f"lease_lost={stats['lease_lost']} duration={duration:.2f}s"
        )
        set_task_result(CPS_CONTROLLED_RETRY_OUTBOX_TASK_NAME, message)
        if stats["unknown"] or stats["failed"] or stats["lease_lost"]:
            logger.warning("CPS 受控补发 Outbox：%s", message)
        else:
            logger.info("CPS 受控补发 Outbox：%s", message)
        return stats
    except Exception as exc:
        set_task_result(
            CPS_CONTROLLED_RETRY_OUTBOX_TASK_NAME,
            f"执行失败：{type(exc).__name__}",
        )
        logger.error(
            "CPS 受控补发 Outbox 任务失败：error_type=%s",
            type(exc).__name__,
        )
        raise
