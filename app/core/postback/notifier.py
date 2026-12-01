"""
Postback 通知服务
负责按客户和产品发送转化通知
支持通知配置、高价值转化通知、通知频率控制等功能
"""
import asyncio
import json
import logging
from typing import Optional, List

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.models.models import (
    PostbackConversion, Client, Product,
    ClientNotificationConfig, ProductNotificationConfig,
)
from app.core.redis_client import get_redis_client
from app.core.database import AsyncSessionLocal
from app.services.telegram_notification_service import TelegramNotificationService
from app.core.postback.notification.config_helpers import (
    should_notify,
    get_notification_channels,
    get_client_info,
    get_product_name,
    detect_notification_channel,
)
from app.core.postback.notification.message_builder import (
    build_notification_message,
    build_batch_notification_message,
)
from app.core.postback.notification.sender import (
    send_notification_async,
    send_to_address,
    send_webhook_notification,
    send_to_channel,
)

logger = logging.getLogger(__name__)


async def _send_fallback_notification_with_fresh_session(
    conversion_id: int,
    message: str,
    telegram_chat_id: str,
) -> bool:
    """降级异步通知使用独立 DB 会话，避免复用请求生命周期内的会话。"""
    try:
        async with AsyncSessionLocal() as notify_db:
            result = await notify_db.execute(
                select(PostbackConversion).where(PostbackConversion.id == conversion_id)
            )
            conversion = result.scalar_one_or_none()
            if conversion is None:
                logger.warning(
                    "降级通知跳过：转化记录不存在 conversion_id=%s", conversion_id
                )
                return False
            return await TelegramNotificationService.send_client_notification(
                message=message,
                telegram_chat_id=telegram_chat_id,
                conversion=conversion,
                db=notify_db,
            )
    except Exception as exc:
        logger.error(
            "降级通知发送异常：conversion_id=%s error_type=%s",
            conversion_id,
            type(exc).__name__,
            exc_info=True,
        )
        return False


# 限制异步通知后台任务并发；实时通知和 Redis 降级通知共享容量。
_FALLBACK_NOTIFICATION_MAX_CONCURRENCY = 100
_fallback_notification_slots = asyncio.Semaphore(_FALLBACK_NOTIFICATION_MAX_CONCURRENCY)

# 保留兼容变量名；集合同时跟踪实时通知与降级通知任务。
_fallback_notification_tasks: set[asyncio.Task] = set()


async def _schedule_bounded_notification_task(
    task_factory,
    *,
    conversion_id: int,
    notification_kind: str,
) -> asyncio.Task:
    """在共享并发上限内创建通知任务；满载时对调用方施加背压。"""
    await _fallback_notification_slots.acquire()
    try:
        task = asyncio.create_task(
            task_factory(),
            name=f"{notification_kind}-notification-{conversion_id}",
        )
    except BaseException:
        _fallback_notification_slots.release()
        raise

    _fallback_notification_tasks.add(task)
    logger.info(
        "已登记通知后台任务：kind=%s conversion_id=%s pending=%s capacity=%s",
        notification_kind,
        conversion_id,
        len(_fallback_notification_tasks),
        _FALLBACK_NOTIFICATION_MAX_CONCURRENCY,
    )

    def _on_done(completed: asyncio.Task) -> None:
        try:
            _fallback_notification_tasks.discard(completed)
            if completed.cancelled():
                logger.warning(
                    "通知后台任务被取消：kind=%s conversion_id=%s",
                    notification_kind,
                    conversion_id,
                )
                return
            try:
                sent = completed.result()
            except Exception as exc:
                logger.error(
                    "通知后台任务异常：kind=%s conversion_id=%s error_type=%s",
                    notification_kind,
                    conversion_id,
                    type(exc).__name__,
                    exc_info=True,
                )
                return
            if sent is False:
                logger.error(
                    "通知后台任务未发送成功：kind=%s conversion_id=%s",
                    notification_kind,
                    conversion_id,
                )
        finally:
            _fallback_notification_slots.release()

    task.add_done_callback(_on_done)
    return task


async def _schedule_fallback_notification(
    *,
    conversion_id: int,
    message: str,
    telegram_chat_id: str,
) -> asyncio.Task:
    """有界调度 Redis 不可用/队列满时的实时降级通知。"""
    return await _schedule_bounded_notification_task(
        lambda: _send_fallback_notification_with_fresh_session(
            conversion_id=conversion_id,
            message=message,
            telegram_chat_id=telegram_chat_id,
        ),
        conversion_id=conversion_id,
        notification_kind="fallback",
    )


