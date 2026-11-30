import pytest

from app.core import redis_client
from app.scheduler_module.lock import acquire_redis_scheduler_lock


@pytest.mark.asyncio
async def test_redis_client_initialization_error_falls_back_to_mysql(monkeypatch):
    async def broken_client():
        raise ConnectionError("redis connection pool unavailable")

    monkeypatch.setattr(redis_client, "get_redis_client", broken_client)

    token = await acquire_redis_scheduler_lock("redis-init-failure")

    assert token == "noop-redis-error"


@pytest.mark.asyncio
async def test_missing_redis_client_uses_mysql_fallback(monkeypatch):
    async def missing_client():
        return None

    monkeypatch.setattr(redis_client, "get_redis_client", missing_client)

    token = await acquire_redis_scheduler_lock("redis-not-configured")

    assert token == "noop-no-redis"
