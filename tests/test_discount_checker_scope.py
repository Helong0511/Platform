"""验证扣量统计严格使用最终命中配置的唯一 scope。"""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.postback.checks import discount_checker as module
from app.core.postback.checks.discount_checker import DiscountChecker
from app.core.postback.errors import DeductionProcessingError


class _OfferCurrencyResult:
    def __init__(self, currency="USD", source="system_fallback_usd"):
        self.row = (currency, source)

    def one_or_none(self):
        return self.row

    def scalar_one_or_none(self):
        return SimpleNamespace(
            payout_currency=self.row[0],
            payout_currency_source=self.row[1],
        )


class _OfferCurrencyDB:
    def __init__(self, currency="USD", source="system_fallback_usd"):
        self.currency = currency
        self.source = source
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    async def execute(self, statement, params=None):
        return _OfferCurrencyResult(self.currency, self.source)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("config_scope", "expected_scope"),
    [
        ({"advertiser_id": 11, "offer_id": None, "publisher_id": None},
         {"advertiser_id": 11, "offer_id": None, "publisher_id": None}),
        ({"advertiser_id": None, "offer_id": 22, "publisher_id": None},
         {"advertiser_id": None, "offer_id": 22, "publisher_id": None}),
        ({"advertiser_id": None, "offer_id": None, "publisher_id": 33},
         {"advertiser_id": None, "offer_id": None, "publisher_id": 33}),
    ],
)
async def test_apply_deduction_receives_only_final_config_scope(
    monkeypatch, config_scope, expected_scope
):
    config = SimpleNamespace(id=7, **config_scope)
    apply_mock = AsyncMock(return_value={
        "should_deduct_volume": False,
        "should_deduct_amount": False,
        "final_amount": Decimal("10.00"),
    })
    monkeypatch.setattr(module, "calculate_discount", AsyncMock(return_value=(Decimal("10.00"), Decimal("0"), None)))
    monkeypatch.setattr(module, "find_deduction_config", AsyncMock(return_value=config))
    monkeypatch.setattr(module, "apply_deduction", apply_mock)

    await DiscountChecker.calculate(
        original_payout=Decimal("10.00"),
        offer_id=22,
        publisher_id=33,
        product_id=None,
        client_id=None,
        advertiser_id=11,
        click_id="stable-click",
        db=_OfferCurrencyDB(),
        event_identity={"platform": "bft", "conversion_id": "event-1", "event_name": "purchase"},
    )

    assert apply_mock.await_args.kwargs["event_identity"] == {
        "platform": "bft", "conversion_id": "event-1", "event_name": "purchase"
    }
    assert apply_mock.await_args.kwargs["advertiser_id"] == expected_scope["advertiser_id"]
    assert apply_mock.await_args.kwargs["offer_id"] == expected_scope["offer_id"]
    assert apply_mock.await_args.kwargs["publisher_id"] == expected_scope["publisher_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "config_scope",
    [
        {"advertiser_id": None, "offer_id": None, "publisher_id": None},
        {"advertiser_id": 11, "offer_id": 22, "publisher_id": None},
        {"advertiser_id": 0, "offer_id": None, "publisher_id": None},
    ],
)
async def test_invalid_multi_or_missing_config_scope_fails_closed(monkeypatch, config_scope):
    monkeypatch.setattr(module.settings, "DEDUCTION_FAIL_OPEN", True)
    config = SimpleNamespace(id=7, **config_scope)
    apply_mock = AsyncMock()
    monkeypatch.setattr(module, "calculate_discount", AsyncMock(return_value=(Decimal("10.00"), Decimal("0"), None)))
    monkeypatch.setattr(module, "find_deduction_config", AsyncMock(return_value=config))
    monkeypatch.setattr(module, "apply_deduction", apply_mock)

    with pytest.raises(DeductionProcessingError, match="配置层级数据异常"):
        await DiscountChecker.calculate(
            original_payout=Decimal("10.00"),
            offer_id=22,
            publisher_id=33,
            product_id=None,
            client_id=None,
            advertiser_id=11,
            click_id="stable-click",
            db=_OfferCurrencyDB(),
        )
    apply_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_postback_currency_uses_offer_currency_and_records_source(monkeypatch):
    monkeypatch.setattr(module, "calculate_discount", AsyncMock(return_value=(Decimal("10.00"), Decimal("0"), None)))
    monkeypatch.setattr(module, "find_deduction_config", AsyncMock(return_value=None))

    _, info, _ = await DiscountChecker.calculate(
        original_payout=Decimal("10.00"),
        offer_id=22,
        publisher_id=None,
        product_id=None,
        client_id=None,
        advertiser_id=None,
        click_id="click-1",
        db=_OfferCurrencyDB("EUR", "manual_config"),
    )

    assert info["currency"] == "EUR"
    assert info["currency_source"] == "offer_config"