NOTIFICATION_QUEUE_MAX_SIZE = 10000

# 原子执行队列容量检查、LPUSH 与 TTL 更新，避免并发生产者越过硬容量上限。
_ENQUEUE_NOTIFICATION_WITH_LIMIT_LUA = """
local current_length = redis.call('LLEN', KEYS[1])
local max_size = tonumber(ARGV[1])
if current_length >= max_size then
    return 0
end
if not redis.call('ZSCORE', KEYS[2], KEYS[1]) then
    if redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[4]) then
        local stale = redis.call('ZRANGE', KEYS[2], 0, 499)
        for _, candidate in ipairs(stale) do
            if redis.call('LLEN', candidate) == 0
                and redis.call('ZCARD', candidate .. ':processing') == 0 then
                redis.call('ZREM', KEYS[2], candidate)
                redis.call('DEL', candidate .. ':claim_sequence')
            end
        end
    end
    if redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[4]) then
        return -1
    end
end
local new_length = redis.call('LPUSH', KEYS[1], ARGV[3])
local redis_time = redis.call('TIME')
local now_ms = tonumber(redis_time[1]) * 1000 + math.floor(tonumber(redis_time[2]) / 1000)
-- 每次新入队都重置发现优先级，确保已被游标越过的队列及时重新可见。
redis.call('ZADD', KEYS[2], now_ms, KEYS[1])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
return new_length
"""


async def _enqueue_notification_with_limit(
    redis_client,
    queue_key: str,
    payload: str,
    ttl_seconds: int,
    max_size: int = NOTIFICATION_QUEUE_MAX_SIZE,
) -> int:
    """原子入队、登记队列并设置 TTL；返回长度，队列满返回 0，注册表满返回 -1。"""
    result = await redis_client.eval(
        _ENQUEUE_NOTIFICATION_WITH_LIMIT_LUA,
        2,
        queue_key,
        f"notification_queue_registry:{queue_key.split(':')[1]}",
        max_size,
        ttl_seconds,
        payload,
        100000,
    )
    return int(result)


