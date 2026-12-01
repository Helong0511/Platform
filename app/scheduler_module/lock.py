"""
定时任务分布式锁模块。

功能说明：
- 基于 ``scheduled_tasks`` 表行锁实现跨进程互斥
- ``acquire_task_lock`` / ``release_task_lock`` 包裹任务执行，超时自动释放

在系统中的位置：
- 被 ``scheduler.execute_task_with_lock`` 调用

注意事项：
1. 锁标识包含 host+pid，防止僵尸锁；异常退出在 fencing 完成前必须人工核实后恢复；禁止仅凭超时自动抢占
2. 任务执行时间超过 DEFAULT_TIMEOUT_SECONDS 可能导致锁被误释放，须合理设置超时
"""
import asyncio
import logging
import os
import socket
from datetime import datetime
from typing import Optional

import pytz
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db_errors import is_database_unreachable_error, is_duplicate_entry_error
from app.core.database import AsyncSessionLocal
from app.core.utils import get_app_now_naive, get_app_now_sql_expression
from app.models.models import ScheduledTask

logger = logging.getLogger(__name__)

# 常量配置
DEFAULT_TIMEOUT_SECONDS = 300  # 默认超时时间（秒）
MAX_ERROR_MESSAGE_LENGTH = 1000  # 错误信息最大长度
_REDIS_LOCK_PREFIX = "scheduler:redis_lock:"

# 主机名在模块加载时计算即可；进程 ID 必须在运行时获取（Gunicorn preload/fork 后不能缓存）
CURRENT_HOST = socket.gethostname()


def get_current_pid() -> int:
    """获取当前进程 ID（勿使用模块级缓存，fork 后会变成 master PID）"""
    return os.getpid()


async def acquire_redis_scheduler_lock(task_name: str, ttl_seconds: Optional[int] = None) -> Optional[str]:
    """
    Redis SET NX EX 分布式锁（与 MySQL 行锁互补，防多节点重复触发）。

    Returns:
        锁 token（释放时校验）；获取失败返回 None。
    """
    import uuid

    from app.core.config import settings
    from app.core.redis_client import get_redis_client

    try:
        # 客户端初始化本身也可能因连接池/配置/网络异常失败；
        # 必须与 SET 异常采用相同的 MySQL 锁降级策略。
        redis = await get_redis_client()
        if not redis:
            # Redis 不可用时不阻断：仍靠 MySQL 行锁
            return "noop-no-redis"

        ttl = int(ttl_seconds or getattr(settings, "SCHEDULER_REDIS_LOCK_TTL", DEFAULT_TIMEOUT_SECONDS))
        token = f"{CURRENT_HOST}:{get_current_pid()}:{uuid.uuid4().hex}"
        key = f"{_REDIS_LOCK_PREFIX}{task_name}"
        ok = await redis.set(key, token, nx=True, ex=max(30, ttl))
        if not ok:
            return None
        return token
    except Exception as exc:
        logger.warning("获取 Redis 调度锁失败（回退仅 MySQL）: task=%s error_type=%s", task_name, type(exc).__name__)
        return "noop-redis-error"


async def release_redis_scheduler_lock(task_name: str, token: Optional[str]) -> None:
    """释放 Redis 调度锁（仅持有者可删）。"""
    if not token or token.startswith("noop-"):
        return
    from app.core.redis_client import get_redis_client

    try:
        redis = await get_redis_client()
        if not redis:
            return
        key = f"{_REDIS_LOCK_PREFIX}{task_name}"
        # Lua：比对 token 后删除，避免误删他人锁
        script = """
        if redis.call('GET', KEYS[1]) == ARGV[1] then
            return redis.call('DEL', KEYS[1])
        end
        return 0
        """
        await redis.eval(script, 1, key, token)
    except Exception as exc:
        # 释放失败时依靠 TTL 自动过期；不能让清理异常覆盖任务结果或中断跳过路径。
        logger.warning("释放 Redis 调度锁失败，将等待租约到期: task=%s error_type=%s", task_name, type(exc).__name__)

