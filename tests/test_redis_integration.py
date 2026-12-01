"""真实 Redis 隔离集成测试：验证短链接计数 Lua 脚本的原子行为。

仅在 CI 临时 Redis service 或显式隔离测试 Redis 中运行；
没有 REDIS_INTEGRATION_URL 时自动跳过，绝不读取应用生产配置。
"""
from __future__ import annotations

import json

import asyncio
import ipaddress
import os
import uuid
from datetime import datetime
from urllib.parse import urlsplit

import pytest
from redis.asyncio import Redis

from app.core import short_link_click_counter as counter
from app.core.cap.redis_counter import RedisCapManager
from app.core.postback.notifier import _enqueue_notification_with_limit
from app.scheduler_module.notification_queue_registry import (
    discover_registered_notification_queues,
    register_notification_queues,
    registry_key,
    remove_empty_notification_queue,
)
from app.scheduler_module.notification_queue import (
    acknowledge_notification,
    claim_notification,
    dead_letter_notification,
    extend_notification_lease,
    reclaim_expired_notifications,
)
from app.core.infrastructure.cache_advanced import DistributedLock


REDIS_URL = os.getenv("REDIS_INTEGRATION_URL")


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return False


def _is_isolated_redis_url(url: str | None) -> bool:
    if not url:
        return False
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme in {"redis", "rediss"}
            and _is_loopback_host(parsed.hostname)
            and parsed.port in (None, 6379)
            and parsed.path.strip("/") == "14"
        )
    except ValueError:
        return False


_SAFE_REDIS_TARGET = (
    os.getenv("UNIT_TEST") == "1"
    and os.getenv("GITHUB_ACTIONS") == "true"
    and os.getenv("REDIS_INTEGRATION_ALLOW_DESTRUCTIVE_TESTS") == "1"
    and _is_isolated_redis_url(REDIS_URL)
)

# 这些测试会向 Redis 写入并删除 key；禁止因环境变量误配置而连接远程/生产 Redis。
if (os.getenv("GITHUB_ACTIONS") == "true" or (os.getenv("UNIT_TEST") == "1" and REDIS_URL)) and not _SAFE_REDIS_TARGET:
    raise RuntimeError(
        "拒绝执行 Redis 集成测试：必须使用 loopback Redis DB14，"
        "并显式设置 REDIS_INTEGRATION_ALLOW_DESTRUCTIVE_TESTS=1"
    )

pytestmark = pytest.mark.skipif(
    not _SAFE_REDIS_TARGET,
    reason="仅在 GitHub Actions 临时 Redis DB14 服务中运行",
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("redis://127.0.0.1:6379/14", True),
        ("redis://[::1]:6379/14", True),
        ("redis://localhost:6379/14", True),
        ("redis://127.0.0.1:6379/0", False),
        ("redis://192.0.2.10:6379/14", False),
        ("redis://redis.internal:6379/14", False),
        ("http://127.0.0.1:6379/14", False),
        (None, False),
    ],
)
def test_redis_integration_guard_requires_loopback_db14(url, expected):
    assert _is_isolated_redis_url(url) is expected


