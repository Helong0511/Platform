"""带认证 Header 的 Postback 禁止跨重定向发送测试。"""
from types import SimpleNamespace

import pytest

import app.core.postback.forwarding.http_client as http_module
from app.core.postback.forwarding.http_client import HttpClient


class _FakeAsyncClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, *args, **kwargs):
        return SimpleNamespace(status_code=302, text="redirect")

    async def post(self, *args, **kwargs):
        return SimpleNamespace(status_code=302, text="redirect")


@pytest.mark.asyncio
async def test_authenticated_request_disables_redirect_and_treats_3xx_as_failure(monkeypatch):
    captured = {}
    def factory(**kwargs):
        captured.update(kwargs)
        return _FakeAsyncClient(**kwargs)

    monkeypatch.setattr(http_module.httpx, "AsyncClient", factory)
    monkeypatch.setattr(http_module, "_PinnedDNSAsyncHTTPTransport", lambda: object())

    success, status_code, _ = await HttpClient.send_request(
        url="https://downstream.example/postback",
        method="GET",
        headers={"Authorization": "Bearer test-only"},
        allow_redirects=False,
    )

    assert captured["follow_redirects"] is False
    assert success is False
    assert status_code == 302


@pytest.mark.asyncio
async def test_legacy_request_keeps_existing_redirect_behavior(monkeypatch):
    captured = {}
    def factory(**kwargs):
        captured.update(kwargs)
        return _FakeAsyncClient(**kwargs)

    monkeypatch.setattr(http_module.httpx, "AsyncClient", factory)
    monkeypatch.setattr(http_module, "_PinnedDNSAsyncHTTPTransport", lambda: object())

    success, status_code, _ = await HttpClient.send_request(
        url="https://downstream.example/postback",
        method="GET",
    )

    assert captured["follow_redirects"] is True
    assert success is True
    assert status_code == 302
