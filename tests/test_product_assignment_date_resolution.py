# -*- coding: utf-8 -*-
"""指定日期的产品归属解析必须拒绝重叠记录。"""
from datetime import date

import pytest

from app.core.product_assignment import resolve_client_id_for_date


def test_resolve_client_for_date_returns_unique_closed_interval_owner():
    assignments = [
        (100, date(2026, 1, 1), date(2026, 1, 9)),
        (200, date(2026, 1, 10), date(2026, 1, 31)),
    ]

    assert resolve_client_id_for_date(assignments, date(2026, 1, 9)) == 100
    assert resolve_client_id_for_date(assignments, date(2026, 1, 10)) == 200


def test_resolve_client_for_date_returns_open_interval_owner():
    assignments = [(200, date(2026, 1, 10), None)]

    assert resolve_client_id_for_date(assignments, date(2026, 12, 4)) == 200


def test_resolve_client_for_date_returns_none_for_gap():
    assignments = [
        (100, date(2026, 1, 1), date(2026, 1, 9)),
        (200, date(2026, 1, 11), None),
    ]

    assert resolve_client_id_for_date(assignments, date(2026, 1, 10)) is None


def test_resolve_client_for_date_rejects_cross_client_overlap():
    assignments = [
        (100, date(2026, 1, 1), date(2026, 1, 10)),
        (200, date(2026, 1, 10), None),
    ]

    with pytest.raises(ValueError, match="重叠分配记录"):
        resolve_client_id_for_date(assignments, date(2026, 1, 10))


def test_resolve_client_for_date_rejects_duplicate_same_client_overlap():
    assignments = [
        (100, date(2026, 1, 1), None),
        (100, date(2026, 1, 5), None),
    ]

    with pytest.raises(ValueError, match="无法安全确定客户归属"):
        resolve_client_id_for_date(assignments, date(2026, 1, 10))
