"""转化总览必须按币种分别汇总，不能跨币种求和。"""
from app.services.cpl.conversion_service import (
    _build_currency_summaries,
    _sanitize_conversion_summary_for_client,
)


def test_conversion_summary_groups_by_currency_and_source_with_decimal_precision():
    from decimal import Decimal

    summaries = _build_currency_summaries(
        [
            {
                "currency": "USD",
                "currency_source": "offer_config",
                "conversion_count": 2,
                "po": Decimal("10.125"),
                "po_after_discount": Decimal("8.500"),
            },
            {
                "currency": "USD",
                "currency_source": "manual_config",
                "conversion_count": 1,
                "po": Decimal("2.345"),
                "po_after_discount": Decimal("1.234"),
            },
            {
                "currency": "KWD",
                "currency_source": "postback_explicit",
                "conversion_count": 1,
                "po": Decimal("20.123"),
                "po_after_discount": Decimal("15.001"),
            },
            {
                "currency": "JPY",
                "currency_source": "postback_explicit",
                "conversion_count": 0,
                "po": Decimal("0"),
                "po_after_discount": Decimal("0"),
            },
        ]
    )
    assert [(item["currency"], item["currency_source"]) for item in summaries] == [
        ("KWD", "postback_explicit"),
        ("USD", "manual_config"),
        ("USD", "offer_config"),
    ]
    assert summaries[0]["total_po"] == "20.123"
    assert summaries[0]["total_profit"] == "5.122"
    assert summaries[1]["total_po"] == "2.345"
    assert summaries[2]["total_profit"] == "1.625"


def test_conversion_summary_does_not_assume_missing_currency_is_usd():
    summaries = _build_currency_summaries(
        [
            {
                "conversion_count": 1,
                "po": "12.345",
                "po_after_discount": "10.001",
            }
        ]
    )
    assert summaries[0]["currency"] == "LEGACY_UNKNOWN"
    assert summaries[0]["currency_source"] == "legacy_unknown"
    assert summaries[0]["total_po"] == "12.345"


def test_conversion_summary_skips_untrusted_or_incomplete_amount_rows():
    summaries = _build_currency_summaries(
        [
            {
                "currency": "USD",
                "currency_source": "legacy_unknown",
                "conversion_count": 1,
                "po": None,
                "po_after_discount": None,
            }
        ]
    )
    assert summaries == []


def test_client_conversion_summary_hides_upstream_and_profit_totals_per_currency():
    summary = _sanitize_conversion_summary_for_client(
        {
            "total_po": None,
            "total_po_after_discount": None,
            "total_profit": None,
            "currency_summaries": [
                {
                    "currency": "EUR",
                    "total_po": 20.0,
                    "total_po_after_discount": 15.0,
                    "total_profit": 5.0,
                }
            ],
            "stats_list": [
                {
                    "currency": "EUR",
                    "po": 20.0,
                    "po_after_discount": 15.0,
                    "adv_po": 20.0,
                    "publisher_name": "publisher",
                }
            ],
        }
    )
    assert "total_po" not in summary
    assert "total_profit" not in summary
    assert summary["currency_summaries"] == [
        {"currency": "EUR", "total_po_after_discount": 15.0}
    ]
    assert summary["stats_list"] == [
        {"currency": "EUR", "po_after_discount": 15.0, "publisher_name": "publisher"}
    ]


def test_client_conversion_summary_hides_upstream_amounts_in_nested_currency_groups():
    summary = _sanitize_conversion_summary_for_client(
        {
            "stats_list": [
                {
                    "currency": None,
                    "po": None,
                    "po_after_discount": "8.50",
                    "currency_groups": [
                        {
                            "currency": "USD",
                            "currency_source": "postback_explicit",
                            "po": "10.00",
                            "po_after_discount": "8.50",
                            "conversion_count": 1,
                        }
                    ],
                }
            ]
        }
    )
    assert summary["stats_list"][0]["currency_groups"] == [
        {
            "currency": "USD",
            "currency_source": "postback_explicit",
            "po_after_discount": "8.50",
            "conversion_count": 1,
        }
    ]


def test_conversion_summary_does_not_publish_single_legacy_unknown_currency_as_usd():
    from decimal import Decimal

    summaries = _build_currency_summaries(
        [
            {
                "currency": "LEGACY_UNKNOWN",
                "currency_source": "legacy_unknown",
                "conversion_count": 1,
                "po": Decimal("10.00"),
                "po_after_discount": Decimal("8.00"),
            }
        ]
    )
    assert summaries[0]["currency"] == "LEGACY_UNKNOWN"
    assert summaries[0]["currency_source"] == "legacy_unknown"

def test_client_cap_allocates_currency_counts_without_losing_remainder():
    from decimal import Decimal
    from app.services.cpl.conversion_service import _apply_currency_bucket_cap

    buckets = {
        ("USD", "postback_explicit"): {
            "conversion_count": 2,
            "po": Decimal("20.00"),
            "po_after_discount": Decimal("16.00"),
        },
        ("EUR", "postback_explicit"): {
            "conversion_count": 3,
            "po": Decimal("30.00"),
            "po_after_discount": Decimal("24.00"),
        },
    }

    total = _apply_currency_bucket_cap(buckets, 3)

    assert total == 3
    assert sum(item["conversion_count"] for item in buckets.values()) == 3
    assert buckets[("USD", "postback_explicit")]["conversion_count"] == 1
    assert buckets[("EUR", "postback_explicit")]["conversion_count"] == 2
    assert buckets[("USD", "postback_explicit")]["po_after_discount"] == Decimal("9.60")
    assert buckets[("EUR", "postback_explicit")]["po_after_discount"] == Decimal("14.40")
    # 上游原始 PO 不参与客户侧 Cap 金额裁剪；客户响应脱敏逻辑负责隐藏该字段。
    assert buckets[("USD", "postback_explicit")]["po"] == Decimal("20.00")


def test_client_cap_currency_count_allocation_is_deterministic_for_equal_remainders():
    from decimal import Decimal
    from app.services.cpl.conversion_service import _apply_currency_bucket_cap

    buckets = {
        ("EUR", "source"): {
            "conversion_count": 1,
            "po": Decimal("1"),
            "po_after_discount": Decimal("1"),
        },
        ("USD", "source"): {
            "conversion_count": 1,
            "po": Decimal("1"),
            "po_after_discount": Decimal("1"),
        },
    }

    assert _apply_currency_bucket_cap(buckets, 1) == 1
    assert buckets[("EUR", "source")]["conversion_count"] == 1
    assert buckets[("USD", "source")]["conversion_count"] == 0

