from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.postback.notifier import PostbackNotifier
from app.core.telegram.message_sender import (
    MAX_RATE_LIMIT_WAIT,
    estimate_telegram_send_timeout_seconds,
)
from app.scheduler_module import notification_summary_consumer as consumer
from app.scheduler_module.notification_queue import ClaimedNotification
from app.services.telegram_notification_service import TelegramNotificationService


class _Scalars:
    def __init__(self, value):
        self.value = value

    def first(self):
        return self.value


class _Result:
    def __init__(self, value):
        self.value = value

    def scalars(self):
        return _Scalars(self.value)


class _Database:
    def __init__(self, values):
        self.values = iter(values)

    async def execute(self, _statement):
        return _Result(next(self.values))


def test_batch_send_lease_covers_telegram_wait_and_retry_budget():
    required_seconds = (
        2 * MAX_RATE_LIMIT_WAIT
        + estimate_telegram_send_timeout_seconds()
        + 120
    )
    assert consumer._NOTIFICATION_LEASE_SECONDS >= required_seconds


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.10", "1.10"),
        (1, "1"),
        (None, "0"),
        ("0.000001", "0.000001"),
    ],
)
def test_summary_amount_uses_decimal(raw, expected):
    assert str(consumer._decimal_amount(raw)) == expected


def test_summary_amount_rejects_non_finite_and_invalid_values():
    with pytest.raises(ValueError, match="invalid_amount"):
        consumer._decimal_amount("NaN")
    with pytest.raises(ValueError, match="invalid_amount"):
        consumer._decimal_amount("not-a-number")


def test_notification_time_normalizes_offsets_before_comparison():
    utc = consumer._notification_time("2026-11-30T12:00:00Z")
    offset = consumer._notification_time("2026-11-30T20:00:00+08:00")
    naive = consumer._notification_time("2026-11-30T12:00:00")
    assert utc == offset
    assert utc == naive
    assert utc.tzinfo is None


@pytest.mark.asyncio
@pytest.mark.parametrize("send_result", [True, False])
async def test_product_group_persists_batch_before_ack_and_external_send(
    monkeypatch, send_result
):
    events = []
    client = object()
    product = object()
    db = _Database([client, product])
    redis = object()
    claim = ClaimedNotification(
        delivery_id="delivery-1",
        payload='{"product_id":7,"telegram_chat_id":"123456789"}',
        envelope='{"id":"delivery-1"}',
    )
    batch = SimpleNamespace(id=91, status="pending")

    async def create_batch(*_args, **_kwargs):
        events.append("persist_batch")
        return batch

    async def acknowledge(*_args, **_kwargs):
        events.append("ack")
        return True

    async def mark_sending(*_args, **_kwargs):
        events.append("mark_sending")
        return "lease-token"

    async def mark_sent(*_args, **_kwargs):
        events.append("mark_sent")
        return True

    async def mark_unknown(*_args, **_kwargs):
        events.append("mark_unknown")
        return True

    async def send(*_args, **_kwargs):
        events.append("telegram_send")
        return send_result

    monkeypatch.setattr(
        PostbackNotifier, "_get_client_info", AsyncMock(return_value=("Client", None))
    )
    monkeypatch.setattr(PostbackNotifier, "_get_product_name", lambda _product: "Product")
    monkeypatch.setattr(consumer, "create_or_get_notification_summary_batch", create_batch)
    monkeypatch.setattr(consumer, "acknowledge_notification", acknowledge)
    monkeypatch.setattr(consumer, "mark_notification_summary_sending", mark_sending)
    monkeypatch.setattr(consumer, "mark_notification_summary_sent", mark_sent)
    monkeypatch.setattr(consumer, "mark_notification_summary_unknown", mark_unknown)
    monkeypatch.setattr(TelegramNotificationService, "send_client_notification", send)

    result = {"success": True, "errors": [], "sent_notifications": 0}
    await consumer._process_product_group(
        db,
        redis,
        queue_key="notification_queue:hourly:5",
        frequency="hourly",
        client_id=5,
        product_id=7,
        telegram_chat_id="123456789",
        claims=[claim],
        notifications=[
            {
                "product_id": 7,
                "telegram_chat_id": "123456789",
                "payout": "1.25",
                "original_payout": "1.50",
                "created_at": "2026-11-30T12:00:00Z",
            }
        ],
        result=result,
    )

    assert events.index("persist_batch") < events.index("mark_sending")
    assert events.index("mark_sending") < events.index("ack")
    assert events.index("ack") < events.index("telegram_send")
    assert events[-1] == ("mark_sent" if send_result else "mark_unknown")
    assert result["sent_notifications"] == (1 if send_result else 0)
    assert result["success"] is send_result
    assert events.count("mark_sent") == (1 if send_result else 0)
    assert events.count("mark_unknown") == (0 if send_result else 1)


