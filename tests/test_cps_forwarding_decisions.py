from decimal import Decimal

from app.services.cps_forwarding import (
    _amount_snapshot,
    _event_publisher_identity,
    _volume_deducted,
)


class Conversion:
    platform = "network-a"
    conversion_id = "conversion-123"
    event_name = "purchase"


def test_cps_volume_decision_is_deterministic_and_target_scoped():
    conversion = Conversion()
    first = _event_publisher_identity(conversion, 1, 101)
    same_target_retry = _event_publisher_identity(conversion, 101)
    other_target = _event_publisher_identity(conversion, 1, 202)
    other_advertiser_same_target = _event_publisher_identity(conversion, 2, 101)
    assert first != other_advertiser_same_target
    assert _volume_deducted(first, Decimal("0.37")) == _volume_deducted(
        same_target_retry, Decimal("0.37")
    )
    assert first != other_target
    assert _volume_deducted(first, Decimal("0")) is False
    assert _volume_deducted(first, Decimal("1")) is True


def test_cps_amount_rounds_to_numeric_24_6_without_mutating_input():
    original = Decimal("19.999999")
    deducted, final = _amount_snapshot(original, True, Decimal("0.125"))
    assert deducted == Decimal("2.500000")
    assert final == Decimal("17.499999")
    assert original == Decimal("19.999999")


def test_cps_disabled_amount_rule_preserves_amount():
    deducted, final = _amount_snapshot(Decimal("12.345678"), False, Decimal("0.8"))
    assert deducted == Decimal("0.000000")
    assert final == Decimal("12.345678")
from decimal import Decimal

from app.core.postback.forwarding.url_builder import UrlBuilder


def test_zero_cps_payout_is_forwarded_as_explicit_zero():
    _url, params = UrlBuilder.build_postback_url(
        "https://downstream.example/postback",
        {"conversion_id": "conv-zero", "payout": Decimal("0.000000"), "currency": "USD", "_include_zero_payout": True},
        None,
    )
    assert params["payout"] == "0.000000"