# 时区配置（从统一配置读取）
UTC_TZ = pytz.UTC
APP_TIMEZONE = pytz.timezone(settings.TIMEZONE)  # 应用时区（用于显示和调度器）
# 保持向后兼容的别名
CHINA_TZ = APP_TIMEZONE


def _last_run_app_naive(last_run_time) -> Optional[object]:
    """将 last_run_time 转为应用时区的 naive datetime。"""
    if last_run_time is None:
        return None
    if last_run_time.tzinfo is None:
        return last_run_time
    return last_run_time.astimezone(APP_TIMEZONE).replace(tzinfo=None)


async def _select_task_for_update(
    db: AsyncSession,
    task_name: str,
) -> Optional[ScheduledTask]:
    """按 task_name 加行锁查询（不按 is_active 过滤，避免误判记录不存在）。"""
    result = await db.execute(
        select(ScheduledTask)
        .where(ScheduledTask.task_name == task_name)
        .with_for_update(of=ScheduledTask)
    )
    return result.scalar_one_or_none()


async def _load_or_create_task_record(
    db: AsyncSession,
    task_name: str,
) -> Optional[ScheduledTask]:
    """
    加载任务记录；不存在时尝试创建。

    并发插入冲突时回滚并重新 SELECT，避免 Duplicate entry 导致任务被跳过。
    """
    task_record = await _select_task_for_update(db, task_name)
    if task_record is not None:
        return task_record

    db.add(
        ScheduledTask(
            task_name=task_name,
            is_running=False,
            run_count=0,
            success_count=0,
            error_count=0,
            is_active=True,
        )
    )
    try:
        await db.flush()
    except Exception as exc:
        if not is_duplicate_entry_error(exc):
            raise
        logger.debug("任务 '%s' 并发创建记录冲突，改为加载已有行", task_name)
        await db.rollback()
        return await _select_task_for_update(db, task_name)

    return await _select_task_for_update(db, task_name)


def _resolve_stale_running_lock(
    task_record: ScheduledTask,
    task_name: str,
    timeout_seconds: int,
    *,
    now: datetime,
) -> bool:
    """
    处理 is_running 状态。

    返回 True 表示可继续抢占锁；False 表示其他进程仍在执行且未超时。
    """
    if not task_record.is_running:
        return True

    last_run_app = _last_run_app_naive(task_record.last_run_time)
    if last_run_app is not None:
        now_app = _last_run_app_naive(now)
        if now_app is None:
            return False
        time_diff = (now_app - last_run_app).total_seconds()
        if time_diff > timeout_seconds:
            # 超过阈值只能证明任务记录陈旧，不能证明旧 Worker 已退出。
            # 旧协程/线程或网络分区中的进程仍可能产生业务副作用；在完整 fencing
            # 上线前禁止自动抢占，避免两个 Worker 并行执行同一任务。
            logger.error(
                "任务 %s 已超过执行阈值（%.1f秒），但无法证明旧 Worker 已退出；"
                "拒绝自动抢占，需运维核实进程与副作用后人工恢复。持有者: PID %s@%s",
                task_name,
                time_diff,
                task_record.last_run_pid,
                task_record.last_run_host,
            )
            return False

        logger.debug(
            "任务 %s 正在运行中（进程ID: %s, 主机: %s，运行时间: %.1f秒），跳过本次执行",
            task_name,
            task_record.last_run_pid,
            task_record.last_run_host,
            time_diff,
        )
        return False

    # 时间戳缺失时无法证明旧 Worker 已退出；自动清锁会允许并行副作用。
    # 保守拒绝抢占，交由运维核验并修复异常记录。
    logger.error(
        "任务 %s 锁状态不完整（is_running=True 但无 last_run_time），拒绝自动回收",
        task_name,
    )
    return False


def _claim_task_lock(task_record: ScheduledTask, *, now: datetime) -> None:
    """将任务标记为当前进程持有锁。

    不在抢锁时清空 last_error：保留上次执行结果，直到本次 release 时覆盖，
    便于管理端手动触发后仍能看到结果摘要（列名「最后错误」实为结果展示位）。
    """
    task_record.is_running = True
    task_record.last_run_pid = get_current_pid()
    task_record.last_run_host = CURRENT_HOST
    task_record.last_run_time = _last_run_app_naive(now)
    task_record.run_count += 1


