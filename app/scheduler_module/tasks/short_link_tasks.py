"""
短链接相关定时任务模块。

功能说明：
- 将 Redis 中的点击计数同步回 short_links.click_count 字段
- 调度 clicks_batch_processor 消费点击队列

在系统中的位置：
- 与短链接高并发写入链路配合，保证 DB 计数最终一致

注意事项：
1. 同步频率与 Redis 计数器实现匹配，避免覆盖更新的计数
2. 短链大量活跃时监控任务耗时，必要时拆分同步与队列处理 Cron
"""
import logging

from app.core.database import AsyncSessionLocal
from app.core.short_link_click_counter import (
    ClickCounterSyncSkipped,
    sync_click_counts_to_db,
)
from app.scheduler_module.tasks.clicks_batch_processor import process_clicks_queue
from app.models.models import ShortLink
from app.scheduler_module.task_result_store import set_task_result
from app.services.short_link_cache_invalidation_outbox import enqueue_short_link_cache_invalidation
from sqlalchemy import update, select, and_, exists

logger = logging.getLogger(__name__)

TASK_SYNC_CLICKS = "短链接点击次数同步"
TASK_PROCESS_QUEUE = "点击记录队列批量处理"
TASK_OPEN_LINKS = "每日打开短链接"


async def sync_short_link_clicks_task():
    """
    同步短链接点击次数到数据库
    每5分钟执行一次（cron 见 task_config），将 Redis 中的点击次数批量更新到数据库
    """
    synced_count = 0
    try:
        logger.info("开始执行短链接点击次数同步任务...")
        async with AsyncSessionLocal() as db:
            synced_count = await sync_click_counts_to_db(db)
            if isinstance(synced_count, ClickCounterSyncSkipped):
                logger.info("短链接点击次数同步正常跳过: reason=%s", synced_count.reason)
                set_task_result(TASK_SYNC_CLICKS, f"正常跳过: {synced_count.reason}")
                return
            if synced_count > 0:
                logger.info("短链接点击次数同步成功: 更新了 %s 条记录", synced_count)
            else:
                logger.debug("短链接点击次数同步完成: 没有待同步的计数器")
        set_task_result(TASK_SYNC_CLICKS, f"执行成功: 同步 {synced_count} 条")
        logger.debug("短链接点击次数同步任务执行成功")
    except Exception as e:
        # 失败状态覆盖上一次成功结果，避免运维界面继续显示陈旧成功。
        set_task_result(TASK_SYNC_CLICKS, f"执行失败: {type(e).__name__}")
        logger.error(
            "短链接点击次数同步任务执行失败: error_type=%s",
            type(e).__name__,
        )
        raise


async def process_clicks_queue_task():
    """
    批量处理点击记录队列（高并发优化）。
    通过调度器分布式锁保证单消费者；任务内部最多运行 30 秒。
    """
    try:
        result = await process_clicks_queue()
        summary = (
            f"处理={result.get('processed', 0)}, "
            f"插入={result.get('inserted', 0)}, "
            f"重复跳过={result.get('deduplicated', 0)}, "
            f"失败={result.get('failed', 0)}, "
            f"ACK失败={result.get('ack_failed', 0)}, "
            f"主队列={result.get('queue_remaining', 0)}, "
            f"处理中={result.get('processing_remaining', 0)}, "
            f"死信={result.get('dead_letter', 0)}"
        )
        if result.get('failed', 0) or result.get('ack_failed', 0) or result.get('dead_letter', 0):
            logger.warning("点击队列处理存在失败/死信: %s", summary)
        elif result.get('processed', 0):
            logger.info("点击队列处理完成: %s", summary)
        if (
            result.get("failed", 0)
            or result.get("ack_failed", 0)
            or result.get("processing_remaining", 0)
        ):
            # processing 中仍有消息意味着 ACK 或死信迁移可能未完成，必须交由恢复流程核查。
            raise RuntimeError(
                "点击队列本轮未完全成功: "
                f"处理失败={result.get('failed', 0)}, "
                f"ACK失败={result.get('ack_failed', 0)}, "
                f"处理中残留={result.get('processing_remaining', 0)}；"
                f"队列状态: {summary}"
            )
        if result.get("skipped"):
            set_task_result(
                TASK_PROCESS_QUEUE,
                f"正常跳过（当前配置不落库）: 丢弃={result.get('drained', 0)}, {summary}",
            )
        elif result.get("dead_letter", 0):
            # 死信已从主处理链路隔离，不应盲目重试；但必须明确提示人工核查，不能显示普通成功。
            set_task_result(
                TASK_PROCESS_QUEUE,
                f"完成待核查（存在死信）: {summary}",
            )
        else:
            set_task_result(TASK_PROCESS_QUEUE, f"执行完成: {summary}")
    except Exception as e:
        # 失败状态必须覆盖旧的成功状态，避免运维界面误报本轮执行成功。
        set_task_result(TASK_PROCESS_QUEUE, f"执行失败: {type(e).__name__}")
        logger.error(
            "点击队列批量处理任务执行失败: error_type=%s",
            type(e).__name__,
            exc_info=True,
        )
        raise


async def open_closed_short_links_task():
    """
    每日自动打开因 Cap 超限关闭的短链接。
    仅当关联 Offer 仍激活且 Cap 有余量时才重新打开。
    """
    opened = 0
    try:
        logger.info("开始执行每日打开短链接任务...")
        async with AsyncSessionLocal() as db:
            from app.core.cap import check_cap
            from app.models.models import Offer

            active_offer_subquery = exists(
                select(Offer.id)
                .where(
                    and_(
                        Offer.id == ShortLink.offer_id,
                        Offer.is_active == True,
                        Offer.status == 'Active'
                    )
                )
            )

            result = await db.execute(
                select(ShortLink.id, ShortLink.offer_id, ShortLink.channel_id, ShortLink.short_code)
                .where(
                    and_(
                        ShortLink.is_active == False,
                        active_offer_subquery,
                    )
                )
            )
            candidates = result.all()

            for sl_id, offer_id, channel_id, short_code in candidates:
                if not offer_id:
                    continue
                cap_ok, _ = await check_cap(
                    db=db,
                    offer_id=offer_id,
                    publisher_id=channel_id,
                )
                if not cap_ok:
                    continue
                await db.execute(
                    update(ShortLink)
                    .where(ShortLink.id == sl_id)
                    .values(is_active=True)
                )
                # 定时自动重新启用也必须与失效事件同事务提交，不能绕过短链接缓存 Outbox。
                await enqueue_short_link_cache_invalidation(db, short_code, flush=False)
                opened += 1

            if opened > 0:
                await db.flush()
            await db.commit()
            if opened > 0:
                logger.info(f"✅ 成功打开 {opened} 个短链接（Cap 有余量）")
            else:
                logger.debug("ℹ️ 没有需要打开的短链接")

        set_task_result(TASK_OPEN_LINKS, f"执行成功: 打开 {opened} 个短链接")
        logger.debug("每日打开短链接任务执行成功")
    except Exception as e:
        logger.error(f"❌ 每日打开短链接任务执行失败: {e}", exc_info=True)
        raise
