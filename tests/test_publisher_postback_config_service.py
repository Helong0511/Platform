"""Publisher Postback 配置写入与更新行为回归测试。"""
from types import SimpleNamespace

import pytest

from app.models.base import UserRole
from app.services.cpl import publisher_service as publisher_service_module
from app.services.cpl.publisher_service import PublisherService


class _FakeDB:
    def __init__(self):
        self.added = []
        self.flush_count = 0
        self.refresh_count = 0
        self.execute_count = 0

    def add(self, value):
        if getattr(value, "id", None) is None:
            value.id = 77
        self.added.append(value)

    async def flush(self):
        self.flush_count += 1

    async def refresh(self, value):
        self.refresh_count += 1

    async def execute(self, statement):
        self.execute_count += 1
        return SimpleNamespace(rowcount=1)


@pytest.fixture
def admin_user():
    return SimpleNamespace(id=1, username="admin", role=UserRole.ADMIN)


@pytest.fixture
def audit_stubs(monkeypatch):
    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(publisher_service_module, "log_user_action", noop)
    monkeypatch.setattr(publisher_service_module, "commit_audit_log", noop)

    from app.core.postback.forwarding.cache_manager import CacheManager
    monkeypatch.setattr(CacheManager, "invalidate_publisher", noop)


@pytest.mark.asyncio
async def test_create_publisher_persists_postback_success_check(admin_user, audit_stubs):
    db = _FakeDB()
    service = PublisherService(db)
    success_rule = '{"body_contains":"accepted"}'

    publisher = await service.create_publisher(
        {
            "publisher_name": "测试渠道",
            "postback_url": None,
            "postback_success_check": success_rule,
        },
        admin_user,
    )

    assert publisher.postback_success_check == success_rule
    assert db.flush_count == 1
    assert db.refresh_count == 1
    assert db.execute_count == 0


@pytest.mark.asyncio
async def test_update_publisher_persists_success_check_even_with_existing_deduction_configs(
    admin_user, audit_stubs, monkeypatch
):
    db = _FakeDB()
    service = PublisherService(db)
    publisher = SimpleNamespace(
        id=44,
        publisher_name="已有扣量配置的渠道",
        email=None,
        price_discount=0,
        postback_url=None,
        postback_method="GET",
        postback_success_check=None,
        postback_auth_credential_ref=None,
        postback_auth_credential_version=None,
        postback_parameter_template_version="publisher-postback-v1",
        client_id=None,
        is_active=True,
    )

    async def get_existing_publisher(*args, **kwargs):
        return publisher

    monkeypatch.setattr(service, "get_publisher_by_id", get_existing_publisher)
    success_rule = '{"body_contains":"accepted"}'

    updated = await service.update_publisher(
        44,
        {"postback_success_check": success_rule},
        admin_user,
    )

    assert updated.postback_success_check == success_rule
    # 目标配置变化必须通过数据库原子递增版本；普通扣量配置不受影响。
    assert db.flush_count == 1
    assert db.refresh_count == 1
    assert db.execute_count == 1


@pytest.mark.asyncio
async def test_auth_credential_rotation_increments_publisher_target_version(
    admin_user, audit_stubs, monkeypatch
):
    db = _FakeDB()
    service = PublisherService(db)
    publisher = SimpleNamespace(
        id=45, publisher_name="认证渠道", email=None, price_discount=0,
        postback_url="https://downstream.example/postback", postback_method="POST",
        postback_success_check=None, postback_auth_credential_ref="vault://cps/publisher-45",
        postback_auth_credential_version="v1",
        postback_parameter_template_version="publisher-postback-v1",
        client_id=None, is_active=True,
    )

    async def get_existing_publisher(*args, **kwargs):
        return publisher

    monkeypatch.setattr(service, "get_publisher_by_id", get_existing_publisher)
    updated = await service.update_publisher(
        45,
        {"postback_auth_credential_version": "v2"},
        admin_user,
    )

    assert updated.postback_auth_credential_version == "v2"
    assert db.flush_count == 1
    assert db.execute_count == 1
    assert db.refresh_count == 1
