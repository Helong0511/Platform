"""Offer PO 币种使用 ISO 4217，并在缺省时明确兜底 USD。"""
import pytest
from pydantic import ValidationError

from app.models.cpl import Offer
from app.schemas.cpl.offer import OfferCreate, OfferUpdate
from app.services.cpl.offer_service import _is_unsafe_legacy_currency_fallback


def test_offer_create_defaults_currency_to_usd():
    payload = OfferCreate(offer_name="currency-test", advertiser_id=1)
    assert payload.payout_currency == "USD"


@pytest.mark.parametrize("currency", ["ZZZ", "ABC", "XTS", "XXX", "XAU"])
def test_offer_create_rejects_non_settlement_currency(currency):
    with pytest.raises(ValidationError):
        OfferCreate(offer_name="currency-test", advertiser_id=1, payout_currency=currency)


def test_offer_update_explicit_null_uses_usd_fallback():
    payload = OfferUpdate(payout_currency=None)
    assert payload.payout_currency == "USD"


def test_offer_model_persists_currency_and_source_defaults():
    assert Offer.__table__.c.payout_currency.default.arg == "USD"
    assert str(Offer.__table__.c.payout_currency.server_default.arg).strip("'") == "USD"
    assert Offer.__table__.c.payout_currency_source.default.arg == "system_fallback_usd"
    assert str(Offer.__table__.c.payout_currency_source.server_default.arg).strip("'") == "system_fallback_usd"


def test_offer_po_columns_preserve_high_precision_currency_amounts():
    assert Offer.__table__.c.payout.type.precision == 24
    assert Offer.__table__.c.payout.type.scale == 6
    assert Offer.__table__.c.affiliate_payout.type.precision == 24
    assert Offer.__table__.c.affiliate_payout.type.scale == 6


def test_offer_publisher_assignment_po_column_preserves_high_precision():
    from app.models.cpl import OfferPublisherAssignment

    column = OfferPublisherAssignment.__table__.c.affiliate_payout
    assert column.type.precision == 24
    assert column.type.scale == 6



def test_legacy_unknown_offer_cannot_be_reset_by_usd_fallback():
    assert _is_unsafe_legacy_currency_fallback(
        "legacy_unknown",
        "system_fallback_usd",
    )


def test_legacy_unknown_offer_can_be_explicitly_confirmed_by_admin():
    assert not _is_unsafe_legacy_currency_fallback(
        "legacy_unknown",
        "manual_config",
    )


def test_known_offer_can_still_use_explicit_usd_fallback():
    assert not _is_unsafe_legacy_currency_fallback(
        "manual_config",
        "system_fallback_usd",
    )
