from __future__ import annotations

from typing import Any

import pytest

from scripts.backfill_currency_attribution import (
    _scan_deduction_logs,
    _scan_offer_currency,
    _scan_postback_table,
    _scan_report_logs,
)


class _Result:
    def __init__(self, rows: list[dict[str, Any]] | None = None, rowcount: int = 0):
        self._rows = rows or []
        self.rowcount = rowcount

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def close(self):
        return None


class _ReadConnection:
    def __init__(self, row: dict[str, Any]):
        self.row = row
        self.statements: list[str] = []
        self.selected = False

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append(sql)
        if sql.lstrip().upper().startswith("SELECT"):
            if self.selected:
                return _Result()
            self.selected = True
            return _Result([self.row])
        return _Result(rowcount=1)

    async def commit(self):
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scanner", "row"),
    [
        (
            _scan_postback_table,
            {
                "id": 1,
                "currency": "USD",
                "currency_source": "system_fallback_usd",
                "raw_data": {"currency_code": "ZZZ"},
            },
        ),
        (
            _scan_deduction_logs,
            {
                "id": 1,
                "currency": "USD",
                "currency_source": "system_fallback_usd",
                "conversion_currency": "ZZZ",
                "conversion_currency_source": "upstream_field:currency",
            },
        ),
        (
            _scan_report_logs,
            {
                "id": 1,
                "currency": "ZZZ",
                "currency_source": None,
            },
        ),
    ],
)
async def test_apply_never_writes_invalid_iso_currency(scanner, row):
    connection = _ReadConnection(row)
    if scanner is _scan_postback_table:
        result = await scanner(connection, "postback_conversions", batch_size=10, apply=True)
    else:
        result = await scanner(connection, batch_size=10, apply=True)

    assert result["invalid_count"] == 1
    assert result["updated"] == 0
    assert not any(sql.lstrip().upper().startswith("UPDATE") for sql in connection.statements)


@pytest.mark.asyncio
async def test_offer_currency_audit_is_read_only_and_surfaces_legacy_unknown():
    connection = _ReadConnection(
        {
            "id": 17,
            "payout_currency": "USD",
            "payout_currency_source": "legacy_unknown",
        }
    )

    result = await _scan_offer_currency(connection)

    assert result["table"] == "offers"
    assert result["scanned"] == 1
    assert result["legacy_unknown_count"] == 1
    assert result["legacy_unknown_sample"] == [{"id": 17, "currency": "USD"}]
    assert result["updated"] == 0
    assert result["read_only"] is True
    assert not any(sql.lstrip().upper().startswith("UPDATE") for sql in connection.statements)
