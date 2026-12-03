"""CPS financial decisions must reject invalid ISO 4217 settlement currencies."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.cps_forwarding import enqueue_cps_forward_targets
from app.core.third_party_currency import resolve_currency


class _Result:
    def __init__(self, value):
        self.value = value

    def scalars(self):
        return self

    def all(self):
        return self.value

    def first(self):
        return self.value[0] if isinstance(self.value, list) and self.value else self.value


class _FakeSession:
    def __init__(self, configs):
        self.execute_results = [SimpleNamespace(id=500), configs, None]
        self.added = []
        self.queries = []

    async def execute(self, query):
        self.queries.append(query)
        return _Result(self.execute_results.pop(0))

    async def get(self, *_args):
        raise AssertionError("invalid currency must be rejected before target lookup")

    def add(self, value):
        self.added.append(value)


@pytest.mark.parametrize("currency", ["ZZZ", "XXX", "XTS", "XAU", "BOV", "CLF", "HRK", "VEF"])
@pytest.mark.asyncio
async def test_cps_rejects_invalid_or_non_settlement_currency_before_creating_decision(currency):
    config = SimpleNamespace(
        id=1,
        advertiser_id=9,
        publisher_id=11,
        is_active=True,
        enable_volume_deduction=False,
        volume_deduction_ratio=Decimal("0"),
        volume_deduction_strategy="deterministic_hash",
        enable_amount_deduction=True,
        amount_deduction_ratio=Decimal("0.10"),
    )
    conversion = SimpleNamespace(
        id=500,
        platform="network-a",
        conversion_id="conv-500",
        event_name="purchase",
        advertiser_id=9,
        payout=Decimal("20.00"),
        currency=currency,
        currency_source="upstream_payload",
    )
    db = _FakeSession([config])

    with pytest.raises(ValueError, match="ISO 4217"):
        await enqueue_cps_forward_targets(db, conversion, {"advertiser_id": 9})

    assert db.added == []


def test_cps_missing_currency_uses_attributed_usd_fallback():
    assert resolve_currency(None) == ("USD", "system_fallback_usd")
    assert resolve_currency("  ") == ("USD", "system_fallback_usd")


def test_cps_valid_currency_is_normalized_and_source_is_preserved():
    assert resolve_currency(" cny ", source="upstream_payload") == (
        "CNY",
        "upstream_payload",
    )


@pytest.mark.parametrize("currency", ["ZZZ", "XXX", "XTS", "XAU", "BOV", "CLF", "HRK", "VEF"])
def test_cps_persisted_decision_currency_is_rejected_before_dispatch(currency):
    # Worker 发送阶段必须重新验证持久化决策币种，不能信任历史数据库快照。
    with pytest.raises(ValueError, match="ISO 4217"):
        resolve_currency(currency, source="persisted_cps_decision")


def test_cps_persisted_decision_currency_keeps_snapshot_source():
    assert resolve_currency(" cny ", source="upstream_payload") == (
        "CNY",
        "upstream_payload",
    )



@pytest.mark.asyncio
async def test_cps_binding_config_lookup_uses_current_locking_read():
    # CPS 配对不能用 RR 事务旧快照读取，否则新建/启用的规则可能被漏掉并回退旧转发路径。
    config = SimpleNamespace(
        id=1,
        advertiser_id=9,
        publisher_id=11,
        is_active=False,
        enable_volume_deduction=False,
        volume_deduction_ratio=Decimal("0"),
        volume_deduction_strategy="deterministic_hash",
        enable_amount_deduction=False,
        amount_deduction_ratio=Decimal("0"),
    )
    db = _FakeSession([config])
    conversion = SimpleNamespace(id=500, advertiser_id=9)

    result = await enqueue_cps_forward_targets(db, conversion, {"advertiser_id": 9})

    assert result == 0
    assert len(db.queries) == 2
    assert db.queries[1]._for_update_arg is not None
    assert db.queries[1]._execution_options.get("populate_existing") is True
