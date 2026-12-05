"""待审批 Postback 不得使用历史 Offer 的未知 PO 币种。"""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.cpl.postback_pending_service import PostbackPendingService


class _OfferResult:
    def __init__(self, offer):
        self.offer = offer

    def scalar_one_or_none(self):
        return self.offer


class _FakeDB:
    def __init__(self, offer):
        self.offer = offer
        self.added = []

    async def execute(self, _statement):
        return _OfferResult(self.offer)

    def add(self, value):
        self.added.append(value)


@pytest.mark.asyncio
async def test_web_pending_approval_rejects_legacy_unknown_offer_currency(monkeypatch):
    pending = SimpleNamespace(
        currency="USD",
        currency_source="system_fallback_usd",
        click_id="trusted-click",
        click_time=datetime(2026, 11, 19, 10, 30, 0),
        platform="test-platform",
        conversion_id="conversion-legacy-unknown",
        event_name="purchase",
        event_value=None,
        original_payout=10,
        payout=9,
        devad_id=None,
        os="Android",
        carrier=None,
        ip="192.0.2.10",
        gid="202",
        product_id=5,
        client_id=6,
        raw_data=None,
        status="pending",
        approved_at=None,
    )
    offer = SimpleNamespace(
        payout_currency="USD",
        payout_currency_source="legacy_unknown",
    )
    db = _FakeDB(offer)
    service = PostbackPendingService()
    monkeypatch.setattr(
        service,
        "_resolve_click_assoc",
        AsyncMock(return_value={"offer_id": 11}),
    )

    with pytest.raises(ValueError, match="历史 PO 币种未知"):
        await service._create_conversion_from_pending(pending, db)

    assert db.added == []
    assert pending.status == "pending"
    assert pending.approved_at is None



@pytest.mark.asyncio
async def test_web_pending_approval_rejects_legacy_unknown_postback_currency(monkeypatch):
    pending = SimpleNamespace(
        currency="USD",
        currency_source="legacy_unknown",
        click_id="trusted-click",
        click_time=datetime(2026, 11, 19, 10, 30, 0),
        platform="test-platform",
        conversion_id="conversion-unknown-postback-currency",
        event_name="purchase",
        event_value=None,
        original_payout=10,
        payout=9,
        devad_id=None,
        os="Android",
        carrier=None,
        ip="192.0.2.10",
        gid="202",
        product_id=5,
        client_id=6,
        raw_data=None,
        status="pending",
        approved_at=None,
    )
    offer = SimpleNamespace(
        payout_currency="USD",
        payout_currency_source="manual_config",
    )
    db = _FakeDB(offer)
    service = PostbackPendingService()
    monkeypatch.setattr(
        service,
        "_resolve_click_assoc",
        AsyncMock(return_value={"offer_id": 11}),
    )

    with pytest.raises(ValueError, match="Postback 历史币种来源未知"):
        await service._create_conversion_from_pending(pending, db)

    assert db.added == []
    assert pending.status == "pending"
    assert pending.approved_at is None
