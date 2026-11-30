"""可靠处理 hourly/daily 汇总通知：Redis 租约领取 + MySQL 批次账本 + Telegram 发送。"""
from __future__ import annotations

import json
import logging
import math
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy.future import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.postback.notifier import PostbackNotifier
from app.core.redis_client import get_redis_client
from app.core.telegram.message_sender import (
    MAX_RATE_LIMIT_WAIT,
    estimate_telegram_send_timeout_seconds,
)
from app.core.telegram_utils import truncate_message, validate_chat_id
from app.models.models import Client, Product
from app.scheduler_module.notification_queue import (
    ClaimedNotification,
    acknowledge_notification,
    claim_notification,
    dead_letter_notification,
    extend_notification_lease,
    reclaim_expired_notifications,
)
from app.scheduler_module.notification_summary_batches import (
    build_notification_summary_batch_key,
    create_or_get_notification_summary_batch,
    mark_notification_summary_sending,
    mark_notification_summary_sent,
    mark_notification_summary_unknown,
    reconcile_expired_notification_summary_sends,
)
from app.services.telegram_notification_service import TelegramNotificationService

logger = logging.getLogger(__name__)

_MAX_CLAIMS_PER_QUEUE_PASS = 100
_MAX_CLAIMS_PER_CONSUMER_PASS = 1000
_MAX_QUEUE_SCAN_COUNT = 100
_QUEUE_SCAN_LOCK_SECONDS = 15
_QUEUE_SCAN_COMMIT_LUA = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return 0
end
redis.call('SET', KEYS[2], ARGV[2])
redis.call('DEL', KEYS[1])
return 1
"""
_QUEUE_SCAN_RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


async def _discover_notification_queue_keys(redis_client, frequency: str) -> list[str]:
    """使用持久化 SCAN 游标分批发现队列；同一频率跨 Worker 串行推进游标。"""
    cursor_key = f"notification_queue_scan:{frequency}:cursor"
    lock_key = f"notification_queue_scan:{frequency}:lock"
    lock_token = uuid.uuid4().hex
    acquired = await redis_client.set(
        lock_key, lock_token, nx=True, ex=_QUEUE_SCAN_LOCK_SECONDS
    )
    if not acquired:
        # 另一个 Worker 正在推进相同游标；本轮不重复全量扫描。
        return []

    committed = False
    try:
        raw_cursor = await redis_client.get(cursor_key)
        try:
            cursor = int(raw_cursor or 0)
            if cursor < 0:
                cursor = 0
        except (TypeError, ValueError):
            logger.warning("通知队列扫描游标无效，重置为 0: frequency=%s", frequency)
            cursor = 0

        next_cursor, raw_keys = await redis_client.scan(
            cursor=cursor,
            match=f"notification_queue:{frequency}:*",
            count=_MAX_QUEUE_SCAN_COUNT,
        )
        # Redis COUNT 是提示而非硬上限；只处理有限数量的基础队列。
        # 被本页截断的 key 会在游标完成一轮并回绕后再次被发现。
        derived_suffixes = (":processing", ":dead_letter", ":claim_sequence")
        queue_keys: set[str] = set()
        for raw_key in raw_keys:
            key = raw_key.decode() if isinstance(raw_key, bytes) else str(raw_key)
            for suffix in derived_suffixes:
                if key.endswith(suffix):
                    queue_keys.add(key[:-len(suffix)])
                    break
            else:
                queue_keys.add(key)
            if len(queue_keys) >= _MAX_QUEUE_SCAN_COUNT:
                break

        # 只有仍持有锁令牌的 Worker 才能提交游标；比较、写游标、释放锁在 Lua 中原子完成。
        # 锁租约过期后，迟到的旧 Worker 无法覆盖新 Worker 已推进的游标。
        committed = int(await redis_client.eval(
            _QUEUE_SCAN_COMMIT_LUA,
            2,
            lock_key,
            cursor_key,
            lock_token,
            str(int(next_cursor)),
        )) == 1
        if not committed:
            logger.warning("通知队列扫描锁已失效，丢弃本页发现结果: frequency=%s", frequency)
            return []
        return sorted(queue_keys)
    finally:
        if not committed:
            await redis_client.eval(
                _QUEUE_SCAN_RELEASE_LUA, 1, lock_key, lock_token
            )


# 覆盖发送互斥锁最长等待、Telegram 网络/429 重试预算及数据库处理缓冲。
_NOTIFICATION_LEASE_SECONDS = max(
    900,
    math.ceil(2 * MAX_RATE_LIMIT_WAIT + estimate_telegram_send_timeout_seconds() + 120),
)


def _decimal_amount(value: Any) -> Decimal:
    """用 Decimal 汇总金额，避免二进制浮点累加误差。"""
    if value in (None, ""):
        return Decimal("0")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("invalid_amount") from exc
    if not amount.is_finite():
        raise ValueError("invalid_amount")
    return amount


def _notification_time(value: Any) -> datetime | None:
    if not value:
        return None
    if not isinstance(value, str):
        raise ValueError("invalid_created_at")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # 统一转 UTC naive，避免历史队列中的带时区/不带时区时间混合比较报错。
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    except ValueError as exc:
        raise ValueError("invalid_created_at") from exc


def _build_summary_message(
    *,
    frequency: str,
    product_name: str,
    client_name: str,
    user_full_name: str | None,
    notifications: list[dict[str, Any]],
) -> str:
    """从已校验的原始队列项构建摘要；保留原有金额和时间展示格式。"""
    payout = sum((_decimal_amount(item.get("payout")) for item in notifications), Decimal("0"))
    original_payout = sum(
        (_decimal_amount(item.get("original_payout")) for item in notifications),
        Decimal("0"),
    )
    times = [
        parsed for item in notifications
        if (parsed := _notification_time(item.get("created_at"))) is not None
    ]
    first_time = min(times) if times else None
    last_time = max(times) if times else None

    period_label = "每小时" if frequency == "hourly" else "每天"
    message = f"📊 Postback 转化汇总通知（{period_label}）\n\n"
    message += f"产品: {product_name}\n"
    if frequency == "hourly":
        start = first_time.strftime("%Y-%m-%d %H:%M") if first_time else "未知"
        end = last_time.strftime("%Y-%m-%d %H:%M") if last_time else "未知"
        message += f"时间范围: {start} - {end}\n\n"
    else:
        message += f"日期: {first_time.strftime('%Y-%m-%d') if first_time else '未知'}\n\n"
    message += "💰 汇总信息\n"
    message += f"• 转化总数: {len(notifications)}\n"
    if original_payout > 0:
        message += f"• 原始总收益: ${original_payout:.2f}\n"
    if payout > 0:
        message += f"• 扣后总收益: ${payout:.2f}\n"
    message += "\n---\n"
    message += f"客户: {client_name}"
    if user_full_name:
        message += f" ({user_full_name})"
    return truncate_message(message)


async def _dead_letter_claims(
    redis_client,
    queue_key: str,
    claims: list[ClaimedNotification],
    *,
    reason: str,
) -> int:
    moved = 0
    for claim in claims:
        if await dead_letter_notification(
            redis_client, queue_key, claim, reason=reason
        ):
            moved += 1
    return moved


async def _process_product_group(
    db: AsyncSession,
    redis_client,
    *,
    queue_key: str,
    frequency: str,
    client_id: int,
    product_id: int,
    telegram_chat_id: str,
    claims: list[ClaimedNotification],
    notifications: list[dict[str, Any]],
    result: dict[str, Any],
) -> None:
    client_result = await db.execute(select(Client).where(Client.id == client_id))
    client = client_result.scalars().first()
    product_result = await db.execute(select(Product).where(Product.id == product_id))
    product = product_result.scalars().first()

    if client is None or product is None:
        result["errors"].append(
            f"通知永久失效，已转死信: client_id={client_id}, product_id={product_id}"
        )
        await _dead_letter_claims(
            redis_client, queue_key, claims, reason="client_or_product_not_found"
        )
        return

    client_name, user_full_name = await PostbackNotifier._get_client_info(client, db)
    product_name = PostbackNotifier._get_product_name(product)
    message_text = _build_summary_message(
        frequency=frequency,
        product_name=product_name,
        client_name=client_name,
        user_full_name=user_full_name,
        notifications=notifications,
    )

    batch_key = build_notification_summary_batch_key(queue_key, notifications)
    batch = await create_or_get_notification_summary_batch(
        db,
        batch_key=batch_key,
        queue_key=queue_key,
        frequency=frequency,
        client_id=client_id,
        product_id=product_id,
        telegram_chat_id=telegram_chat_id,
        payloads=notifications,
        message_text=message_text,
    )

    # 先持久化批次，再持久化 sending 租约；两者都成功后才 ACK Redis。
    # 这样进程在 ACK 前崩溃会留下可恢复的 processing 项和 sending/unknown 账本，
    # 不会出现“队列已 ACK、批次仍 pending、无人再触发发送”的静默丢失窗口。
    if batch.status == "pending":
        lease_token = await mark_notification_summary_sending(
            db, batch_id=batch.id, lease_seconds=_NOTIFICATION_LEASE_SECONDS
        )
    else:
        lease_token = None

    for claim in claims:
        if not await acknowledge_notification(redis_client, queue_key, claim):
            logger.warning(
                "通知队列 ACK 未确认，将由批次幂等键抑制重复发送: batch_id=%s",
                batch.id,
            )

    # 另一个 Worker 已取得租约，或批次已进入终态；不能重复调用 Telegram。
    if not lease_token:
        return

    try:
        success = await TelegramNotificationService.send_client_notification(
            message=message_text,
            telegram_chat_id=telegram_chat_id,
            conversion=None,
            client_id=client_id,
            product_id=product_id,
            notification_type=f"summary_{frequency}",
            db=db,
        )
        if success:
            recorded = await mark_notification_summary_sent(
                db, batch_id=batch.id, lease_token=lease_token
            )
            if recorded:
                result["sent_notifications"] += 1
            else:
                # 租约已失效时不能覆盖其他 Worker/恢复器的状态。
                result["success"] = False
                result["errors"].append(
                    f"Telegram 已返回成功但批次 ACK 未确认: batch_id={batch.id}"
                )
        else:
            await mark_notification_summary_unknown(
                db,
                batch_id=batch.id,
                lease_token=lease_token,
                error_type="telegram_send_result_not_confirmed",
            )
            result["success"] = False
            result["errors"].append(
                f"Telegram 发送结果未确认，已转 unknown: batch_id={batch.id}"
            )
    except Exception as exc:
        try:
            await mark_notification_summary_unknown(
                db,
                batch_id=batch.id,
                lease_token=lease_token,
                error_type=type(exc).__name__,
            )
        except Exception:
            logger.exception(
                "持久化 Telegram unknown 状态失败: batch_id=%s", batch.id
            )
        result["success"] = False
        result["errors"].append(
            f"Telegram 发送状态不确定: batch_id={batch.id}, error_type={type(exc).__name__}"
        )


async def process_notification_summary_frequency(
    db: AsyncSession,
    *,
    frequency: str,
) -> dict[str, Any]:
    """处理指定频率通知；每轮每队列最多领取 100 条，避免无限占用内存。"""
    if frequency not in {"hourly", "daily"}:
        raise ValueError("frequency 必须为 hourly 或 daily")

    result: dict[str, Any] = {
        "success": True,
        "processed_clients": 0,
        "sent_notifications": 0,
        "errors": [],
    }
    redis_client = await get_redis_client()
    if redis_client is None:
        result["success"] = False
        result["errors"].append("Redis 不可用，未消费队列")
        return result

    try:
        await reconcile_expired_notification_summary_sends(db)
    except Exception as exc:
        result["success"] = False
        result["errors"].append(
            f"通知批次租约恢复失败: error_type={type(exc).__name__}"
        )
        return result

    # 每次消费者调用只扫描一页；游标持久化在 Redis，同一频率由短租约锁串行推进。
    # SCAN 会覆盖派生 key，反向还原基础队列，以便回收仅剩 processing 的租约。
    try:
        queue_keys = await _discover_notification_queue_keys(redis_client, frequency)
    except Exception as exc:
        result["success"] = False
        result["errors"].append(
            f"通知队列发现失败: error_type={type(exc).__name__}"
        )
        return result

    remaining_consumer_claim_budget = _MAX_CLAIMS_PER_CONSUMER_PASS
    for queue_key in queue_keys:
        if remaining_consumer_claim_budget <= 0:
            break
        try:
            client_id_text = queue_key.rsplit(":", 1)[-1]
            if not client_id_text.isdigit() or int(client_id_text) <= 0:
                # unknown/格式异常队列也要领取并死信，不能静默留在队列中。
                # 异常队列也必须遵守单轮处理上限，避免持续写入时无限占用调度 Worker。
                for _ in range(min(_MAX_CLAIMS_PER_QUEUE_PASS, remaining_consumer_claim_budget)):
                    reclaimed = await reclaim_expired_notifications(
                        redis_client, queue_key, limit=_MAX_CLAIMS_PER_QUEUE_PASS
                    )
                    claim = await claim_notification(
                        redis_client, queue_key, lease_seconds=_NOTIFICATION_LEASE_SECONDS
                    )
                    if claim is None:
                        if reclaimed:
                            continue
                        break
                    await dead_letter_notification(
                        redis_client, queue_key, claim, reason="invalid_client_queue_key"
                    )
                    remaining_consumer_claim_budget -= 1
                result["errors"].append(f"无效客户队列已转死信: queue_key={queue_key}")
                continue

            client_id = int(client_id_text)
            result["processed_clients"] += 1

            # 整个队列在本次消费者调用中有总量上限；不能只限制单个批次，
            # 否则持续有新消息进入时，下面的循环仍可能无限占用调度 Worker。
            remaining_claim_budget = min(
                _MAX_CLAIMS_PER_QUEUE_PASS,
                remaining_consumer_claim_budget,
            )
            while remaining_claim_budget > 0:
                # processing 租约到期后先回收到主队列；单次 Lua 回收也有界。
                await reclaim_expired_notifications(
                    redis_client, queue_key, limit=remaining_claim_budget
                )
                claims: list[ClaimedNotification] = []
                for _ in range(remaining_claim_budget):
                    claim = await claim_notification(
                        redis_client, queue_key, lease_seconds=_NOTIFICATION_LEASE_SECONDS
                    )
                    if claim is None:
                        break
                    claims.append(claim)
                remaining_claim_budget -= len(claims)
                remaining_consumer_claim_budget -= len(claims)
                if not claims:
                    # 本轮已尝试回收并领取；没有拿到工作就交给下一次调度，避免空转。
                    break

                grouped: dict[tuple[int, str], list[tuple[ClaimedNotification, dict[str, Any]]]] = defaultdict(list)
                for claim in claims:
                    try:
                        payload = json.loads(claim.payload)
                    except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
                        await dead_letter_notification(
                            redis_client, queue_key, claim, reason="malformed_json"
                        )
                        continue
                    if not isinstance(payload, dict):
                        await dead_letter_notification(
                            redis_client, queue_key, claim, reason="payload_not_object"
                        )
                        continue

                    try:
                        _decimal_amount(payload.get("payout"))
                        _decimal_amount(payload.get("original_payout"))
                        _notification_time(payload.get("created_at"))
                    except ValueError:
                        await dead_letter_notification(
                            redis_client, queue_key, claim, reason="invalid_payload_field"
                        )
                        continue

                    product_id = payload.get("product_id")
                    chat_id = payload.get("telegram_chat_id")
                    if type(product_id) is not int or product_id <= 0:
                        await dead_letter_notification(
                            redis_client, queue_key, claim, reason="invalid_product_id"
                        )
                        continue
                    if not isinstance(chat_id, (str, int)) or not validate_chat_id(str(chat_id).strip()):
                        await dead_letter_notification(
                            redis_client, queue_key, claim, reason="missing_telegram_chat_id"
                        )
                        continue
                    # Chat ID 是目标身份的一部分；同一产品不同 Chat 不可合并。
                    grouped[(product_id, str(chat_id))].append((claim, payload))

                for (product_id, chat_id), items in grouped.items():
                    group_claims = [item[0] for item in items]
                    group_payloads = [item[1] for item in items]
                    try:
                        # 前面可能处理了其他分组；发送前续租，失去任一成员租约就不触碰该批次。
                        renewed = []
                        for claim in group_claims:
                            renewed.append(
                                await extend_notification_lease(
                                    redis_client,
                                    queue_key,
                                    claim,
                                    lease_seconds=_NOTIFICATION_LEASE_SECONDS,
                                )
                            )
                        if not all(renewed):
                            logger.warning(
                                "通知分组租约已失效，跳过本轮处理: client_id=%s product_id=%s",
                                client_id,
                                product_id,
                            )
                            continue

                        await _process_product_group(
                            db,
                            redis_client,
                            queue_key=queue_key,
                            frequency=frequency,
                            client_id=client_id,
                            product_id=product_id,
                            telegram_chat_id=chat_id,
                            claims=group_claims,
                            notifications=group_payloads,
                            result=result,
                        )
                    except Exception as exc:
                        # 未完成数据库批次持久化时不 ACK；processing 租约到期后会恢复。
                        logger.exception(
                            "通知产品分组处理失败: frequency=%s, client_id=%s, product_id=%s",
                            frequency,
                            client_id,
                            product_id,
                        )
                        result["success"] = False
                        result["errors"].append(
                            f"通知分组处理失败: client_id={client_id}, product_id={product_id}, "
                            f"error_type={type(exc).__name__}"
                        )
        except Exception as exc:
            logger.exception("通知队列处理失败: frequency=%s, queue_key=%s", frequency, queue_key)
            result["success"] = False
            result["errors"].append(
                f"通知队列处理失败: queue_key={queue_key}, error_type={type(exc).__name__}"
            )

    return result