@pytest.mark.asyncio
async def test_malformed_queue_payload_is_dead_lettered_without_database_access(monkeypatch):
    claim_item = ClaimedNotification(
        delivery_id="bad-json",
        payload="{not-json",
        envelope='{"id":"bad-json"}',
    )
    dead_letters = []

    class _Redis:
        async def scan_iter(self, *, match):
            assert match == "notification_queue:hourly:*"
            yield "notification_queue:hourly:5"
            yield "notification_queue:hourly:5:processing"
            yield "notification_queue:hourly:5:dead_letter"
            yield "notification_queue:hourly:5:claim_sequence"

    redis = _Redis()
    claim_calls = 0
    claim_queues = []

    async def get_redis():
        return redis

    async def reconcile(_db):
        return 0

    async def claim_from_queue(_redis, queue, **_kwargs):
        nonlocal claim_calls
        claim_calls += 1
        claim_queues.append(queue)
        return claim_item if claim_calls == 1 else None

    async def dead_letter(_redis, _queue, current_claim, *, reason, **_kwargs):
        dead_letters.append((current_claim.delivery_id, reason))
        return True

    monkeypatch.setattr(consumer, "get_redis_client", get_redis)
    monkeypatch.setattr(consumer, "_discover_notification_queue_keys", AsyncMock(return_value=["notification_queue:hourly:5"]))
    monkeypatch.setattr(consumer, "reconcile_expired_notification_summary_sends", reconcile)
    monkeypatch.setattr(consumer, "claim_notification", claim_from_queue)
    monkeypatch.setattr(consumer, "dead_letter_notification", dead_letter)
    monkeypatch.setattr(consumer, "reclaim_expired_notifications", AsyncMock(return_value=0))

    result = await consumer.process_notification_summary_frequency(
        object(), frequency="hourly"
    )

    assert dead_letters == [("bad-json", "malformed_json")]
    assert result["success"] is True
    # 每轮先尝试最多 100 次 claim；坏消息死信后，下一轮再确认队列为空。
    assert claim_calls == 3



@pytest.mark.asyncio
async def test_expired_processing_claims_are_reclaimed_before_consumer_exits(monkeypatch):
    class _Redis:
        async def scan_iter(self, *, match):
            assert match == "notification_queue:daily:*"
            # 最后一条消息已被 RPOP，Redis 删除空主列表；只剩 processing key。
            yield "notification_queue:daily:9:processing"

    redis = _Redis()
    reclaim_results = iter([1, 0])
    reclaim_calls = []
    claim_calls = 0
    dead_letters = []

    async def get_redis():
        return redis

    async def reconcile(_db):
        return 0

    async def reclaim(_redis, queue_key, *, limit):
        reclaim_calls.append((queue_key, limit))
        return next(reclaim_results)

    async def claim(_redis, _queue, **_kwargs):
        nonlocal claim_calls
        claim_calls += 1
        if claim_calls == 1:
            return ClaimedNotification(
                delivery_id="reclaimed-delivery",
                payload="{not-json",
                envelope='{"id":"reclaimed-delivery"}',
            )
        return None

    async def dead_letter(_redis, _queue, claim_item, *, reason, **_kwargs):
        dead_letters.append((claim_item.delivery_id, reason))
        return True

    monkeypatch.setattr(consumer, "get_redis_client", get_redis)
    monkeypatch.setattr(consumer, "_discover_notification_queue_keys", AsyncMock(return_value=["notification_queue:daily:9"]))
    monkeypatch.setattr(consumer, "reconcile_expired_notification_summary_sends", reconcile)
    monkeypatch.setattr(consumer, "reclaim_expired_notifications", reclaim)
    monkeypatch.setattr(consumer, "claim_notification", claim)
    monkeypatch.setattr(consumer, "dead_letter_notification", dead_letter)

    result = await consumer.process_notification_summary_frequency(
        object(), frequency="daily"
    )

    assert result["success"] is True
    assert len(reclaim_calls) == 2
    assert claim_calls == 3
    assert dead_letters == [("reclaimed-delivery", "malformed_json")]