@pytest.mark.asyncio
async def test_legacy_unknown_offer_currency_fails_closed_before_discount(monkeypatch):
    calculate_discount = AsyncMock(
        return_value=(Decimal("10.00"), Decimal("0"), None)
    )
    monkeypatch.setattr(module, "calculate_discount", calculate_discount)
    monkeypatch.setattr(module, "find_deduction_config", AsyncMock(return_value=None))

    with pytest.raises(DeductionProcessingError, match="历史 PO 币种未知"):
        await DiscountChecker.calculate(
            original_payout=Decimal("10.00"),
            offer_id=22,
            publisher_id=None,
            product_id=None,
            client_id=None,
            advertiser_id=None,
            click_id="click-legacy-unknown",
            db=_OfferCurrencyDB("USD", "legacy_unknown"),
        )

    calculate_discount.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_postback_currency_must_match_offer_currency(monkeypatch):
    with pytest.raises(DeductionProcessingError, match="币种.*不一致"):
        await DiscountChecker.calculate(
            original_payout=Decimal("10.00"),
            offer_id=22,
            publisher_id=None,
            product_id=None,
            client_id=None,
            advertiser_id=None,
            click_id="click-1",
            db=_OfferCurrencyDB("EUR", "manual_config"),
            currency="USD",
            currency_source="upstream_field:currency",
        )


@pytest.mark.asyncio
async def test_postback_acquires_scope_mutex_before_offer_row_lock(monkeypatch):
    calls = []

    async def lock_scopes(db, scopes):
        calls.append(("scope_lock", scopes))

    class OrderedDB(_OfferCurrencyDB):
        async def execute(self, statement):
            calls.append(("offer_row_lock", None))
            return await super().execute(statement)

    async def calculate_discount(**kwargs):
        calls.append(("offer_discount", None))
        return Decimal("10.00"), Decimal("0"), None

    async def find_config(**kwargs):
        calls.append(("find_config", None))
        return None

    monkeypatch.setattr(module, "lock_deduction_scopes", lock_scopes)
    monkeypatch.setattr(module, "calculate_discount", calculate_discount)
    monkeypatch.setattr(module, "find_deduction_config", find_config)

    await DiscountChecker.calculate(
        original_payout=Decimal("10.00"),
        offer_id=22,
        publisher_id=33,
        product_id=None,
        client_id=None,
        advertiser_id=11,
        click_id="click-1",
        db=OrderedDB(),
    )

    assert calls == [
        ("scope_lock", [
            ("advertiser", 11),
            ("offer", 22),
            ("publisher", 33),
        ]),
        ("offer_row_lock", None),
        ("offer_discount", None),
        ("find_config", None),
    ]


@pytest.mark.asyncio
async def test_scope_lock_failure_prevents_offer_row_lock(monkeypatch):
    from app.services.cpl.deduction.helpers import DeductionScopeLockError

    db = _OfferCurrencyDB()
    lock_mock = AsyncMock(side_effect=DeductionScopeLockError("lock unavailable"))
    execute_mock = AsyncMock(wraps=db.execute)
    db.execute = execute_mock

    monkeypatch.setattr(module, "lock_deduction_scopes", lock_mock)

    with pytest.raises(DeductionProcessingError, match="scope 锁获取失败"):
        await DiscountChecker.calculate(
            original_payout=Decimal("10.00"),
            offer_id=22,
            publisher_id=None,
            product_id=None,
            client_id=None,
            advertiser_id=None,
            click_id="click-1",
            db=db,
        )

    execute_mock.assert_not_awaited()



@pytest.mark.asyncio
async def test_legacy_unknown_postback_currency_fails_closed_before_discount(monkeypatch):
    calculate_discount = AsyncMock(
        return_value=(Decimal("10.00"), Decimal("0"), None)
    )
    monkeypatch.setattr(module, "calculate_discount", calculate_discount)
    monkeypatch.setattr(module, "find_deduction_config", AsyncMock(return_value=None))

    with pytest.raises(DeductionProcessingError, match="Postback 历史币种来源未知"):
        await DiscountChecker.calculate(
            original_payout=Decimal("10.00"),
            offer_id=22,
            publisher_id=None,
            product_id=None,
            client_id=None,
            advertiser_id=None,
            click_id="click-legacy-postback-currency",
            db=_OfferCurrencyDB("USD", "manual_config"),
            currency="USD",
            currency_source="legacy_unknown",
        )

    calculate_discount.assert_not_awaited()
