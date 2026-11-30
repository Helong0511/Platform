"""通知降级异步发送必须使用独立数据库会话。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.postback import notifier


class _SessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_fallback_notification_uses_fresh_session_and_reloads_conversion(monkeypatch):
    conversion = SimpleNamespace(id=73, client_id=5, product_id=9)
    fresh_session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(
            scalar_one_or_none=lambda: conversion
        ))
    )
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(notifier, "AsyncSessionLocal", lambda: _SessionContext(fresh_session))
    monkeypatch.setattr(
        notifier.TelegramNotificationService,
        "send_client_notification",
        send,
    )

    result = await notifier._send_fallback_notification_with_fresh_session(
        conversion_id=73,
        message="fallback",
        telegram_chat_id="-100123",
    )

    assert result is True
    fresh_session.execute.assert_awaited_once()
    send.assert_awaited_once_with(
        message="fallback",
        telegram_chat_id="-100123",
        conversion=conversion,
        db=fresh_session,
    )


@pytest.mark.asyncio
async def test_fallback_notification_does_not_send_when_conversion_missing(monkeypatch):
    fresh_session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: None))
    )
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(notifier, "AsyncSessionLocal", lambda: _SessionContext(fresh_session))
    monkeypatch.setattr(
        notifier.TelegramNotificationService,
        "send_client_notification",
        send,
    )

    result = await notifier._send_fallback_notification_with_fresh_session(
        conversion_id=404,
        message="fallback",
        telegram_chat_id="-100123",
    )

    assert result is False
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_fallback_notification_task_is_tracked_until_completion(monkeypatch):
    started = __import__("asyncio").Event()
    release = __import__("asyncio").Event()

    async def _send(**kwargs):
        started.set()
        await release.wait()
        return True

    monkeypatch.setattr(notifier, "_send_fallback_notification_with_fresh_session", _send)
    task = notifier._schedule_fallback_notification(
        conversion_id=91,
        message="fallback",
        telegram_chat_id="-100123",
    )

    await started.wait()
    assert task in notifier._fallback_notification_tasks
    assert not task.done()

    release.set()
    assert await task is True
    await __import__("asyncio").sleep(0)
    assert task not in notifier._fallback_notification_tasks