async def acquire_task_lock(
        task_name: str,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
) -> tuple[bool, Optional[AsyncSession]]:
    """
    尝试获取任务锁（确保多进程环境下只有一个进程能执行任务）

    使用数据库行锁（SELECT ... FOR UPDATE）确保原子性操作
    关键：所有检查和更新操作都在同一个事务中完成，确保原子性

    Args:
        task_name: 任务名称
        timeout_seconds: 如果任务正在运行，等待超时时间（秒）

    Returns:
        tuple[bool, Optional[AsyncSession]]: (是否成功获取锁, 数据库会话)
    """
    db = AsyncSessionLocal()
    try:
        task_record = await _load_or_create_task_record(db, task_name)
        if task_record is None:
            logger.warning("任务记录不存在且无法加载: %s", task_name)
            await db.rollback()
            await db.close()
            return False, None

        if not task_record.is_active:
            logger.debug("任务 %s 已禁用（is_active=False），跳过获取锁", task_name)
            await db.rollback()
            await db.close()
            return False, None

        # 使用 MySQL 服务端时间判断租约，避免多节点系统时钟偏差导致提前抢锁或延迟恢复。
        db_now = await db.scalar(select(get_app_now_sql_expression()))
        db_now_app = _last_run_app_naive(db_now)
        if db_now_app is None:
            logger.error("无法读取数据库当前时间，拒绝获取任务锁：%s", task_name)
            await db.rollback()
            await db.close()
            return False, None

        if not _resolve_stale_running_lock(
            task_record, task_name, timeout_seconds, now=db_now_app
        ):
            await db.rollback()
            await db.close()
            return False, None

        _claim_task_lock(task_record, now=db_now_app)
        # run_count 是单调递增的本次运行代号，用于防止同一 PID/Host 超时后重新抢锁时旧任务误释放新锁。
        db.info["scheduler_lock_run_count"] = task_record.run_count
        await db.commit()
        logger.debug(
            "任务 %s 成功获取锁（进程ID: %s, 主机: %s）",
            task_name,
            get_current_pid(),
            CURRENT_HOST,
        )
        return True, db

    except Exception as e:
        if is_database_unreachable_error(e):
            logger.warning("数据库不可用，无法获取任务锁: %s", task_name)
            await db.rollback()
            await db.close()
            return False, None

        error_str = str(e)
        if (
            "Lock wait timeout" in error_str
            or "Deadlock" in error_str
            or ("Lock" in error_str and "Duplicate entry" not in error_str)
        ):
            logger.info("任务 %s 无法获取锁（其他进程正在执行），跳过本次执行", task_name)
            await db.rollback()
            await db.close()
            return False, None

        if is_duplicate_entry_error(e):
            logger.info(
                "任务 %s 获取锁时发生唯一键冲突，跳过本次执行（其他进程可能已抢占）",
                task_name,
            )
            await db.rollback()
            await db.close()
            return False, None

        logger.error("获取任务锁失败: task=%s error_type=%s", task_name, type(e).__name__)
        await db.rollback()
        await db.close()
        return False, None


def _is_deadlock_or_lock_timeout(exc: OperationalError) -> bool:
    """判断是否为 MySQL 死锁 (1213) 或锁等待超时 (1205)。"""
    orig = exc.orig
    if orig is None:
        return False
    errno = getattr(orig, "args", (None,))[0]
    return errno in (1213, 1205)