@pytest.mark.asyncio
async def test_real_redis_claim_pending_batch_and_decrement_acknowledged_counter():
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    suffix = uuid.uuid4().hex
    active_key = f"ci:short-link:active:{suffix}"
    pending_key = f"ci:short-link:pending:{suffix}"
    counter_key = f"ci:short-link:counter:{suffix}"

    try:
        assert await redis.ping() is True

        # 活跃计数转 pending 必须由单条 Lua 脚本原子完成。
        await redis.set(active_key, 12)
        claimed = await redis.eval(
            counter._CLAIM_COUNTER_BATCH_LUA,
            2,
            active_key,
            pending_key,
        )
        assert claimed == 12
        assert await redis.get(active_key) is None
        assert await redis.get(pending_key) == "12"

        # pending 已存在时禁止覆盖；活跃计数必须保留，等待后续批次。
        await redis.set(active_key, 3)
        duplicate_claim = await redis.eval(
            counter._CLAIM_COUNTER_BATCH_LUA,
            2,
            active_key,
            pending_key,
        )
        assert duplicate_claim == -1
        assert await redis.get(active_key) == "3"
        assert await redis.get(pending_key) == "12"

        # 只有在 DB 入账成功后才调用的扣减脚本，按快照精确扣减。
        await redis.set(counter_key, 12)
        first_ack = await redis.eval(
            counter._DECREMENT_COUNTER_LUA,
            1,
            counter_key,
            5,
        )
        assert first_ack == 1
        assert await redis.get(counter_key) == "7"

        final_ack = await redis.eval(
            counter._DECREMENT_COUNTER_LUA,
            1,
            counter_key,
            7,
        )
        assert final_ack == 1
        assert await redis.get(counter_key) is None
    finally:
        await redis.delete(active_key, pending_key, counter_key)
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_short_link_sync_lock_contention_is_explicit_skip(monkeypatch):
    """真实 Redis 持有全局刷盘锁时，任务必须跳过且不能触碰数据库。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    lock_key = f"{counter.SYNC_LOCK_PREFIX}global"
    owner_token = f"ci-owner-{uuid.uuid4().hex}"

    async def fake_get_redis_client():
        return redis

    def unexpected_db_session():
        raise AssertionError("lock contention must not create or access a DB session")

    monkeypatch.setattr(counter, "get_redis_client", fake_get_redis_client)
    monkeypatch.setattr(counter, "AsyncSessionLocal", unexpected_db_session)

    try:
        assert await redis.ping() is True
        acquired = await redis.set(
            lock_key, owner_token, nx=True, ex=counter.SYNC_LOCK_TIMEOUT
        )
        assert acquired is True

        result = await counter.sync_click_counts_to_db(object())

        assert isinstance(result, counter.ClickCounterSyncSkipped)
        assert result.reason == "lock_contended"
        assert result == 0
        assert await redis.get(lock_key) == owner_token
    finally:
        await redis.eval(
            """
            if redis.call("get", KEYS[1]) == ARGV[1] then
                return redis.call("del", KEYS[1])
            end
            return 0
            """,
            1,
            lock_key,
            owner_token,
        )
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_distributed_lock_release_is_atomic_and_owner_scoped():
    """旧锁释放不能删除同 key 上由新请求持有的锁。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    key = f"ci:cache:lock:{uuid.uuid4().hex}"
    old_owner = "old-owner-token"
    new_owner = "new-owner-token"

    try:
        assert await redis.set(key, old_owner, nx=True, ex=30) is True
        # 模拟旧锁过期后另一个请求重新获取同一 key。
        await redis.set(key, new_owner, ex=30)

        old_release = await redis.eval(
            DistributedLock._RELEASE_LUA,
            1,
            key,
            old_owner,
        )
        assert old_release == 0
        assert await redis.get(key) == new_owner

        new_release = await redis.eval(
            DistributedLock._RELEASE_LUA,
            1,
            key,
            new_owner,
        )
        assert new_release == 1
        assert await redis.get(key) is None
    finally:
        await redis.delete(key)
        await redis.aclose()



