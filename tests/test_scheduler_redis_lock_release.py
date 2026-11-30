import pytest

from app.core import redis_client
from app.scheduler_module.lock import release_redis_scheduler_lock


@pytest.mark.asyncio
async def test_redis_release_client_initialization_error_is_non_fatal(monkeypatch):
    async def broken_client():
        raise ConnectionError("redis pool unavailable")

    monkeypatch.setattr(redis_client, "get_redis_client", broken_client)

    # 清理 Redis 锁失败必须依靠 TTL 兜底，不能向调用方传播异常。
    await release_redis_scheduler_lock("redis-release-init-failure", "worker:1:token")
