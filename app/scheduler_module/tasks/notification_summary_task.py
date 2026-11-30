"""通知汇总定时任务入口。

hourly/daily 消费者统一使用 Redis processing 租约与 MySQL 持久化批次账本。
Telegram 发送结果不确定时进入 unknown，不自动重发，避免静默丢失或重复通知。
"""
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import AsyncSessionLocal
from app.scheduler_module.notification_summary_consumer import (
    process_notification_summary_frequency,
)
from app.scheduler_module.task_result_store import set_task_result

logger = logging.getLogger(__name__)


async def process_hourly_notifications(db: AsyncSession) -> dict[str, Any]:
    """处理每小时汇总通知。"""
    return await process_notification_summary_frequency(db, frequency="hourly")


async def process_daily_notifications(db: AsyncSession) -> dict[str, Any]:
    """处理每日汇总通知。"""
    return await process_notification_summary_frequency(db, frequency="daily")


async def _run_notification_task(*, frequency: str, task_name: str) -> None:
    logger.info("%s 开始执行", task_name)
    try:
        async with AsyncSessionLocal() as db:
            result = await process_notification_summary_frequency(db, frequency=frequency)
    except Exception as exc:
        error_msg = f"执行失败: error_type={type(exc).__name__}"
        set_task_result(task_name, error_msg)
        logger.exception("%s 执行异常: %s", task_name, error_msg)
        # 必须向调度器传播异常，否则任务锁会被错误标记为成功。
        raise

    if result["success"]:
        result_msg = (
            f"成功处理 {result['processed_clients']} 个客户，"
            f"确认发送 {result['sent_notifications']} 条汇总通知"
        )
        if result["errors"]:
            result_msg += f"，待处理/异常数: {len(result['errors'])}"
        set_task_result(task_name, result_msg)
        logger.info("%s 执行完成: %s", task_name, result_msg)
        return

    result_msg = f"处理失败: {'; '.join(result['errors'][:3]) or '未知错误'}"
    set_task_result(task_name, result_msg)
    logger.error("%s 执行失败: %s", task_name, result_msg)
    raise RuntimeError(result_msg)


async def process_hourly_notification_task() -> None:
    """每小时汇总通知任务（定时任务入口）。"""
    await _run_notification_task(
        frequency="hourly",
        task_name="通知汇总任务（每小时）",
    )


async def process_daily_notification_task() -> None:
    """每天汇总通知任务（定时任务入口）。"""
    await _run_notification_task(
        frequency="daily",
        task_name="通知汇总任务（每天）",
    )
