import pytest
from decimal import Decimal
from fastapi import HTTPException

from app.api_v1.cps import _ratio


@pytest.mark.parametrize(
    "value, expected",
    [
        ("0", Decimal("0")),
        ("1", Decimal("1")),
        ("0.123456", Decimal("0.123456")),
        ("0.1000000", Decimal("0.100000")),
    ],
)
def test_cps_ratio_accepts_values_with_at_most_six_effective_decimals(value, expected):
    assert _ratio(value, "扣量比例") == expected


@pytest.mark.parametrize("value", ["-0.000001", "1.000001", "0.1234567", "NaN", "Infinity"])
def test_cps_ratio_rejects_out_of_range_non_finite_or_overprecision_values(value):
    with pytest.raises(HTTPException) as exc:
        _ratio(value, "扣量比例")
    assert exc.value.status_code == 422
