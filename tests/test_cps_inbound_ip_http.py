"""CPS 入站白名单拒绝必须向上游返回 403。"""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.services.cpl import postback_receive_service as receive_module


@pytest.mark.asyncio
async def test_forbidden_cps_postback_returns_http_403_without_retry(monkeypatch):
    class _Request:
        headers = {}
        client = None

    monkeypatch.setattr(
        receive_module,
        "collect_postback_raw_data",
        AsyncMock(return_value={"click_id": "signed-click"}),
    )
    monkeypatch.setattr(receive_module, "get_client_ip", lambda _request: "203.0.113.99")
    monkeypatch.setattr(
        receive_module.PostbackProcessor,
        "process",
        AsyncMock(return_value={
            "success": False,
            "forbidden": True,
            "retryable": False,
            "message": "CPS source IP is not allowed",
        }),
    )

    with pytest.raises(HTTPException) as error:
        await receive_module.postback_receive_service.receive_postback(
            _Request(), "upstream-a", object()
        )

    assert error.value.status_code == 403
    assert error.value.detail == "CPS source IP is not allowed"
