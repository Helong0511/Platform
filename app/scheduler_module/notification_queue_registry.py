"""汇总通知队列注册表：原子登记、到期调度与旧队列渐进回填。"""
from __future__ import annotations

import logging
import uuid

logger = logging.getLogger(__name__)

_REGISTRY_MAX_ENTRIES = 100000
_REGISTRY_PRUNE_BATCH = 500
_REGISTRY_PAGE_SIZE = 100
_REGISTRY_LOCK_SECONDS = 30

_REGISTER_QUEUES_LUA = """
local new_queues = {}
local initial_score = tonumber(ARGV[3])
if initial_score < 0 then
    local redis_time = redis.call('TIME')
    initial_score = tonumber(redis_time[1]) * 1000
        + math.floor(tonumber(redis_time[2]) / 1000)
        + math.abs(initial_score)
end
for i = 4, #ARGV do
    local queue = ARGV[i]
    if not redis.call('ZSCORE', KEYS[1], queue) then
        table.insert(new_queues, queue)
    end
end
if redis.call('ZCARD', KEYS[1]) + #new_queues > tonumber(ARGV[1]) then
    local stale = redis.call('ZRANGE', KEYS[1], 0, tonumber(ARGV[2]) - 1)
    for _, candidate in ipairs(stale) do
        if redis.call('LLEN', candidate) == 0
            and redis.call('ZCARD', candidate .. ':processing') == 0 then
            redis.call('ZREM', KEYS[1], candidate)
            redis.call('DEL', candidate .. ':claim_sequence')
        end
    end
end
-- 容量预检通过后才批量写入，避免失败返回前留下半批注册项。
if redis.call('ZCARD', KEYS[1]) + #new_queues > tonumber(ARGV[1]) then
    return -1
end
for _, queue in ipairs(new_queues) do
    local score = initial_score
    if redis.call('LLEN', queue) == 0 then
        local earliest = redis.call(
            'ZRANGE', queue .. ':processing', 0, 0, 'WITHSCORES'
        )
        if #earliest > 0 then
            -- processing-only 历史队列按真实租约截止时间登记；已过期项立即 due。
            score = tonumber(earliest[2])
        end
    end
    redis.call('ZADD', KEYS[1], score, queue)
end
return #new_queues
"""

_COMMIT_AND_FETCH_DUE_LUA = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return nil
end
redis.call('SET', KEYS[2], ARGV[2])
local redis_time = redis.call('TIME')
local now_ms = tonumber(redis_time[1]) * 1000 + math.floor(tonumber(redis_time[2]) / 1000)
local page = redis.call(
    'ZRANGEBYSCORE', KEYS[3], '-inf', now_ms,
    'LIMIT', 0, tonumber(ARGV[3])
)
for _, queue in ipairs(page) do
    local main_length = redis.call('LLEN', queue)
    local processing_key = queue .. ':processing'
    local processing_count = redis.call('ZCARD', processing_key)
    if main_length > 0 then
        -- 有待处理消息的队列稍后重新进入队尾，避免大队列长期霸占第一页。
        redis.call('ZADD', KEYS[3], now_ms + 1, queue)
    elseif processing_count > 0 then
        -- 仅剩 processing 时，下一次发现时间直接对齐最早租约截止时间。
        local earliest = redis.call('ZRANGE', processing_key, 0, 0, 'WITHSCORES')
        redis.call('ZADD', KEYS[3], tonumber(earliest[2]), queue)
    else
        redis.call('ZREM', KEYS[3], queue)
        redis.call('DEL', queue .. ':claim_sequence')
    end
end
redis.call('DEL', KEYS[1])
return page
"""

_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

_REMOVE_EMPTY_QUEUE_LUA = """
if redis.call('LLEN', KEYS[1]) == 0
    and redis.call('ZCARD', KEYS[2]) == 0 then
    redis.call('DEL', KEYS[4])
    redis.call('ZREM', KEYS[3], ARGV[1])
    return 1