async def release_task_lock(
        db: AsyncSession,
        task_name: str,
        success: bool = True,
        error_message: Optional[str] = None,
        result_message: Optional[str] = None,
        expected_run_count: Optional[int] = None,
) -> None:
    """
    释放任务锁并更新执行结果

    使用行锁确保原子性更新，防止多进程环境下的竞态条件
    遇到 MySQL 死锁（1213）时自动重试。

    Args:
        db: 数据库会话（应该是在 acquire_task_lock 中获取的同一个会话）
        task_name: 任务名称
        success: 是否执行成功
        error_message: 错误信息（如果失败，已废弃，使用result_message）
        result_message: 执行结果信息（成功或失败的详细信息，会保存到last_error字段）
    """
    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            # acquire_task_lock 的事务已提交并释放行锁；释放前必须重新锁行。
            # 否则旧 Worker 的一致性读可能看到旧 PID 并覆盖新 Worker 的锁状态。
            result = await db.execute(
                select(ScheduledTask)
                .where(ScheduledTask.task_name == task_name)
                .with_for_update(of=ScheduledTask)
                .execution_options(populate_existing=True)
            )
            task_record = result.scalar_one_or_none()

            if task_record:
                # 严格验证锁的所有权（确保是当前进程持有的锁）
                # 如果锁不属于当前进程，记录警告但不释放锁（防止误释放其他进程的锁）
                current_pid = get_current_pid()
                if (
                    task_record.last_run_pid != current_pid
                    or task_record.last_run_host != CURRENT_HOST
                    or expected_run_count is None
                    or task_record.run_count != expected_run_count
                ):
                    logger.warning(
                        f"任务 {task_name} 锁的所有权不匹配，拒绝释放锁。"
                        f"当前进程: {current_pid}@{CURRENT_HOST}, "
                        f"锁持有者: {task_record.last_run_pid}@{task_record.last_run_host}, "
                        f"run_count={task_record.run_count}, expected_run_count={expected_run_count}"
                    )
                    await db.rollback()
                    return  # 不释放其他进程的锁

                # 释放时间也必须取数据库统一时钟；不能让不同 Worker 的本机时钟
                # 偏差影响下一轮任务的超时判断。
                db_now_app = await db.scalar(select(get_app_now_sql_expression()))
                if db_now_app is None:
                    raise RuntimeError("无法读取数据库当前时间，拒绝写入任务释放时间")

                # 原子性更新：在持有行锁的情况下更新状态
                task_record.is_running = False
                task_record.updated_at = db_now_app
                task_record.last_finish_time = db_now_app

                if success:
                    task_record.success_count += 1
                else:
                    task_record.error_count += 1

                # 保存执行结果信息到last_error字段（无论成功还是失败）
                # 优先使用 result_message，如果没有则使用 error_message（向后兼容）
                result_info = result_message or error_message
                if result_info:
                    # 限制信息长度，避免数据库字段溢出
                    task_record.last_error = result_info[:MAX_ERROR_MESSAGE_LENGTH]
                else:
                    # 如果没有提供结果信息，成功时清除，失败时保留（向后兼容）
                    if success:
                        task_record.last_error = None
                    # 失败时如果没有提供信息，last_error 保持原值（可能是之前的错误）

                await db.commit()
                db.info.pop("scheduler_lock_run_count", None)
                if success:
                    logger.debug(
                        f"任务 {task_name} 锁已释放，执行成功 "
                        f"（进程ID: {get_current_pid()}, 主机: {CURRENT_HOST}）"
                    )
                else:
                    from app.scheduler_module.task_utils import log_scheduled_task_failure_recorded

                    log_scheduled_task_failure_recorded(
                        task_name,
                        result_info,
                        error_count=task_record.error_count,
                        success_count=task_record.success_count,
                        run_count=task_record.run_count,
                    )
            else:
                logger.warning(f"任务记录不存在: {task_name}")
                await db.rollback()
            return  # 成功完成，退出重试循环

        except OperationalError as e:
            # MySQL 死锁 (1213) 或锁等待超时 (1205)：回滚后重试
            await db.rollback()
            if attempt < max_retries and _is_deadlock_or_lock_timeout(e):
                logger.warning(
                    f"释放任务锁时遇到死锁/锁超时，{attempt}/{max_retries} 次重试: {task_name}"
                )
                await asyncio.sleep(0.2 * attempt)  # 递增退避
                continue
            # 非死锁错误或重试耗尽，跳出
            logger.error("释放任务锁失败: task=%s error_type=%s", task_name, type(e).__name__)
            return

        except Exception as e:
            await db.rollback()
            logger.error("释放任务锁失败: task=%s error_type=%s", task_name, type(e).__name__)
            # 即使释放锁失败，也不抛出异常，避免影响任务执行结果
            return
