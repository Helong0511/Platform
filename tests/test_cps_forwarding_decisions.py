from decimal import Decimal

from app.services.cps_forwarding import (
    _amount_snapshot,
    _event_publisher_identity,
    _volume_deducted,
    cps_decision_matches_conversion,
)


class Conversion:
    platform = "network-a"
    conversion_id = "conversion-123"
    event_name = "purchase"


def test_cps_volume_decision_is_deterministic_and_target_scoped():
    conversion = Conversion()
    first = _event_publisher_identity(conversion, 1, 101)
    same_target_retry = _event_publisher_identity(conversion, 1, 101)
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
    assert deducted == Decimal("2.499999")
    assert final == Decimal("17.500000")
    assert original == Decimal("19.999999")


def test_cps_disabled_amount_rule_preserves_amount():
    deducted, final = _amount_snapshot(Decimal("12.345678"), False, Decimal("0.8"), "USD")
    assert deducted == Decimal("0.000000")
    assert final == Decimal("12.345678")


def test_cps_amount_uses_currency_minor_unit_precision():
    _, jpy_final = _amount_snapshot(Decimal("100"), True, Decimal("0.125"), "JPY")
    _, kwd_final = _amount_snapshot(Decimal("1.234567"), True, Decimal("0.10"), "KWD")
    assert jpy_final == Decimal("88.000000")
    assert kwd_final == Decimal("1.111000")
from app.core.postback.forwarding.url_builder import UrlBuilder


def test_zero_cps_payout_is_forwarded_as_explicit_zero():
    _url, params = UrlBuilder.build_postback_url(
        "https://downstream.example/postback",
        {"conversion_id": "conv-zero", "payout": Decimal("0.000000"), "currency": "USD", "_include_zero_payout": True},
        None,
    )
    assert params["payout"] == "0.000000"


def test_cps_full_amount_deduction_produces_explicit_zero():
    deducted, final = _amount_snapshot(Decimal("10.00"), True, Decimal("1"), "USD")
    assert deducted == Decimal("10.000000")
    assert final == Decimal("0.000000")


def test_cps_four_decimal_currency_precision():
    _, final = _amount_snapshot(Decimal("1.234567"), True, Decimal("0.1"), "CLF")
    assert final == Decimal("1.111100")


def test_cps_decision_must_match_conversion_and_both_pair_endpoints():
    conversion = Conversion()
    conversion.advertiser_id = 1
    decision = type("Decision", (), {
        "platform": "network-a",
        "conversion_id": "conversion-123",
        "event_name": "purchase",
        "advertiser_id": 1,
        "publisher_id": 101,
    })()

    assert cps_decision_matches_conversion(decision, conversion, 101) is True
    assert cps_decision_matches_conversion(decision, conversion, 202) is False

    decision.conversion_id = "another-conversion"
    assert cps_decision_matches_conversion(decision, conversion, 101) is False
    decision.conversion_id = "conversion-123"

    decision.platform = "another-network"
    assert cps_decision_matches_conversion(decision, conversion, 101) is False
    decision.platform = "network-a"

    decision.event_name = "refund"
    assert cps_decision_matches_conversion(decision, conversion, 101) is False
    decision.event_name = "purchase"

    decision.advertiser_id = 2
    assert cps_decision_matches_conversion(decision, conversion, 101) is False


def test_cps_decision_uses_trusted_click_advertiser_when_conversion_snapshot_is_empty():
    conversion = Conversion()
    conversion.advertiser_id = None
    decision = type("Decision", (), {
        "platform": "network-a",
        "conversion_id": "conversion-123",
        "event_name": "purchase",
        "advertiser_id": 9,
        "publisher_id": 101,
    })()

    assert cps_decision_matches_conversion(decision, conversion, 101, advertiser_id=9) is True
    assert cps_decision_matches_conversion(decision, conversion, 101) is False
