"""汇总通知队列注册表：原子登记、稳定分页与旧队列渐进回填。"""
from __future__ import annotations

import uuid

_REGISTRY_MAX_ENTRIES = 100000
_REGISTRY_PRUNE_BATCH = 500
_REGISTRY_PAGE_SIZE = 100
_REGISTRY_LOCK_SECONDS = 30

_REGISTER_QUEUES_LUA = """
local added = 0
for i = 3, #ARGV do
    local queue = ARGV[i]
    if not redis.call('ZSCORE', KEYS[1], queue) then
        if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
            local stale = redis.call('ZRANGE', KEYS[1], 0, tonumber(ARGV[2]) - 1)
            for _, candidate in ipairs(stale) do
                if redis.call('LLEN', candidate) == 0
                    and redis.call('ZCARD', candidate .. ':processing') == 0 then
                    redis.call('ZREM', KEYS[1], candidate)
                end
            end
        end
        if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
            return -1
        end
        redis.call('ZADD', KEYS[1], 0, queue)
        added = added + 1
    end
end
return added
"""

_COMMIT_AND_PAGE_LUA = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return nil
end
redis.call('SET', KEYS[2], ARGV[2])
if ARGV[3] == '1' then
    redis.call('SET', KEYS[3], '1')
end
local cursor = redis.call('GET', KEYS[4]) or ''
local minimum = '-'
if cursor ~= '' then
    minimum = '(' .. cursor
end
local page = redis.call('ZRANGEBYLEX', KEYS[5], minimum, '+', 'LIMIT', 0, tonumber(ARGV[4]))
local next_cursor = ''
if #page == tonumber(ARGV[4]) then
    next_cursor = page[#page]
end
redis.call('SET', KEYS[4], next_cursor)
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
    redis.call('ZREM', KEYS[3], ARGV[1])
    return 1
end
return 0
"""


def registry_key(frequency: str) -> str:
    if frequency not in {"hourly", "daily"}:
        raise ValueError("frequency 必须为 hourly 或 daily")
    return f"notification_queue_registry:{frequency}"


async def register_notification_queues(redis_client, frequency: str, queue_keys: list[str]) -> int:
    if not queue_keys:
        return 0
    result = await redis_client.eval(
        _REGISTER_QUEUES_LUA,
        1,
        registry_key(frequency),
        _REGISTRY_MAX_ENTRIES,
        _REGISTRY_PRUNE_BATCH,
        *sorted(set(queue_keys)),
    )
    return int(result)


async def remove_empty_notification_queue(redis_client, queue_key: str) -> bool:
    parts = queue_key.split(":")
    if len(parts) < 3 or parts[0] != "notification_queue":
        raise ValueError("无效通知队列 key")
    result = await redis_client.eval(
        _REMOVE_EMPTY_QUEUE_LUA,
        3,
        queue_key,
        f"{queue_key}:processing",
        registry_key(parts[1]),
        queue_key,
    )
    return int(result) == 1


async def discover_registered_notification_queues(redis_client, frequency: str) -> list[str]:
    """每轮渐进回填一页旧 SCAN 结果，再从注册表稳定分页；SCAN COUNT 不是硬上限。"""
    registry = registry_key(frequency)
    cursor_key = f"notification_queue_registry:{frequency}:scan_cursor"
    done_key = f"notification_queue_registry:{frequency}:backfill_done"
    page_cursor_key = f"notification_queue_registry:{frequency}:page_cursor"
    lock_key = f"notification_queue_registry:{frequency}:lock"
    token = uuid.uuid4().hex
    acquired = await redis_client.set(
        lock_key, token, nx=True, ex=_REGISTRY_LOCK_SECONDS
    )
    if not acquired:
        return []

    committed = False
    try:
        scan_done = await redis_client.get(done_key)
        scan_cursor = await redis_client.get(cursor_key) if not scan_done else None
        next_scan_cursor = int(scan_cursor or 0)
        backfill_complete = bool(scan_done)
        if not scan_done:
            next_scan_cursor, raw_keys = await redis_client.scan(
                cursor=int(scan_cursor or 0),
                match=f"notification_queue:{frequency}:*",
                count=_REGISTRY_PAGE_SIZE,
            )
            discovered: set[str] = set()
            suffixes = (":processing", ":dead_letter", ":claim_sequence")
            for raw_key in raw_keys:
                key = raw_key.decode() if isinstance(raw_key, bytes) else str(raw_key)
                for suffix in suffixes:
                    if key.endswith(suffix):
                        discovered.add(key[:-len(suffix)])
                        break
                else:
                    discovered.add(key)
            registered = await register_notification_queues(
                redis_client, frequency, sorted(discovered)
            )
            if registered < 0:
                raise RuntimeError("notification_queue_registry_capacity_exceeded")
            backfill_complete = int(next_scan_cursor) == 0

        page = await redis_client.eval(
            _COMMIT_AND_PAGE_LUA,
            5,
            lock_key,
            cursor_key,
            done_key,
            page_cursor_key,
            registry,
            token,
            str(int(next_scan_cursor)),
            "1" if backfill_complete else "0",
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
