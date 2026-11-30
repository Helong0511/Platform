"""验证定时任务队列的容量背压、关闭状态与排空超时语义。"""
import asyncio

import pytest

from app.scheduler_module.task_queue import (
    QueueFullError,
    QueueShuttingDownError,
    TaskQueue,
    TaskPriority,
)


@pytest.mark.asyncio
async def test_queue_rejects_new_waiting_task_when_capacity_is_full():
    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=1)
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked_task():
        started.set()
        await release.wait()

    await queue.submit("running", blocked_task)
    await asyncio.wait_for(started.wait(), timeout=2)
    await queue.submit("queued", blocked_task)

    with pytest.raises(QueueFullError):
        await queue.submit("rejected", blocked_task)

    status = await queue.get_queue_status()
    assert status["current_running"] == 1
    assert status["queue_length"] == 1
    assert status["queued_tasks"] == ["queued"]

    release.set()
    await asyncio.wait_for(queue.wait_for_completion(timeout=2), timeout=3)


@pytest.mark.asyncio
async def test_queue_stops_accepting_without_discarding_accepted_tasks():
    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=2)
    started = asyncio.Event()
    release = asyncio.Event()
    completed = []

    async def blocked_task(name):
        if name == "first":
            started.set()
            await release.wait()
        completed.append(name)

    await queue.submit("first", blocked_task, name="first")
    await asyncio.wait_for(started.wait(), timeout=2)
    await queue.submit("second", blocked_task, name="second")
    await queue.stop_accepting()

    with pytest.raises(QueueShuttingDownError):
        await queue.submit("third", blocked_task, name="third")

    status = await queue.get_queue_status()
    assert status["accepting"] is False
    assert status["queued_tasks"] == ["second"]

    release.set()
    await asyncio.wait_for(queue.wait_for_completion(timeout=2), timeout=3)
    assert completed == ["first", "second"]


@pytest.mark.asyncio
async def test_zero_timeout_does_not_wait_indefinitely():
    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=1)
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked_task():
        started.set()
        await release.wait()

    await queue.submit("blocked", blocked_task)
    await asyncio.wait_for(started.wait(), timeout=2)

    with pytest.raises(asyncio.TimeoutError):
        await queue.wait_for_completion(timeout=0)

    release.set()
    await asyncio.wait_for(queue.wait_for_completion(timeout=2), timeout=3)


@pytest.mark.asyncio
async def test_zero_timeout_returns_immediately_when_queue_is_idle():
    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=0)
    await queue.wait_for_completion(timeout=0)


@pytest.mark.asyncio
async def test_priority_order_is_preserved_with_bounded_queue():
    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=2)
    started = asyncio.Event()
    release = asyncio.Event()
    execution_order = []

    async def first_task():
        started.set()
        await release.wait()
        execution_order.append("running")

    async def record_task(label):
        execution_order.append(label)

    await queue.submit("running", first_task)
    await asyncio.wait_for(started.wait(), timeout=2)
    await queue.submit("low", record_task, TaskPriority.LOW, "low")
    await queue.submit("high", record_task, TaskPriority.HIGH, "high")

    release.set()
    await asyncio.wait_for(queue.wait_for_completion(timeout=2), timeout=3)
    assert execution_order == ["running", "high", "low"]


@pytest.mark.asyncio
async def test_cancelling_running_task_releases_slot_and_starts_queued_task():
    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=1)
    started = asyncio.Event()
    completed = []

    async def blocked_task():
        started.set()
        await asyncio.Event().wait()

    async def queued_task():
        completed.append("queued")

    await queue.submit("blocked", blocked_task)
    await asyncio.wait_for(started.wait(), timeout=2)
    await queue.submit("queued", queued_task)

    running_task = next(iter(queue.running_tasks))
    running_task.cancel()
    await asyncio.gather(running_task, return_exceptions=True)
    await asyncio.wait_for(queue.wait_for_completion(timeout=2), timeout=3)

    status = await queue.get_queue_status()
    assert completed == ["queued"]
    assert status["current_running"] == 0
    assert status["queue_length"] == 0
    assert status["running_tasks"] == []

