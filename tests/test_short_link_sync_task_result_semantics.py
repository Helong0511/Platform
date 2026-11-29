"""验证短链接点击同步任务不会把基础设施故障误报为成功。"""
import pytest

from app.core.short_link_click_counter import (
    ClickCounterSyncError,
    ClickCounterSyncSkipped,
)
from app.scheduler_module.tasks import short_link_tasks


class _AsyncSessionContext:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_sync_task_records_failed_status_and_reraises_sync_error(monkeypatch):
    recorded = []

    async def fail_sync(_db):
        raise ClickCounterSyncError("同步失败")

    monkeypatch.setattr(short_link_tasks, "AsyncSessionLocal", _AsyncSessionContext)
    monkeypatch.setattr(short_link_tasks, "sync_click_counts_to_db", fail_sync)
    monkeypatch.setattr(
        short_link_tasks,
        "set_task_result",
        lambda name, result: recorded.append((name, result)),
    )

    with pytest.raises(ClickCounterSyncError):
        await short_link_tasks.sync_short_link_clicks_task()

    assert recorded == [
        (short_link_tasks.TASK_SYNC_CLICKS, "执行失败: ClickCounterSyncError")
    ]


@pytest.mark.asyncio
async def test_sync_task_records_lock_contention_as_normal_skip(monkeypatch):
    recorded = []

    async def skip_sync(_db):
        return ClickCounterSyncSkipped("lock_contended")

    monkeypatch.setattr(short_link_tasks, "AsyncSessionLocal", _AsyncSessionContext)
    monkeypatch.setattr(short_link_tasks, "sync_click_counts_to_db", skip_sync)
    monkeypatch.setattr(
        short_link_tasks,
        "set_task_result",
        lambda name, result: recorded.append((name, result)),
    )

    await short_link_tasks.sync_short_link_clicks_task()

    assert recorded == [
        (short_link_tasks.TASK_SYNC_CLICKS, "正常跳过: lock_contended")
    ]


@pytest.mark.asyncio
async def test_sync_task_records_empty_queue_as_success(monkeypatch):
    recorded = []

    async def no_work(_db):
        return 0

    monkeypatch.setattr(short_link_tasks, "AsyncSessionLocal", _AsyncSessionContext)
    monkeypatch.setattr(short_link_tasks, "sync_click_counts_to_db", no_work)
    monkeypatch.setattr(
        short_link_tasks,
        "set_task_result",
        lambda name, result: recorded.append((name, result)),
    )

    await short_link_tasks.sync_short_link_clicks_task()

    assert recorded == [
        (short_link_tasks.TASK_SYNC_CLICKS, "执行成功: 同步 0 条")
    ]


@pytest.mark.asyncio
async def test_sync_task_records_positive_sync_count_as_success(monkeypatch):
    recorded = []

    async def sync_some(_db):
        return 4

    monkeypatch.setattr(short_link_tasks, "AsyncSessionLocal", _AsyncSessionContext)
    monkeypatch.setattr(short_link_tasks, "sync_click_counts_to_db", sync_some)
    monkeypatch.setattr(
        short_link_tasks,
        "set_task_result",
        lambda name, result: recorded.append((name, result)),
    )

    await short_link_tasks.sync_short_link_clicks_task()

    assert recorded == [
        (short_link_tasks.TASK_SYNC_CLICKS, "执行成功: 同步 4 条")
    ]
