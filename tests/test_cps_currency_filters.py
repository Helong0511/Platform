from types import SimpleNamespace

import pytest

from app.api_v1.cps import cps_stats, list_cps_forward_logs


class _Rows:
    def all(self):
        return []


class _DB:
    def __init__(self):
        self.statements = []

    async def scalar(self, statement):
        self.statements.append(statement)
        return 0

    async def execute(self, statement):
        self.statements.append(statement)
        return _Rows()


def _compiled_params(statement):
    return statement.compile().params


@pytest.mark.asyncio
async def test_cps_stats_filters_currency_without_merging_other_currencies():
    db = _DB()

    await cps_stats(
        advertiser_id=None,
        publisher_id=None,
        currency=" eur ",
        start_date="2026-11-01",
        end_date="2026-11-30",
        db=db,
    )

    aggregate_query = db.statements[-1]
    params = _compiled_params(aggregate_query)
    assert "EUR" in params.values()
    assert "cps_forward_decisions.currency" in str(aggregate_query)


@pytest.mark.asyncio
async def test_cps_forward_logs_filter_by_decision_or_conversion_currency():
    db = _DB()

    await list_cps_forward_logs(
        advertiser_id=None,
        publisher_id=None,
        currency="jpy",
        success=None,
        start_date="2026-11-01",
        end_date="2026-11-30",
        page=1,
        page_size=20,
        db=db,
    )

    count_query = db.statements[0]
    params = _compiled_params(count_query)
    assert "JPY" in params.values()
    sql = str(count_query)
    assert "cps_forward_decisions.currency" in sql
    assert "postback_conversions.currency" in sql