@pytest.mark.asyncio
async def test_real_redis_cap_rollback_preserves_token_when_counter_is_zero():
    """异常归零的计数器不得让回滚脚本静默删除 reservation 证据。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    suffix = uuid.uuid4().hex
    counter_key = f"ci:cap:counter:{suffix}"
    token_key = f"ci:cap:reservation:{suffix}"

    try:
        assert await redis.ping() is True
        await redis.set(counter_key, 0)
        await redis.set(token_key, "1")

        result = await redis.eval(
            RedisCapManager._ROLLBACK_RESERVATION_LUA,
            2,
            counter_key,
            token_key,
        )

        assert result == -2
        assert await redis.get(counter_key) == "0"
        assert await redis.get(token_key) == "1"

        # 正常正数计数器只扣减一次，并留下持久化墓碑供 MySQL ACK 恢复。
        await redis.set(counter_key, 2)
        normal_result = await redis.eval(
            RedisCapManager._ROLLBACK_RESERVATION_LUA,
            2,
            counter_key,
            token_key,
        )
        assert normal_result == 1
        assert await redis.get(counter_key) == "1"
        assert await redis.get(token_key) == "ROLLED_BACK"
        assert await redis.ttl(token_key) == -1
    finally:
        await redis.delete(counter_key, token_key)
        await redis.aclose()



@pytest.mark.asyncio
async def test_real_redis_cap_reservation_token_lifetime_and_corrupt_counter_fail_closed():
    """验证账本 token 无固定 TTL、稳定 token 幂等，以及损坏计数值 fail-closed。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    suffix = uuid.uuid4().hex
    daily_key = f"ci:cap:daily:{suffix}"
    daily_token = f"{daily_key}:reservation:stable-token"
    total_key = f"ci:cap:total:{suffix}"
    total_token = f"{total_key}:reservation:stable-token"
    corrupt_key = f"ci:cap:corrupt:{suffix}"
    corrupt_token = f"{corrupt_key}:reservation:stable-token"
    fraction_key = f"ci:cap:fraction:{suffix}"
    fraction_token = f"{fraction_key}:reservation:stable-token"

    try:
        assert await redis.ping() is True

        first = await redis.eval(
            RedisCapManager._RESERVE_LUA, 2,
            daily_key, daily_token, 48 * 3600, 3, 10, 0,
        )
        assert first == 4
        assert await redis.ttl(daily_key) > 0
        assert await redis.ttl(daily_token) == -1

        # 相同 token 重试只返回原计数，不重复 INCR。
        retry = await redis.eval(
            RedisCapManager._RESERVE_LUA, 2,
            daily_key, daily_token, 48 * 3600, 3, 10, 0,
        )
        assert retry == 4
        assert await redis.get(daily_key) == "4"
        assert await redis.ttl(daily_token) == -1

        # 已有 token 的幂等重试也必须拒绝损坏的非整数计数，且保留 token 证据。
        await redis.set(daily_key, "4.5")
        corrupt_retry = await redis.eval(
            RedisCapManager._RESERVE_LUA, 2,
            daily_key, daily_token, 48 * 3600, 3, 10, 0,
        )
        assert corrupt_retry == -2
        assert await redis.get(daily_key) == "4.5"
        assert await redis.get(daily_token) == "1"
        await redis.set(daily_key, 4)

        # Total counter 和活动 token 都必须持久化，直到账本终态清理 token。
        total = await redis.eval(
            RedisCapManager._RESERVE_LUA, 2,
            total_key, total_token, 0, 7, 10, 0,
        )
        assert total == 8
        assert await redis.ttl(total_key) == -1
        assert await redis.ttl(total_token) == -1

        # 已存在但非整数的 Redis counter 不能被 DB 初值覆盖。
        await redis.set(corrupt_key, "not-an-integer")
        corrupt_result = await redis.eval(
            RedisCapManager._RESERVE_LUA, 2,
            corrupt_key, corrupt_token, 48 * 3600, 0, 10, 0,
        )
        assert corrupt_result == -2
        assert await redis.get(corrupt_key) == "not-an-integer"
        assert await redis.get(corrupt_token) is None

        invalid_baseline = await redis.eval(
            RedisCapManager._RESERVE_LUA, 2,
            f"{corrupt_key}:baseline", f"{corrupt_token}:baseline",
            48 * 3600, "not-an-integer", 10, 0,
        )
        invalid_limit = await redis.eval(
            RedisCapManager._RESERVE_LUA, 2,
            f"{corrupt_key}:limit", f"{corrupt_token}:limit",
            48 * 3600, 0, 0, 0,
        )
        assert invalid_baseline == -2
        assert invalid_limit == -2

        # 回滚遇到非整数计数时也必须保留 token，不能先删证据再让 DECR 抛错。
        await redis.set(fraction_key, "1.5")
        await redis.set(fraction_token, "1")
        fraction_rollback = await redis.eval(
            RedisCapManager._ROLLBACK_RESERVATION_LUA, 2,
            fraction_key, fraction_token,
        )
        assert fraction_rollback == -2
        assert await redis.get(fraction_key) == "1.5"
        assert await redis.get(fraction_token) == "1"

        # 正常 rollback 只撤销一次并留下墓碑；重复 rollback 读取原结果，绝不二次 DECR。
        rollback = await redis.eval(
            RedisCapManager._ROLLBACK_RESERVATION_LUA, 2,
            daily_key, daily_token,
        )
        assert rollback == 3
        duplicate_rollback = await redis.eval(
            RedisCapManager._ROLLBACK_RESERVATION_LUA, 2,
            daily_key, daily_token,
        )
        assert duplicate_rollback == 3
        assert await redis.get(daily_key) == "3"
        assert await redis.get(daily_token) == "ROLLED_BACK"
        assert await redis.ttl(daily_token) == -1
    finally:
        await redis.delete(
            daily_key, daily_token, total_key, total_token,
            corrupt_key, corrupt_token, fraction_key, fraction_token,
            f"{corrupt_key}:baseline", f"{corrupt_token}:baseline",
            f"{corrupt_key}:limit", f"{corrupt_token}:limit",
        )
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_rejects_reservation_reuse_after_rollback(monkeypatch):
    """回滚墓碑必须阻止同一 reservation 再次被当作有效预留。"""
    from app.core.cap.redis_counter import (
        RedisCapManager,
        get_daily_cap_key,
    )

    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    offer_id = int(uuid.uuid4().int % 900_000_000) + 100_000_000
    publisher_id = int(uuid.uuid4().int % 900_000_000) + 100_000_000
    reservation_id = uuid.uuid4().hex
    business_date = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    counter_key = get_daily_cap_key(offer_id, business_date, publisher_id)
    token_key = f"{counter_key}:reservation:{reservation_id}"
    try:
        async def isolated_redis_client():
            return redis

        from app.core.cap import redis_counter as redis_counter_module
        monkeypatch.setattr(
            redis_counter_module, "get_redis_client", isolated_redis_client
        )
        assert await RedisCapManager.check_and_increment_daily(
                offer_id,
                limit=10,
                publisher_id=publisher_id,
                initial_value=0,
                reservation_id=reservation_id,
                reservation_date=business_date,
            ) is True
        assert await RedisCapManager.decrement_daily(
            offer_id,
            publisher_id,
            reservation_date=business_date,
            reservation_id=reservation_id,
        ) == 0
        assert await redis.get(token_key) == "ROLLED_BACK"

        with pytest.raises(RuntimeError, match="已回滚"):
            await RedisCapManager.check_and_increment_daily(
                offer_id,
                limit=10,
                publisher_id=publisher_id,
                initial_value=0,
                reservation_id=reservation_id,
                reservation_date=business_date,
            )

        assert await redis.get(counter_key) == "0"
        assert await redis.get(token_key) == "ROLLED_BACK"
    finally:
        await redis.delete(counter_key, token_key)
        await redis.aclose()

