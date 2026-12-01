"""汇总通知 Redis 可靠领取原语。

兼容既有 notification_queue:{hourly|daily}:{client_id} 主队列格式：
生产者仍 LPUSH，消费者仍按 FIFO 从右侧领取。processing/dead-letter 使用同一
queue key 派生的旁路 key，不改变既有生产者入队协议。
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Optional


_CLAIM_LUA = """
local payload = redis.call('RPOP', KEYS[1])
if not payload then
    return nil
end
local now_ms
if ARGV[3] and ARGV[3] ~= '' then
    now_ms = tonumber(ARGV[3]) -- 仅供确定性测试；生产调用使用 Redis 服务端时钟。
else
    local redis_time = redis.call('TIME')
    now_ms = tonumber(redis_time[1]) * 1000 + math.floor(tonumber(redis_time[2]) / 1000)
end
local lease_expires_at_ms = now_ms + tonumber(ARGV[2]) * 1000
local sequence = redis.call('INCR', KEYS[3])
local envelope = cjson.encode({id = ARGV[1], payload = payload, sequence = sequence})
redis.call('ZADD', KEYS[2], lease_expires_at_ms, envelope)
return envelope
"""

_ACK_LUA = """
local removed = redis.call('ZREM', KEYS[2], ARGV[1])
if removed == 1
    and redis.call('LLEN', KEYS[1]) == 0
    and redis.call('ZCARD', KEYS[2]) == 0 then
    -- 入队、领取、ACK 和注册表清理均由 Redis 串行执行。
    redis.call('DEL', KEYS[3])
    redis.call('ZREM', KEYS[4], KEYS[1])
end
return removed
"""

_EXTEND_LEASE_LUA = """
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) then
    return 0
end
local now_ms
if ARGV[3] and ARGV[3] ~= '' then
    now_ms = tonumber(ARGV[3]) -- 仅供确定性测试；生产调用使用 Redis 服务端时钟。
else
    local redis_time = redis.call('TIME')
    now_ms = tonumber(redis_time[1]) * 1000 + math.floor(tonumber(redis_time[2]) / 1000)
end
redis.call('ZADD', KEYS[1], now_ms + tonumber(ARGV[2]) * 1000, ARGV[1])
return 1
"""

_DEAD_LETTER_LUA = """
-- 已迁移/已过期的旧 claim 应保持幂等，即使死信队列当前已满也返回未迁移。
if not redis.call('ZSCORE', KEYS[2], ARGV[1]) then
    return 0
end
-- 死信达到上限时必须保留 processing 项，绝不能通过 LTRIM 静默丢弃旧死信。
if redis.call('LLEN', KEYS[3]) >= tonumber(ARGV[4]) then
    return -1
end
local removed = redis.call('ZREM', KEYS[2], ARGV[1])
if removed == 0 then
    return 0
end
-- 仅当主队列和 processing 都为空时清理序号；死信队列不参与领取序号生命周期。
if redis.call('LLEN', KEYS[1]) == 0 and redis.call('ZCARD', KEYS[2]) == 0 then
    redis.call('DEL', KEYS[4])
    redis.call('ZREM', KEYS[5], KEYS[1])
end
local now_ms
if ARGV[3] and ARGV[3] ~= '' then
    now_ms = tonumber(ARGV[3]) -- 仅供确定性测试；生产调用使用 Redis 服务端时钟。
else
    local redis_time = redis.call('TIME')
    now_ms = tonumber(redis_time[1]) * 1000 + math.floor(tonumber(redis_time[2]) / 1000)
end
local envelope = cjson.decode(ARGV[1])
local dead = cjson.encode({
    id = envelope.id,
    payload = envelope.payload,
    reason = ARGV[2],
    failed_at_ms = now_ms
})
redis.call('LPUSH', KEYS[3], dead)
return 1
"""

_RECLAIM_EXPIRED_LUA = """
local now_ms
if ARGV[1] and ARGV[1] ~= '' then
    now_ms = tonumber(ARGV[1]) -- 仅供确定性测试；生产调用使用 Redis 服务端时钟。
else
    local redis_time = redis.call('TIME')
    now_ms = tonumber(redis_time[1]) * 1000 + math.floor(tonumber(redis_time[2]) / 1000)
end
local expired = redis.call(
    'ZRANGEBYSCORE', KEYS[2], '-inf', now_ms,
    'LIMIT', 0, tonumber(ARGV[2])
)
-- ZSET score 是租约截止时间；按原始领取序号倒序 RPUSH，恢复 FIFO。
local items = {}
for _, member in ipairs(expired) do
    local envelope = cjson.decode(member)
    table.insert(items, {member = member, payload = envelope.payload, sequence = tonumber(envelope.sequence)})
