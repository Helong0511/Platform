import pytest

from app.scheduler_module.tasks import notification_summary_task as task


class _AsyncSessionContext:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_notification_task_propagates_unsuccessful_consumer_result(monkeypatch):
    recorded = []

    async def process(_db, *, frequency):
        assert frequency == "hourly"
        return {
            "success": False,
            "processed_clients": 0,
            "sent_notifications": 0,
            "errors": ["Redis 不可用，未消费队列"],
        }

    monkeypatch.setattr(task, "AsyncSessionLocal", _AsyncSessionContext)
    monkeypatch.setattr(task, "process_notification_summary_frequency", process)
    monkeypatch.setattr(task, "set_task_result", lambda name, result: recorded.append((name, result)))

    with pytest.raises(RuntimeError, match="Redis 不可用"):
        await task._run_notification_task(
            frequency="hourly",
            task_name="通知汇总任务（每小时）",
        )

    assert recorded == [
        ("通知汇总任务（每小时）", "处理失败: Redis 不可用，未消费队列")
    ]


@pytest.mark.asyncio
async def test_notification_task_records_and_reraises_consumer_exception(monkeypatch):
    recorded = []
    original = ValueError("database unavailable")

    async def process(_db, *, frequency):
        raise original

    monkeypatch.setattr(task, "AsyncSessionLocal", _AsyncSessionContext)
    monkeypatch.setattr(task, "process_notification_summary_frequency", process)
    monkeypatch.setattr(task, "set_task_result", lambda name, result: recorded.append((name, result)))

    with pytest.raises(ValueError, match="database unavailable") as caught:
        await task._run_notification_task(
            frequency="daily",
            task_name="通知汇总任务（每天）",
        )

    assert caught.value is original
    assert recorded == [
        ("通知汇总任务（每天）", "执行失败: error_type=ValueError")
    ]