@pytest.mark.asyncio
async def test_real_redis_telegram_shared_backoff_ttl_never_shrinks():
    """较短的 retry_after 不得覆盖更长的 Redis 共享 backoff。"""
    from app.core.telegram import message_sender

    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    key = f"ci:telegram:backoff:{uuid.uuid4().hex}"

    try:
        assert await redis.ping() is True

        first = await redis.eval(
            message_sender._UPDATE_BACKOFF_MAX_TTL_LUA,
            1,
            key,
            120,
            "1",
        )
        assert first >= 120_000
        first_ttl = await redis.pttl(key)
        assert first_ttl >= 119_000

        shorter = await redis.eval(
            message_sender._UPDATE_BACKOFF_MAX_TTL_LUA,
            1,
            key,
            5,
            "1",
        )
        assert shorter >= 0
        assert await redis.pttl(key) >= first_ttl - 250

        longer = await redis.eval(
            message_sender._UPDATE_BACKOFF_MAX_TTL_LUA,
            1,
            key,
            180,
            "1",
        )
        assert longer >= 180_000
        assert await redis.pttl(key) >= 179_000
    finally:
        await redis.delete(key)
        await redis.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(("frequency", "ttl_seconds"), [("hourly", 7200), ("daily", 172800)])
async def test_real_redis_notification_queue_capacity_is_atomic(frequency, ttl_seconds):
    """并发入队竞争最后容量槽位时不得超过上限，且入队与 TTL 同步原子提交。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    queue_key = f"notification_queue:{frequency}:ci-{uuid.uuid4().hex}"
    max_size = 7
    try:
        assert await redis.ping() is True
        results = await asyncio.gather(*(
            _enqueue_notification_with_limit(
                redis,
                queue_key,
                f'{{"notification_id":{index}}}',
                ttl_seconds,
                max_size=max_size,
            )
            for index in range(32)
        ))

        assert sum(result > 0 for result in results) == max_size
        assert sum(result == 0 for result in results) == 32 - max_size
        assert await redis.llen(queue_key) == max_size
        assert await redis.zscore(registry_key(frequency), queue_key) is not None
        assert await redis.ttl(queue_key) > ttl_seconds - 5
        assert await redis.ttl(queue_key) <= ttl_seconds

        # 容量已满时拒绝写入，不得改变已有列表长度或内容。
        before = await redis.lrange(queue_key, 0, -1)
        rejected = await _enqueue_notification_with_limit(
            redis, queue_key, '{"notification_id":"overflow"}',
            ttl_seconds, max_size=max_size,
        )
        assert rejected == 0
        assert await redis.lrange(queue_key, 0, -1) == before
    finally:
        await redis.delete(queue_key)
        await redis.zrem(registry_key(frequency), queue_key)
        await redis.aclose()



@pytest.mark.asyncio
async def test_real_redis_notification_claim_is_atomic_and_ack_is_owner_scoped():
    """并发消费者只能领取一次；ACK 只移除自己的 processing 信封。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    queue_key = f"notification_queue:hourly:ci-{uuid.uuid4().hex}"
    processing_key = f"{queue_key}:processing"
    try:
        assert await redis.ping() is True
        await redis.lpush(queue_key, '{"notification_id":"oldest"}')
        claims = await asyncio.gather(*(
            claim_notification(redis, queue_key, delivery_id=f"worker-{i}", now_ms=1000)
            for i in range(12)
        ))
        claimed = [item for item in claims if item is not None]
        assert len(claimed) == 1
        assert claimed[0].payload == '{"notification_id":"oldest"}'
        assert await redis.zcard(processing_key) == 1
        sequence_key = f"{queue_key}:claim_sequence"
        assert await redis.exists(sequence_key) == 1
        assert await acknowledge_notification(redis, queue_key, claimed[0]) is True
        assert await acknowledge_notification(redis, queue_key, claimed[0]) is False
        assert await redis.zcard(processing_key) == 0
        # 队列彻底空闲后序号 key 被原子清理；再次入队可从新生命周期开始。
        assert await redis.exists(sequence_key) == 0
        await redis.lpush(queue_key, '{"notification_id":"next-lifecycle"}')
        next_claim = await claim_notification(redis, queue_key, delivery_id="next-lifecycle", now_ms=2000)
        assert next_claim is not None
        assert json.loads(next_claim.envelope)["sequence"] == 1
    finally:
        await redis.delete(queue_key, processing_key, f"{queue_key}:dead_letter", f"{queue_key}:claim_sequence")
        await redis.zrem(registry_key("hourly"), queue_key)
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_notification_expired_lease_reclaims_in_original_fifo_order():
    """过期 processing 租约回收后，主队列仍按旧生产者 FIFO 方向消费。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    queue_key = f"notification_queue:daily:ci-{uuid.uuid4().hex}"
    processing_key = f"{queue_key}:processing"
    try:
        assert await redis.ping() is True
        # 生产者 LPUSH；消费者 RPOP，因此 first 是最旧消息。
        await redis.lpush(queue_key, "oldest")
        await redis.lpush(queue_key, "middle")
        await redis.lpush(queue_key, "newest")
        first = await claim_notification(redis, queue_key, delivery_id="first", now_ms=1000)
        second = await claim_notification(redis, queue_key, delivery_id="second", now_ms=1000)
        assert first.payload == "oldest"
        assert second.payload == "middle"
        assert await reclaim_expired_notifications(
            redis, queue_key, now_ms=1000 + 301000, limit=10
        ) == 2
        assert await redis.zcard(processing_key) == 0
        assert await redis.rpop(queue_key) == "oldest"
        assert await redis.rpop(queue_key) == "middle"
        assert await redis.rpop(queue_key) == "newest"
    finally:
        await redis.delete(queue_key, processing_key, f"{queue_key}:dead_letter")
        await redis.zrem(registry_key("daily" if ":daily:" in queue_key else "hourly"), queue_key)
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_notification_dead_letter_is_atomic_and_bounded():
    """永久失败消息原子移入有界死信队列，不能重复移入。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    queue_key = f"notification_queue:hourly:ci-{uuid.uuid4().hex}"
    processing_key = f"{queue_key}:processing"
    dead_key = f"{queue_key}:dead_letter"
    try:
        assert await redis.ping() is True
        await redis.lpush(queue_key, '{"notification_id":"invalid"}')
        claim = await claim_notification(redis, queue_key, delivery_id="dead-1", now_ms=1000)
        assert claim is not None
        # 死信容量已满时拒绝迁移，并保留 processing 证据，不能覆盖/丢弃旧死信。
        await redis.lpush(dead_key, json.dumps({"id": "older-dead-letter"}))
        with pytest.raises(RuntimeError, match="dead_letter_capacity_exceeded"):
            await dead_letter_notification(
                redis, queue_key, claim, reason="invalid_payload", now_ms=2000, max_entries=1
            )
        assert await redis.zcard(processing_key) == 1
        assert len(await redis.lrange(dead_key, 0, -1)) == 1

        # 运维清理出容量后可重试迁移；重复迁移仍然幂等。
        await redis.delete(dead_key)
        assert await dead_letter_notification(
            redis, queue_key, claim, reason="invalid_payload", now_ms=2500, max_entries=1
        ) is True
        assert await dead_letter_notification(
            redis, queue_key, claim, reason="duplicate", now_ms=3000, max_entries=1
        ) is False
        assert await redis.zcard(processing_key) == 0
        assert await redis.exists(f"{queue_key}:claim_sequence") == 0
        entries = await redis.lrange(dead_key, 0, -1)
        assert len(entries) == 1
        dead = json.loads(entries[0])
        assert dead["id"] == "dead-1"
        assert dead["payload"] == '{"notification_id":"invalid"}'
        assert dead["reason"] == "invalid_payload"
    finally:
        await redis.delete(queue_key, processing_key, dead_key)
        await redis.aclose()