class PostbackNotifier:
    """Postback 通知器（向后兼容门面）"""

    _should_notify = staticmethod(should_notify)
    _get_notification_channels = staticmethod(get_notification_channels)
    _get_client_info = staticmethod(get_client_info)
    _get_product_name = staticmethod(get_product_name)
    _detect_notification_channel = staticmethod(detect_notification_channel)
    _build_notification_message = staticmethod(build_notification_message)
    _build_batch_notification_message = staticmethod(build_batch_notification_message)
    _send_notification_async = staticmethod(send_notification_async)
    _send_to_address = staticmethod(send_to_address)
    _send_webhook_notification = staticmethod(send_webhook_notification)
    _send_to_channel = staticmethod(send_to_channel)

    @staticmethod
    async def notify_conversion(
        conversion: PostbackConversion,
        db: AsyncSession,
        product: Optional[Product] = None,
        client: Optional[Client] = None
    ) -> None:
        """
        通知转化事件（根据配置决定是否发送）

        优先级：
        1. 客户通知配置（ClientNotificationConfig）- 优先使用
        2. 产品通知配置（ProductNotificationConfig）
        3. 产品表中的通知地址（Product.notification_address）- 向后兼容

        Args:
            conversion: 转化记录
            db: 数据库会话
            product: 产品对象（如果提供）
            client: 客户对象（如果提供）
        """
        try:
            # 1. 获取客户和产品信息
            if not product and conversion.product_id:
                result = await db.execute(
                    select(Product).where(Product.id == conversion.product_id)
                )
                product = result.scalars().first()

            if not client:
                if product and product.client_id:
                    result = await db.execute(
                        select(Client).where(Client.id == product.client_id)
                    )
                    client = result.scalars().first()
                elif conversion.client_id:
                    result = await db.execute(
                        select(Client).where(Client.id == conversion.client_id)
                    )
                    client = result.scalars().first()

            if not client:
                logger.debug(
                    f"无法获取客户信息，跳过通知: conversion_id={conversion.id}, "
                    f"product_id={conversion.product_id}, client_id={conversion.client_id}"
                )
                return

            # 2. 获取客户和产品通知配置
            client_config = None
            product_config = None

            if client:
                result = await db.execute(
                    select(ClientNotificationConfig).where(
                        ClientNotificationConfig.client_id == client.id
                    )
                )
                client_config = result.scalars().first()

            if product:
                result = await db.execute(
                    select(ProductNotificationConfig).where(
                        ProductNotificationConfig.product_id == product.id
                    )
                )
                product_config = result.scalars().first()

            # 3. 检查是否需要发送通知
            need_notify, notification_type = should_notify(
                conversion=conversion,
                product_config=product_config,
                client_config=client_config
            )

            if not need_notify:
                logger.debug(
                    f"根据配置不需要发送通知: conversion_id={conversion.id}, "
                    f"notification_type={notification_type}"
                )
                return

            # 4. 获取通知渠道和地址
            # 优先使用客户配置，如果没有则使用产品配置，最后使用产品表中的通知地址
            config = client_config if client_config else product_config
            channels = get_notification_channels(config)

            # 获取 Telegram Chat ID（优先使用配置中的）
            telegram_chat_id = None
            if config:
                if config.telegram_chat_id:
                    telegram_chat_id = config.telegram_chat_id.strip()
            elif product and product.notification_address:
                # 向后兼容：如果产品表中的通知地址是纯数字，作为 Telegram Chat ID
                notification_address = product.notification_address.strip()
                if notification_address and notification_address.replace('-', '').isdigit():
                    telegram_chat_id = notification_address

            # 如果没有 Telegram Chat ID，且没有其他渠道，跳过通知
            if 'telegram' in channels and not telegram_chat_id:
                logger.debug(
                    f"未配置 Telegram Chat ID，跳过通知: conversion_id={conversion.id}, "
                    f"client_id={client.id if client else None}"
                )
                return

            # 5. 获取客户和产品信息（用于通知）
            client_name, user_full_name = await get_client_info(client, db)
            product_name = get_product_name(product)

            # 6. 构建通知消息（使用 TelegramNotificationService）

            if notification_type == 'high_value' and config and config.high_value_threshold:
                message = TelegramNotificationService.build_client_high_value_message(
                    conversion=conversion,
                    client_name=client_name,
                    product_name=product_name,
                    threshold=config.high_value_threshold,
                    user_full_name=user_full_name
                )
            else:
                message = TelegramNotificationService.build_client_conversion_message(
                    conversion=conversion,
                    client_name=client_name,
                    product_name=product_name,
                    user_full_name=user_full_name
                )

            # 7. 根据通知频率决定发送方式
            notification_frequency = config.notification_frequency if config else 'realtime'

            if notification_frequency == 'realtime':
                # 实时通知：独立会话 + 按 ID 重载转化，避免请求 session 关闭后写库失败
                if 'telegram' in channels and telegram_chat_id:
                    conversion_id = conversion.id
                    notify_message = message
                    notify_chat_id = telegram_chat_id

                    async def _notify_with_fresh_session() -> None:
                        async with AsyncSessionLocal() as notify_db:
                            result = await notify_db.execute(
                                select(PostbackConversion).where(
                                    PostbackConversion.id == conversion_id
                                )
                            )
                            conv = result.scalar_one_or_none()
                            if not conv:
                                logger.warning(
                                    "实时通知跳过：转化不存在 conversion_id=%s",
                                    conversion_id,
                                )
                                return
                            await TelegramNotificationService.send_client_notification(
                                message=notify_message,
                                telegram_chat_id=notify_chat_id,
                                conversion=conv,
                                db=notify_db,
                            )

                    await _schedule_bounded_notification_task(
                        _notify_with_fresh_session,
                        conversion_id=conversion_id,
                        notification_kind="realtime",
                    )
            else:
                # 汇总通知（hourly/daily）：将通知放入队列，由定时任务汇总发送
                # 使用 Redis 队列存储待汇总的通知
                try:
                    redis_client = await get_redis_client()
                    if redis_client:
                        # 构建通知队列项
                        notification_item = {
                            'conversion_id': conversion.id,
                            'client_id': client.id if client else None,
                            'product_id': product.id if product else None,
                            'telegram_chat_id': telegram_chat_id,
                            'message': message,
                            'notification_type': notification_type,
                            'frequency': notification_frequency,
                            'created_at': conversion.created_at.isoformat() if conversion.created_at else None,
                            'payout': float(conversion.payout) if conversion.payout else None,
                            'original_payout': float(conversion.original_payout) if conversion.original_payout else None
                        }

                        # 根据频率选择不同的队列
                        if notification_frequency == 'hourly':
                            queue_key = f"notification_queue:hourly:{client.id if client else 'unknown'}"
                        elif notification_frequency == 'daily':
                            queue_key = f"notification_queue:daily:{client.id if client else 'unknown'}"
                        else:
                            # 意外的频率值，记录警告并降级为实时发送
                            logger.warning(
                                f"未知的通知频率: {notification_frequency}，降级为实时发送: "
                                f"conversion_id={conversion.id}, client_id={client.id if client else None}"
                            )
                            if 'telegram' in channels and telegram_chat_id:
                                await _schedule_fallback_notification(
                                    conversion_id=conversion.id,
                                    message=message,
                                    telegram_chat_id=telegram_chat_id,
                                )
                            return  # 已降级为实时发送，直接返回

                        # 原子检查容量、入队并刷新 TTL，避免并发生产者同时越过上限。
                        queue_ttl_seconds = 7200 if notification_frequency == 'hourly' else 172800
                        queue_length = await _enqueue_notification_with_limit(
                            redis_client,
                            queue_key,
                            json.dumps(notification_item, ensure_ascii=False),
                            queue_ttl_seconds,
                        )
                        if queue_length <= 0:
                            logger.warning(
                                "通知队列已满或注册表容量达到上限（%s/%s），降级为实时发送: conversion_id=%s queue_key=%s",
                                NOTIFICATION_QUEUE_MAX_SIZE,
                                NOTIFICATION_QUEUE_MAX_SIZE,
                                conversion.id,
                                queue_key,
                            )
                            if 'telegram' in channels and telegram_chat_id:
                                await _schedule_fallback_notification(
                                    conversion_id=conversion.id,
                                    message=message,
                                    telegram_chat_id=telegram_chat_id,
                                )
                            return

                        logger.debug(
                            f"通知已加入汇总队列: conversion_id={conversion.id}, "
                            f"frequency={notification_frequency}, queue_key={queue_key}"
                        )
                    else:
                        # Redis 不可用时，降级为实时发送
                        logger.warning(
                            f"Redis 不可用，降级为实时发送通知: conversion_id={conversion.id}"
                        )
                        if 'telegram' in channels and telegram_chat_id:
                            await _schedule_fallback_notification(
                                conversion_id=conversion.id,
                                message=message,
                                telegram_chat_id=telegram_chat_id,
                            )
                except Exception as e:
                    # Redis 操作失败时，降级为实时发送
                    logger.warning(
                        f"将通知加入汇总队列失败，降级为实时发送：error_type={type(e).__name__}"
                    )
                    if 'telegram' in channels and telegram_chat_id:
                        await _schedule_fallback_notification(
                            conversion_id=conversion.id,
                            message=message,
                            telegram_chat_id=telegram_chat_id,
                        )

            # TODO: 支持其他渠道（email, sms, webhook）
            # 这里可以添加其他渠道的通知发送逻辑

        except Exception as e:
            # 通知失败不影响主流程，只记录日志
            logger.warning(
                f"发送转化通知失败：error_type={type(e).__name__}",
                exc_info=True
            )



    @staticmethod
    async def notify_batch_conversions(
        conversions: List[PostbackConversion],
        db: AsyncSession
    ) -> None:
        """
        批量通知转化事件（用于定时汇总通知）

        Args:
            conversions: 转化记录列表
            db: 数据库会话
        """
        if not conversions:
            return

        try:
            # 按客户和产品分组
            grouped = {}

            for conversion in conversions:
                key = (conversion.client_id, conversion.product_id)
                if key not in grouped:
                    grouped[key] = []
                grouped[key].append(conversion)

            # 为每个客户-产品组合发送汇总通知
            for (client_id, product_id), conv_list in grouped.items():
                # 获取客户和产品信息
                client = None
                product = None

                if client_id:
                    result = await db.execute(
                        select(Client).where(Client.id == client_id)
                    )
                    client = result.scalars().first()

                if product_id:
                    result = await db.execute(
                        select(Product).where(Product.id == product_id)
                    )
                    product = result.scalars().first()

                # 检查产品是否配置了通知地址
                if not product or not product.notification_address:
                    continue

                notification_address = product.notification_address.strip()
                if not notification_address:
                    continue

                # 获取客户和产品信息
                client_name, user_full_name = await get_client_info(client, db)
                product_name = get_product_name(product)

                # 构建汇总消息
                message = build_batch_notification_message(
                    conversions=conv_list,
                    client_name=client_name,
                    product_name=product_name,
                    user_full_name=user_full_name
                )

                # 发送通知（使用产品表中的通知地址）
                asyncio.create_task(
                    send_notification_async(
                        message=message,
                        conversion=conv_list[0],  # 使用第一个作为代表
                        client=client,
                        product=product,
                        notification_address=notification_address,
                        db=db
                    )
                )

        except Exception as e:
            logger.warning(
                f"批量通知转化失败: count={len(conversions)}, error={str(e)}",
                exc_info=True
            )

