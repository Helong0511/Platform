"""CPS 上游独立 IP 白名单解析与匹配测试。"""
from types import SimpleNamespace

import pytest

from app.services.cps_inbound_ip_guard import (
    cps_ip_is_allowed,
    parse_cps_ip_allowlist,
    validate_cps_advertiser_source_ip,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("203.0.113.7", ["203.0.113.7/32"]),
        ("203.0.113.0/24, 2001:db8::/32", ["203.0.113.0/24", "2001:db8::/32"]),
        ("2001:db8::1", ["2001:db8::1/128"]),
        ("203.0.113.7,203.0.113.7/32", ["203.0.113.7/32"]),
        ("", []),
        (None, []),
    ],
)
def test_parse_cps_allowlist(raw, expected):
    assert parse_cps_ip_allowlist(raw) == expected


@pytest.mark.parametrize("raw", [
    "203.0.113.1,,203.0.113.2",
    "203.0.113.1;203.0.113.2",
    "not-an-ip",
    "203.0.113.0/99",
    "203.0.113.1/24,",
])
def test_parse_cps_allowlist_rejects_invalid_entries(raw):
    with pytest.raises(ValueError):
        parse_cps_ip_allowlist(raw)


def test_cps_ip_match_supports_exact_ipv4_ipv6_and_cidr():
    assert cps_ip_is_allowed("203.0.113.19", "203.0.113.0/24")
    assert cps_ip_is_allowed("2001:db8::9", "2001:db8::/32")
    assert cps_ip_is_allowed("203.0.113.7", "203.0.113.7")
    assert not cps_ip_is_allowed("203.0.114.7", "203.0.113.0/24")
    assert not cps_ip_is_allowed("not-an-ip", "203.0.113.0/24")
    assert not cps_ip_is_allowed("203.0.113.7", "")


class _FakeDb:
    def __init__(self, values):
        self.values = iter(values)
        self.queries = []
        self.added = []
        self.commits = 0

    async def scalar(self, query):
        self.queries.append(query)
        return next(self.values)

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        self.commits += 1


@pytest.mark.asyncio
async def test_non_cps_advertiser_returns_none_for_legacy_global_allowlist():
    db = _FakeDb([None])
    assert await validate_cps_advertiser_source_ip(
        db=db, advertiser_id=1, platform="network-a", source_ip="203.0.113.7"
    ) is None
    assert db.added == []
    assert db.commits == 0
    assert all(query._for_update_arg is not None for query in db.queries)
    assert db.queries[0]._for_update_arg is not None


@pytest.mark.asyncio
async def test_cps_advertiser_denied_ip_is_audited_and_not_allowed():
    db = _FakeDb([12, "198.51.100.1"])
    assert await validate_cps_advertiser_source_ip(
        db=db, advertiser_id=9, platform="network-a", source_ip="203.0.113.7"
    ) is False
    assert db.commits == 1
    assert len(db.added) == 1
    assert db.added[0].advertiser_id == 9
    assert db.added[0].source_ip == "203.0.113.7"
    assert not hasattr(db.added[0], "payload")
    assert all(query._for_update_arg is not None for query in db.queries)


@pytest.mark.asyncio
async def test_cps_advertiser_allowed_ip_passes_without_audit():
    db = _FakeDb([12, "203.0.113.0/24"])
    assert await validate_cps_advertiser_source_ip(
        db=db, advertiser_id=9, platform="network-a", source_ip="203.0.113.7"
    ) is True
    assert db.added == []
    assert db.commits == 0
    assert all(query._for_update_arg is not None for query in db.queries)


@pytest.mark.asyncio
async def test_advertiser_ip_allowlist_can_be_updated_with_existing_deduction_configs(monkeypatch):
    from app.models.base import UserRole
    from app.services import cps_inbound_ip_guard  # ensure shared parser is loaded
    from app.services.cpl import advertiser_service as advertiser_service_module
    from app.services.cpl.advertiser_service import AdvertiserService

    class _Db:
        async def flush(self):
            return None

        async def refresh(self, _row):
            return None

    advertiser = SimpleNamespace(
        id=9,
        advertiser_name="upstream",
        email=None,
        mobile=None,
        advertiser_params=None,
        cps_inbound_ip_whitelist=None,
        is_active=True,
    )
    service = AdvertiserService(_Db())

    async def _get_advertiser(_advertiser_id, _current_user):
        return advertiser

    async def _noop(*_args, **_kwargs):
        return None

    service.get_advertiser_by_id = _get_advertiser
    monkeypatch.setattr(advertiser_service_module, "log_user_action", _noop)
    monkeypatch.setattr(advertiser_service_module, "commit_audit_log", _noop)
    current_user = SimpleNamespace(role=UserRole.ADMIN, username="admin", id=1)

    updated = await service.update_advertiser(
        9,
        {"cps_inbound_ip_whitelist": "203.0.113.7,2001:db8::/32"},
        current_user,
    )

    assert updated.cps_inbound_ip_whitelist == "203.0.113.7/32,2001:db8::/32"
