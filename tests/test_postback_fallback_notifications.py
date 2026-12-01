import asyncio

import pytest

from app.core.postback import notifier


@pytest.mark.asyncio
async def test_fallback_notification_scheduler_applies_backpressure(monkeypatch):
    slots = asyncio.Semaphore(1)
    started = asyncio.Event()
    release = asyncio.Event()
    monkeypatch.setattr(notifier, "_fallback_notification_slots", slots)

    async def blocked_send(**_kwargs):
        started.set()
        await release.wait()
        return True

    monkeypatch.setattr(
        notifier, "_send_fallback_notification_with_fresh_session", blocked_send
    )

    first = await notifier._schedule_fallback_notification(
        conversion_id=1, message="one", telegram_chat_id="123"
    )
    await started.wait()

    second_schedule = asyncio.create_task(
        notifier._schedule_fallback_notification(
            conversion_id=2, message="two", telegram_chat_id="123"
        )
    )
    await asyncio.sleep(0)
    assert not second_schedule.done()
    assert len(notifier._fallback_notification_tasks) == 1

    release.set()
    await first
    second = await asyncio.wait_for(second_schedule, timeout=1)
    await second
    await asyncio.sleep(0)  # 让 done callback 释放槽位并清理任务引用。

    assert len(notifier._fallback_notification_tasks) == 0
    assert slots._value == 1