end
table.sort(items, function(a, b) return a.sequence > b.sequence end)
for _, item in ipairs(items) do
    redis.call('RPUSH', KEYS[1], item.payload)
    redis.call('ZREM', KEYS[2], item.member)
end
return #items
"""


@dataclass(frozen=True)
class ClaimedNotification:
    """一次领取的不可变租约信封；ACK 必须使用原始 envelope。"""

    delivery_id: str
    payload: str
    envelope: str


def processing_key(queue_key: str) -> str:
    return f"{queue_key}:processing"


def dead_letter_key(queue_key: str) -> str:
    return f"{queue_key}:dead_letter"


async def claim_notification(
    redis_client,
    queue_key: str,
    *,
    lease_seconds: int = 300,
    delivery_id: Optional[str] = None,
    now_ms: Optional[int] = None,
) -> Optional[ClaimedNotification]:
    """原子地从旧队列领取一条并写入 processing 租约集合。"""
    if lease_seconds <= 0:
        raise ValueError("lease_seconds 必须大于 0")
    token = delivery_id or uuid.uuid4().hex
    test_clock_ms = "" if now_ms is None else int(now_ms)
    envelope = await redis_client.eval(
        _CLAIM_LUA,
        3,
        queue_key,
        processing_key(queue_key),
        f"{queue_key}:claim_sequence",
        token,
        lease_seconds,
        test_clock_ms,
    )
    if envelope is None:
        return None
    if isinstance(envelope, bytes):
        envelope = envelope.decode("utf-8")
    data = json.loads(envelope)
    return ClaimedNotification(
        delivery_id=str(data["id"]),
        payload=str(data["payload"]),
        envelope=envelope,
    )


async def acknowledge_notification(redis_client, queue_key: str, claim: ClaimedNotification) -> bool:
    """仅移除当前领取信封；旧 Worker 无法 ACK 其他领取者的信封。"""
    result = await redis_client.eval(
        _ACK_LUA,
        4,
        queue_key,
        processing_key(queue_key),
        f"{queue_key}:claim_sequence",
        f"notification_queue_registry:{queue_key.split(':')[1]}",
        claim.envelope,
    )
    return int(result) == 1


async def extend_notification_lease(
    redis_client,
    queue_key: str,
    claim: ClaimedNotification,
    *,
    lease_seconds: int = 300,
    now_ms: Optional[int] = None,
) -> bool:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds 必须大于 0")
    test_clock_ms = "" if now_ms is None else int(now_ms)
    result = await redis_client.eval(
        _EXTEND_LEASE_LUA,
        1,
        processing_key(queue_key),
        claim.envelope,
        lease_seconds,
        test_clock_ms,
    )
    return int(result) == 1


async def dead_letter_notification(
    redis_client,
    queue_key: str,
    claim: ClaimedNotification,
    *,
    reason: str,
    now_ms: Optional[int] = None,
    max_entries: int = 10000,
) -> bool:
    """将永久错误从 processing 原子转入有界死信队列。"""
    if max_entries <= 0:
        raise ValueError("max_entries 必须大于 0")
    safe_reason = str(reason).strip()[:256] or "unspecified"
    test_clock_ms = "" if now_ms is None else int(now_ms)
    result = await redis_client.eval(
        _DEAD_LETTER_LUA,
        5,
        queue_key,
        processing_key(queue_key),
        dead_letter_key(queue_key),
        f"{queue_key}:claim_sequence",
        f"notification_queue_registry:{queue_key.split(':')[1]}",
        claim.envelope,
        safe_reason,
        test_clock_ms,
        max_entries,
    )
    result_code = int(result)
    if result_code == -1:
        raise RuntimeError("notification_dead_letter_capacity_exceeded")
    return result_code == 1


async def reclaim_expired_notifications(
    redis_client,
    queue_key: str,
    *,
    now_ms: Optional[int] = None,
    limit: int = 100,
) -> int:
    """原子回收过期租约，恢复至既有主队列的 FIFO 方向。"""
    if limit <= 0:
        raise ValueError("limit 必须大于 0")
    test_clock_ms = "" if now_ms is None else int(now_ms)
    result = await redis_client.eval(
        _RECLAIM_EXPIRED_LUA,
        2,
        queue_key,
        processing_key(queue_key),
        test_clock_ms,
        limit,
    )
    return int(result)
