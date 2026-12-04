import pytest
from decimal import Decimal
from fastapi import HTTPException

from app.api_v1.cps import _positive_id, _ratio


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


@pytest.mark.parametrize("value, expected", [(1, 1), ("2", 2), ("0003", 3)])
def test_cps_binding_id_accepts_positive_integer_values(value, expected):
    assert _positive_id(value, "advertiser_id") == expected


@pytest.mark.parametrize(
    "value",
    [None, True, False, 0, -1, 1.0, 1.5, "1.5", " 1", "1 ", "１２", "", "0"],
)
def test_cps_binding_id_rejects_ambiguous_or_non_positive_values(value):
    with pytest.raises(HTTPException) as exc:
        _positive_id(value, "advertiser_id")
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_cps_binding_options_queries_are_bounded_and_searchable():
    from app.api_v1.cps import binding_options

    class FakeResult:
        def all(self):
            return []

    class FakeSession:
        def __init__(self):
            self.statements = []

        async def execute(self, statement):
            self.statements.append(statement)
            return FakeResult()

    db = FakeSession()
    response = await binding_options(
        advertiser_keyword="AIS",
        publisher_keyword="partner",
        limit=500,
        db=db,
    )

    assert len(db.statements) == 2
    advertiser_sql = str(db.statements[0])
    publisher_sql = str(db.statements[1])
    assert "LIMIT" in advertiser_sql.upper()
    assert "LIMIT" in publisher_sql.upper()
    assert "advertiser_name" in advertiser_sql and "LIKE" in advertiser_sql.upper()
    assert "publisher_name" in publisher_sql and "LIKE" in publisher_sql.upper()
    assert response["limit"] == 100