@pytest.mark.asyncio
async def test_real_redis_consumer_recovers_when_only_processing_key_remains(monkeypatch):
    """主列表因 RPOP 变空被 Redis 删除后，消费者仍能从 processing key 发现并回收。"""
    from app.scheduler_module import notification_summary_consumer as consumer

    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    queue_key = f"notification_queue:hourly:{uuid.uuid4().int % 900000000 + 100000000}"
    processing_key = f"{queue_key}:processing"
    dead_key = f"{queue_key}:dead_letter"
    sequence_key = f"{queue_key}:claim_sequence"
    try:
        assert await redis.ping() is True
        await redis.lpush(queue_key, "{malformed")
        claim = await claim_notification(redis, queue_key, delivery_id="expired-only-processing")
        assert claim is not None
        assert await redis.exists(queue_key) == 0
        assert await redis.exists(processing_key) == 1

        # 让租约立即过期；消费者只能通过派生 key 反向发现基础队列。
        await redis.zadd(processing_key, {claim.envelope: 1})

        async def isolated_redis():
            return redis

        async def no_db_reconciliation(_db):
            return 0

        monkeypatch.setattr(consumer, "get_redis_client", isolated_redis)
        monkeypatch.setattr(
            consumer, "reconcile_expired_notification_summary_sends", no_db_reconciliation
        )
        result = await consumer.process_notification_summary_frequency(
            object(), frequency="hourly"
        )

        assert result["success"] is True
        assert await redis.zcard(processing_key) == 0
        dead_entries = await redis.lrange(dead_key, 0, -1)
        assert len(dead_entries) == 1
        dead_entry = json.loads(dead_entries[0])
        # 租约回收后重新领取会生成新的 delivery id；应验证原始消息体未丢失。
        assert dead_entry["payload"] == "{malformed"
    finally:
        await redis.delete(queue_key, processing_key, dead_key, sequence_key)
        await redis.zrem(registry_key("hourly"), queue_key)
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_notification_leases_use_redis_server_clock():
    """领取、续租、回收和死信时间戳统一使用 Redis 服务端时钟。"""
    from app.scheduler_module import notification_queue

    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    queue_key = f"notification_queue:hourly:clock-{uuid.uuid4().hex}"
    processing_key = f"{queue_key}:processing"
    dead_key = f"{queue_key}:dead_letter"
    sequence_key = f"{queue_key}:claim_sequence"

    try:
        assert await redis.ping() is True
        await redis.lpush(queue_key, "clock-sensitive-payload")

        # 生产调用不传本机时间；租约截止时间必须落在 Redis TIME 的未来窗口内。
        claim = await claim_notification(
            redis, queue_key, delivery_id="server-clock-claim", lease_seconds=60
        )
        assert claim is not None
        redis_seconds, redis_microseconds = await redis.time()
        redis_now_ms = redis_seconds * 1000 + redis_microseconds // 1000
        claim_score = float(await redis.zscore(processing_key, claim.envelope))
        assert redis_now_ms + 58_000 <= claim_score <= redis_now_ms + 60_000

        assert await extend_notification_lease(
            redis, queue_key, claim, lease_seconds=90
        ) is True
        redis_seconds, redis_microseconds = await redis.time()
        redis_now_ms = redis_seconds * 1000 + redis_microseconds // 1000
        extended_score = float(await redis.zscore(processing_key, claim.envelope))
        assert redis_now_ms + 88_000 <= extended_score <= redis_now_ms + 90_000

        # 直接将该租约设为已过期；reclaim 不传 Worker 时间，必须按 Redis TIME 回收。
        await redis.zadd(processing_key, {claim.envelope: redis_now_ms - 1})
        assert await reclaim_expired_notifications(redis, queue_key, limit=10) == 1
        assert await redis.rpop(queue_key) == "clock-sensitive-payload"

        # 死信时间戳同样由 Redis TIME 生成，而不是 Worker 本机时间。
        await redis.lpush(queue_key, "permanently-invalid")
        dead_claim = await claim_notification(
            redis, queue_key, delivery_id="server-clock-dead", lease_seconds=60
        )
        assert dead_claim is not None
        assert await dead_letter_notification(
            redis, queue_key, dead_claim, reason="invalid_payload"
        ) is True
        dead_entry = json.loads((await redis.lrange(dead_key, 0, -1))[0])
        redis_seconds, redis_microseconds = await redis.time()
        redis_now_ms = redis_seconds * 1000 + redis_microseconds // 1000
        assert redis_now_ms - 2_000 <= dead_entry["failed_at_ms"] <= redis_now_ms
        assert dead_entry["reason"] == "invalid_payload"

        # 这些生产路径不能再依赖 Python time.time()。
        assert "redis.call('TIME')" in notification_queue._CLAIM_LUA
        assert "redis.call('TIME')" in notification_queue._EXTEND_LEASE_LUA
        assert "redis.call('TIME')" in notification_queue._RECLAIM_EXPIRED_LUA
        assert "redis.call('TIME')" in notification_queue._DEAD_LETTER_LUA
    finally:
        await redis.delete(queue_key, processing_key, dead_key, sequence_key)
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_notification_enqueue_registry_ack_cleanup_and_race():
    """生产者登记与入队原子提交；ACK/清理不能与新入队发生丢失竞态。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    queue_key = f"notification_queue:hourly:registry-race-{uuid.uuid4().hex}"
    registry = registry_key("hourly")
    try:
        assert await redis.ping() is True
        await redis.delete(queue_key, f"{queue_key}:processing", f"{queue_key}:claim_sequence")
        assert await _enqueue_notification_with_limit(
            redis, queue_key, '{"id":"one"}', 7200, max_size=10
        ) == 1
        assert await redis.zscore(registry, queue_key) is not None

        claim = await claim_notification(redis, queue_key, delivery_id="registry-ack")
        assert claim is not None
        assert await acknowledge_notification(redis, queue_key, claim) is True
        assert await redis.zscore(registry, queue_key) is None
        assert await redis.exists(f"{queue_key}:claim_sequence") == 0

        # 并发执行空队列清理与新生产者入队。Redis Lua 串行化后，非空队列必须仍注册。
        await asyncio.gather(
            remove_empty_notification_queue(redis, queue_key),
            _enqueue_notification_with_limit(
                redis, queue_key, '{"id":"concurrent"}', 7200, max_size=10
            ),
        )
        assert await redis.llen(queue_key) == 1
        assert await redis.zscore(registry, queue_key) is not None
    finally:
        await redis.delete(
            queue_key, f"{queue_key}:processing", f"{queue_key}:claim_sequence",
        )
        await redis.zrem(registry, queue_key)
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_notification_registry_due_paging_is_fair_and_revisits_processing_queues():
    """新入队队列可重置发现优先级；分页公平轮转，processing-only 按租约时间再发现。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    suffix = uuid.uuid4().hex
    registry = registry_key("daily")
    scan_cursor = "notification_queue_registry:daily:scan_cursor"
    lock_key = "notification_queue_registry:daily:lock"
    keys = [f"notification_queue:daily:registry-{suffix}-{i:04d}" for i in range(205)]
    try:
        assert await redis.ping() is True
        await redis.delete(registry, scan_cursor, lock_key)
        assert await register_notification_queues(redis, "daily", keys) == len(keys)
        for queue_key in keys:
            await redis.lpush(queue_key, "pending")

        first = await discover_registered_notification_queues(redis, "daily")
        await asyncio.sleep(0.01)
        second = await discover_registered_notification_queues(redis, "daily")
        await asyncio.sleep(0.01)
        third = await discover_registered_notification_queues(redis, "daily")
        assert len(first) == 100
        assert len(second) == 100
        assert len(third) == 100
        assert set(first + second + third) == set(keys)

        # 新消息入队会把队列 score 重置为 0，优先于已处理后推迟的成员。


        # 新消息入队会把已被推迟的成员重新设置为 0，立即变为 due。
        hot_queue = first[0]
        await _enqueue_notification_with_limit(
            redis, hot_queue, '{"id":"new-arrival"}', 172800, max_size=1000
        )
        due_again = await discover_registered_notification_queues(redis, "daily")
        assert hot_queue in due_again
    finally:
        await redis.delete(registry, scan_cursor, lock_key, *keys)
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_notification_registry_prunes_only_empty_entries_and_fails_closed(monkeypatch):
    """注册表达到容量时只清理确认空闲的队列；活跃队列不能被挤出注册表。"""
    import app.scheduler_module.notification_queue_registry as registry_module

    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    registry = registry_key("hourly")
    first = f"notification_queue:hourly:capacity-{uuid.uuid4().hex}-1"
    second = f"notification_queue:hourly:capacity-{uuid.uuid4().hex}-2"
    third = f"notification_queue:hourly:capacity-{uuid.uuid4().hex}-3"
    try:
        assert await redis.ping() is True
        monkeypatch.setattr(registry_module, "_REGISTRY_MAX_ENTRIES", 1)
        assert await register_notification_queues(redis, "hourly", [first]) == 1
        await redis.lpush(first, "active")
        assert await register_notification_queues(redis, "hourly", [second]) == -1
        assert await redis.zscore(registry, first) is not None
        assert await redis.zscore(registry, second) is None

        await redis.delete(first)
        assert await register_notification_queues(redis, "hourly", [second]) == 1
        assert await redis.zscore(registry, second) is not None
    finally:
        await redis.delete(first, second, third)
        await redis.zrem(registry, first, second, third)
        await redis.aclose()


