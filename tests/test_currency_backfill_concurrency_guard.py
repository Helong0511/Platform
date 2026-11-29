from __future__ import annotations

from typing import Any

import pytest

from scripts.backfill_currency_attribution import _scan_postback_table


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


class _ConcurrentWriteConnection:
    """模拟 SELECT 后应用先写入新归因，回填随后尝试写旧快照。"""

    def __init__(self):
        self.state = {
            "id": 1,
            "currency": "USD",
            "currency_source": "system_fallback_usd",
            "raw_data": {"currency_code": "CNY"},
        }
        self.selected = False
        self.update_sql = ""

    async def execute(self, statement, params=None):
        sql = str(statement)
        if sql.startswith("SELECT"):
            if self.selected:
                return _Result()
            self.selected = True
            snapshot = dict(self.state)
            # 模拟并发应用请求在回填 SELECT 与 UPDATE 之间保存了真实新值。
            self.state["currency"] = "EUR"
            self.state["currency_source"] = "manual_override"
            return _Result([snapshot])

        self.update_sql = sql
        assert "currency <=> :old_currency" in sql
        assert "currency_source <=> :old_currency_source" in sql
        row = (params or [])[0]
        assert row["old_currency"] == "USD"
        assert row["old_currency_source"] == "system_fallback_usd"
        if (
            self.state["currency"] == row["old_currency"]
            and self.state["currency_source"] == row["old_currency_source"]
        ):
            self.state["currency"] = row["currency"]
            self.state["currency_source"] = row["currency_source"]
            return _Result(rowcount=1)
        return _Result(rowcount=0)

    async def commit(self):
        return None


@pytest.mark.asyncio
async def test_backfill_compare_and_set_does_not_overwrite_concurrent_currency_attribution():
    connection = _ConcurrentWriteConnection()

    result = await _scan_postback_table(
        connection,
        "postback_conversions",
        batch_size=10,
        apply=True,
    )

    assert connection.state["currency"] == "EUR"
    assert connection.state["currency_source"] == "manual_override"
    assert result["updated"] == 0
    assert result["skipped_concurrent_or_unchanged"] == 1