end
return 0
"""


def registry_key(frequency: str) -> str:
    if frequency not in {"hourly", "daily"}:
        raise ValueError("frequency 必须为 hourly 或 daily")
    return f"notification_queue_registry:{frequency}"


async def register_notification_queues(
    redis_client,
    frequency: str,
    queue_keys: list[str],
    *,
    initial_delay_ms: int = 0,
) -> int:
    if not queue_keys:
        return 0
    result = await redis_client.eval(
        _REGISTER_QUEUES_LUA,
        1,
        registry_key(frequency),
        _REGISTRY_MAX_ENTRIES,
        _REGISTRY_PRUNE_BATCH,
        -abs(initial_delay_ms) if initial_delay_ms else 0,
        *sorted(set(queue_keys)),
    )
    return int(result)


async def remove_empty_notification_queue(redis_client, queue_key: str) -> bool:
    parts = queue_key.split(":")
    if len(parts) < 3 or parts[0] != "notification_queue":
        raise ValueError("无效通知队列 key")
    result = await redis_client.eval(
        _REMOVE_EMPTY_QUEUE_LUA,
        4,
        queue_key,
        f"{queue_key}:processing",
        registry_key(parts[1]),
        f"{queue_key}:claim_sequence",
        queue_key,
    )
    return int(result) == 1


async def discover_registered_notification_queues(redis_client, frequency: str) -> list[str]:
    """每轮渐进回填旧队列，再按 Redis 服务端时间获取 due 队列；SCAN COUNT 不是响应硬上限。"""
    registry = registry_key(frequency)
    cursor_key = f"notification_queue_registry:{frequency}:scan_cursor"
    lock_key = f"notification_queue_registry:{frequency}:lock"
    token = uuid.uuid4().hex
    acquired = await redis_client.set(
        lock_key, token, nx=True, ex=_REGISTRY_LOCK_SECONDS
    )
    if not acquired:
        return []

    committed = False
    try:
        # 持续渐进扫描而不是永久停止回填：滚动升级期间仍可能有旧 Worker
        # 使用未注册的旧生产者路径，持续扫描可逐步发现仍然存活的兼容队列。
        scan_cursor = await redis_client.get(cursor_key)
        next_scan_cursor, raw_keys = await redis_client.scan(
            cursor=int(scan_cursor or 0),
            match=f"notification_queue:{frequency}:*",
            count=_REGISTRY_PAGE_SIZE,
        )
        discovered: set[str] = set()
        for raw_key in raw_keys:
            key = raw_key.decode() if isinstance(raw_key, bytes) else str(raw_key)
            # dead_letter 是审计保留区，不需要调度消费；claim_sequence 单独存在
            # 也不代表仍有待处理工作。只有主队列或 processing 才注册。
            if key.endswith(":dead_letter") or key.endswith(":claim_sequence"):
                continue
            if key.endswith(":processing"):
                discovered.add(key[:-len(":processing")])
            else:
                discovered.add(key)
        # 分块避免单次 Lua 参数列表随 Redis SCAN 响应页无界增长。
        ordered_discovered = sorted(discovered)
        for offset in range(0, len(ordered_discovered), _REGISTRY_PAGE_SIZE):
            registered = await register_notification_queues(
                redis_client,
                frequency,
                ordered_discovered[offset:offset + _REGISTRY_PAGE_SIZE],
                initial_delay_ms=1000,
            )
            if registered < 0:
                # 注册表满时不推进旧队列回填游标，但仍处理已登记队列；
                # 已登记队列被消费/清理后，下轮会重试当前 SCAN 页。
                logger.warning(
                    "通知队列注册表容量已满，暂缓历史回填: frequency=%s cursor=%s",
                    frequency,
                    scan_cursor or 0,
                )
                next_scan_cursor = int(scan_cursor or 0)
                break

        page = await redis_client.eval(
            _COMMIT_AND_FETCH_DUE_LUA,
            3,
            lock_key,
            cursor_key,
            registry,
            token,
            str(int(next_scan_cursor)),
            _REGISTRY_PAGE_SIZE,
        )
        if page is None:
            return []
        committed = True
        return sorted(
            item.decode() if isinstance(item, bytes) else str(item)
            for item in page
        )
    finally:
        if not committed:
            await redis_client.eval(_RELEASE_LOCK_LUA, 1, lock_key, token)