@pytest.mark.asyncio
async def test_real_redis_notification_registry_schedules_processing_only_at_lease_expiry():
    """processing-only 队列不会被过早轮询，并会在 Redis 租约到期时重新 due。"""
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    queue_key = f"notification_queue:daily:lease-due-{uuid.uuid4().hex}"
    processing_key = f"{queue_key}:processing"
    registry = registry_key("daily")
    envelope = json.dumps(
        {"id": "lease-due", "payload": '{"id":"pending"}', "sequence": 1}
    )
    try:
        assert await redis.ping() is True
        seconds, microseconds = await redis.time()
        due_at_ms = seconds * 1000 + microseconds // 1000 + 500
        await redis.zadd(processing_key, {envelope: due_at_ms})
        assert await register_notification_queues(redis, "daily", [queue_key]) == 1

        # 租约尚未到期，队列不能提前进入消费者工作页。
        assert await discover_registered_notification_queues(redis, "daily") == []
        await asyncio.sleep(0.55)

        # 到期后，processing-only 队列重新变为 due，消费者可执行 reclaim。
        due_queues = await discover_registered_notification_queues(redis, "daily")
        assert queue_key in due_queues
        assert await redis.zscore(registry, queue_key) <= due_at_ms
    finally:
        await redis.delete(queue_key, processing_key, f"{queue_key}:claim_sequence")
        await redis.zrem(registry, queue_key)
        await redis.aclose()
