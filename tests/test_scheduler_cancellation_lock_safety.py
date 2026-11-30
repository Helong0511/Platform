from __future__ import annotations

import asyncio
import threading

import pytest

from app.scheduler_module.scheduler import (
    _await_task_to_finish_before_releasing_locks,
)


@pytest.mark.asyncio
async def test_cancelled_waiter_keeps_underlying_sync_thread_alive_until_exit():
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def blocking_work():
        started.set()
        release.wait(timeout=3)
        finished.set()

    execution = asyncio.create_task(asyncio.to_thread(blocking_work))
    waiter = asyncio.create_task(
        _await_task_to_finish_before_releasing_locks(execution)
    )

    assert await asyncio.to_thread(started.wait, 1)
    waiter.cancel()
    await asyncio.sleep(0.05)

    assert not finished.is_set()
    assert not waiter.done()

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert finished.is_set()
    assert execution.done()


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_release_before_async_work_finishes():
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def blocking_work():
        started.set()
        await release.wait()
        finished.set()

    execution = asyncio.create_task(blocking_work())
    waiter = asyncio.create_task(
        _await_task_to_finish_before_releasing_locks(execution)
    )

    await started.wait()
    waiter.cancel()
    await asyncio.sleep(0)

    assert not finished.is_set()
    assert not waiter.done()

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert finished.is_set()
    assert execution.done()


@pytest.mark.asyncio
async def test_cancelled_waiter_preserves_cancellation_if_worker_fails_while_draining():
    started = asyncio.Event()
    release = asyncio.Event()

    async def failing_work():
        started.set()
        await release.wait()
        raise RuntimeError("worker failed")

    execution = asyncio.create_task(failing_work())
    waiter = asyncio.create_task(
        _await_task_to_finish_before_releasing_locks(execution)
    )

    await started.wait()
    waiter.cancel()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert execution.done()