@pytest.mark.asyncio
async def test_invalid_client_queue_draining_is_bounded_per_pass(monkeypatch):
    class _Redis:
        async def scan_iter(self, *, match):
            assert match == "notification_queue:hourly:*"
            yield "notification_queue:hourly:invalid"

    redis = _Redis()
    claim_calls = 0
    dead_letter_calls = 0

    async def get_redis():
        return redis

    async def reconcile(_db):
        return 0

    async def reclaim(_redis, _queue_key, *, limit):
        assert limit == consumer._MAX_CLAIMS_PER_QUEUE_PASS
        return 0

    async def claim(_redis, _queue_key, **_kwargs):
        nonlocal claim_calls
        claim_calls += 1
        return ClaimedNotification(
            delivery_id=f"delivery-{claim_calls}",
            payload="{}",
            envelope=f'{{"id":"delivery-{claim_calls}"}}',
        )

    async def dead_letter(_redis, _queue_key, _claim, *, reason, **_kwargs):
        nonlocal dead_letter_calls
        assert reason == "invalid_client_queue_key"
        dead_letter_calls += 1
        return True

    monkeypatch.setattr(consumer, "get_redis_client", get_redis)
    monkeypatch.setattr(consumer, "_discover_notification_queue_keys", AsyncMock(return_value=["notification_queue:hourly:invalid"]))
    monkeypatch.setattr(consumer, "reconcile_expired_notification_summary_sends", reconcile)
    monkeypatch.setattr(consumer, "reclaim_expired_notifications", reclaim)
    monkeypatch.setattr(consumer, "claim_notification", claim)
    monkeypatch.setattr(consumer, "dead_letter_notification", dead_letter)

    result = await consumer.process_notification_summary_frequency(
        object(), frequency="hourly"
    )

    assert claim_calls == consumer._MAX_CLAIMS_PER_QUEUE_PASS
    assert dead_letter_calls == consumer._MAX_CLAIMS_PER_QUEUE_PASS
    assert result["success"] is True
    assert len(result["errors"]) == 1


@pytest.mark.asyncio
async def test_valid_client_queue_claims_are_bounded_per_consumer_pass(monkeypatch):
    class _Redis:
        async def scan_iter(self, *, match):
            assert match == "notification_queue:hourly:*"
            yield "notification_queue:hourly:5"

    redis = _Redis()
    claim_calls = 0
    dead_letter_calls = 0

    async def get_redis():
        return redis

    async def reconcile(_db):
        return 0

    async def reclaim(_redis, _queue_key, *, limit):
        assert limit == consumer._MAX_CLAIMS_PER_QUEUE_PASS
        return 0

    async def claim(_redis, _queue_key, **_kwargs):
        nonlocal claim_calls
        claim_calls += 1
        return ClaimedNotification(
            delivery_id=f"bad-{claim_calls}",
            payload="{not-json",
            envelope=f'{{"id":"bad-{claim_calls}"}}',
        )

    async def dead_letter(_redis, _queue_key, _claim, *, reason, **_kwargs):
        nonlocal dead_letter_calls
        assert reason == "malformed_json"
        dead_letter_calls += 1
        return True

    monkeypatch.setattr(consumer, "get_redis_client", get_redis)
    monkeypatch.setattr(consumer, "_discover_notification_queue_keys", AsyncMock(return_value=["notification_queue:hourly:5"]))
    monkeypatch.setattr(consumer, "reconcile_expired_notification_summary_sends", reconcile)
    monkeypatch.setattr(consumer, "reclaim_expired_notifications", reclaim)
    monkeypatch.setattr(consumer, "claim_notification", claim)
    monkeypatch.setattr(consumer, "dead_letter_notification", dead_letter)

    result = await consumer.process_notification_summary_frequency(
        object(), frequency="hourly"
    )

    assert claim_calls == consumer._MAX_CLAIMS_PER_QUEUE_PASS
    assert dead_letter_calls == consumer._MAX_CLAIMS_PER_QUEUE_PASS
    assert result["success"] is True


@pytest.mark.asyncio
async def test_queue_discovery_registers_entire_scan_page_then_returns_stable_page():
    class _Redis:
        def __init__(self):
            self.registry = set()
            self.locked = False
            self.scan_calls = []
            self.scan_cursor = "0"
            self.page_cursor = ""
            self.lock_token = None
        async def set(self, key, value, *, nx=False, ex=None):
            assert key == "notification_queue_registry:hourly:lock"
            assert nx is True and ex == 30
            if self.locked:
                return None
            self.locked = True
            self.lock_token = value
            return True
        async def get(self, key):
            if key.endswith(":scan_cursor"):
                return self.scan_cursor
            if key.endswith(":page_cursor"):
                return self.page_cursor
            raise AssertionError(key)
        async def scan(self, *, cursor, match, count):
            self.scan_calls.append((cursor, match, count))
            keys = [f"notification_queue:hourly:{i}" for i in range(250)]
            keys.extend(f"notification_queue:hourly:{i}:processing" for i in range(250))
            return 37, keys
        async def eval(self, script, numkeys, *args):
            if "for i = 3, #ARGV" in script:
                _registry, _maximum, _prune_batch, *queue_keys = args
                self.registry.update(queue_keys)
                return len(queue_keys)
            if "ZRANGEBYLEX" in script:
                assert numkeys == 4
                lock_key, scan_key, page_key, registry_key, token, scan_cursor, page_size = args
                assert lock_key == "notification_queue_registry:hourly:lock"
                assert scan_key == "notification_queue_registry:hourly:scan_cursor"
                assert page_key == "notification_queue_registry:hourly:page_cursor"
                assert registry_key == "notification_queue_registry:hourly"
                if not self.locked or token != self.lock_token:
                    return None
                self.scan_cursor = scan_cursor
                ordered = sorted(item for item in self.registry if item > self.page_cursor)
                page = ordered[:int(page_size)]
                self.page_cursor = page[-1] if len(page) == int(page_size) else ""
                self.locked = False
                return page
            self.locked = False
            return 1
    redis = _Redis()
    keys = await consumer._discover_notification_queue_keys(redis, "hourly")
    assert redis.scan_calls == [(0, "notification_queue:hourly:*", 100)]
    assert len(redis.registry) == 250
    assert len(keys) == 100
    assert keys == sorted(redis.registry)[:100]
    assert redis.scan_cursor == "37"
    assert redis.locked is False