@pytest.mark.asyncio
async def test_cancelling_task_before_coroutine_starts_releases_slot():
    """任务在首次调度前被取消，也必须释放运行槽位并推进队列。"""
    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=1)
    completed = []

    async def never_started():
        completed.append("unexpected")

    async def queued_task():
        completed.append("queued")

    await queue.submit("cancel-before-start", never_started)
    running_task = next(iter(queue.running_tasks))
    await queue.submit("queued", queued_task)

    # 不让出事件循环，确保第一个协程体尚未获得执行机会。
    running_task.cancel()
    await asyncio.wait_for(queue.wait_for_completion(timeout=2), timeout=3)

    status = await queue.get_queue_status()
    assert completed == ["queued"]
    assert status["current_running"] == 0
    assert status["queue_length"] == 0
    assert status["running_tasks"] == []


@pytest.mark.asyncio
async def test_invalid_task_callable_is_recorded_as_failure(monkeypatch):
    from app.scheduler_module import task_queue as task_queue_module

    failures = []
    monkeypatch.setattr(
        task_queue_module,
        "log_scheduled_task_failure",
        lambda task_name, error, **kwargs: failures.append(
            (task_name, type(error).__name__)
        ),
    )
    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=0)

    await queue.submit("invalid", object())
    await asyncio.wait_for(queue.wait_for_completion(timeout=2), timeout=3)

    status = await queue.get_queue_status()
    assert failures == [("invalid", "TypeError")]
    assert status["current_running"] == 0
    assert status["running_tasks"] == []



@pytest.mark.asyncio
async def test_scheduler_shutdown_fails_closed_when_task_queue_does_not_drain(monkeypatch):
    """排空超时必须向 lifespan 传播失败，不能伪报正常关闭。"""
    from app.scheduler_module import scheduler as scheduler_module

    class _Queue:
        async def stop_accepting(self):
            return None

        async def wait_for_completion(self, timeout=None):
            raise asyncio.TimeoutError

        async def get_queue_status(self):
            return {
                "current_running": 1,
                "queue_length": 1,
                "running_tasks": ["blocked"],
                "queued_tasks": ["pending"],
            }

    class _Scheduler:
        running = False

    monkeypatch.setattr(scheduler_module, "mark_scheduler_shutting_down", lambda: None)
    monkeypatch.setattr(scheduler_module, "get_task_queue", lambda: _Queue())
    monkeypatch.setattr(scheduler_module, "get_scheduler", lambda: _Scheduler())
    with pytest.raises(RuntimeError, match="必须保留任务依赖"):
        await scheduler_module.shutdown_scheduler()


@pytest.mark.asyncio
async def test_cancelling_sync_task_keeps_slot_until_worker_thread_exits():
    """取消同步任务的 asyncio 包装器时，不得提前释放仍在运行的线程槽位。"""
    import threading

    queue = TaskQueue(max_concurrent_tasks=1, max_pending_tasks=1)
    worker_started = threading.Event()
    release_worker = threading.Event()
    queued_started = asyncio.Event()

    def blocking_sync_task():
        worker_started.set()
        release_worker.wait(timeout=5)

    async def queued_task():
        queued_started.set()

    await queue.submit("blocking-sync", blocking_sync_task)
    assert await asyncio.wait_for(asyncio.to_thread(worker_started.wait), timeout=2)
    await queue.submit("queued", queued_task)

    running_task = next(iter(queue.running_tasks))
    running_task.cancel()

    # 给取消信号和 done callback 一个事件循环调度机会；线程仍被阻塞。
    await asyncio.sleep(0.05)
    status = await queue.get_queue_status()
    assert status["current_running"] == 1
    assert status["queue_length"] == 1
    assert not queued_started.is_set()
    assert not running_task.done()

    release_worker.set()
    await asyncio.wait_for(queue.wait_for_completion(timeout=3), timeout=4)

    status = await queue.get_queue_status()
    assert queued_started.is_set()
    assert status["current_running"] == 0
    assert status["queue_length"] == 0
    assert status["running_tasks"] == []