@pytest.mark.asyncio
async def test_queue_discovery_skips_scan_when_another_worker_holds_cursor_lock():
    class _Redis:
        async def set(self, *_args, **_kwargs):
            return None
        async def scan(self, **_kwargs):
            raise AssertionError("must not scan while another Worker owns registry lock")
    assert await consumer._discover_notification_queue_keys(_Redis(), "daily") == []


@pytest.mark.asyncio
async def test_queue_discovery_does_not_commit_page_after_lock_lease_is_lost():
    class _Redis:
        def __init__(self):
            self.registry = set()
            self.locked = True
            self.page_cursor = "existing-cursor"
            self.scan_cursor = "123"
        async def set(self, *_args, **_kwargs):
            return True
        async def get(self, key):
            return self.scan_cursor if key.endswith(":scan_cursor") else self.page_cursor
        async def scan(self, **_kwargs):
            return 456, ["notification_queue:hourly:42"]
        async def eval(self, script, numkeys, *args):
            if "for i = 3, #ARGV" in script:
                self.registry.update(args[3:])
                return len(args[3:])
            if "ZRANGEBYLEX" in script:
                return None
            return 0
    redis = _Redis()
    assert await consumer._discover_notification_queue_keys(redis, "hourly") == []
    assert redis.page_cursor == "existing-cursor"
    assert redis.scan_cursor == "123"


@pytest.mark.asyncio
async def test_total_claim_budget_bounds_work_across_many_queues(monkeypatch):
    queue_keys = [f"notification_queue:hourly:{client_id}" for client_id in range(1, 21)]
    per_queue_claims = {}
    total_claims = 0
    total_dead_letters = 0

    async def get_redis():
        return object()

    async def reconcile(_db):
        return 0

    async def discover(_redis, _frequency):
        return queue_keys

    async def reclaim(_redis, _queue_key, *, limit):
        assert limit <= consumer._MAX_CLAIMS_PER_QUEUE_PASS
        return 0

    async def claim(_redis, queue_key, **_kwargs):
        nonlocal total_claims
        count = per_queue_claims.get(queue_key, 0)
        if count >= consumer._MAX_CLAIMS_PER_QUEUE_PASS:
            return None
        per_queue_claims[queue_key] = count + 1
        total_claims += 1
        return ClaimedNotification(
            delivery_id=f"{queue_key}-{count}",
            payload="{not-json",
            envelope=f'{{"id":"{queue_key}-{count}"}}',
        )

    async def dead_letter(_redis, _queue_key, _claim, *, reason, **_kwargs):
        nonlocal total_dead_letters
        assert reason == "malformed_json"
        total_dead_letters += 1
        return True

    monkeypatch.setattr(consumer, "get_redis_client", get_redis)
    monkeypatch.setattr(consumer, "_discover_notification_queue_keys", discover)
    monkeypatch.setattr(consumer, "reconcile_expired_notification_summary_sends", reconcile)
    monkeypatch.setattr(consumer, "reclaim_expired_notifications", reclaim)
    monkeypatch.setattr(consumer, "claim_notification", claim)
    monkeypatch.setattr(consumer, "dead_letter_notification", dead_letter)

    result = await consumer.process_notification_summary_frequency(
        object(), frequency="hourly"
    )

    assert total_claims == consumer._MAX_CLAIMS_PER_CONSUMER_PASS
    assert total_dead_letters == consumer._MAX_CLAIMS_PER_CONSUMER_PASS
    assert len(per_queue_claims) == len(queue_keys)
    assert set(per_queue_claims.values()) == {
        consumer._MAX_CLAIMS_PER_CONSUMER_PASS // len(queue_keys)
    }
    assert result["processed_clients"] == len(per_queue_claims)
    assert result["success"] is True
