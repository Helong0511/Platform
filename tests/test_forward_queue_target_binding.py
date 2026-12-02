"""队列 Worker 必须绑定持久化目标，并且只能由当前租约持有者修改队列状态。"""
from types import SimpleNamespace

import pytest

from app.core.postback.forwarder import (
    PostbackForwarder,
    _bind_publisher_target,
    _cps_target_fingerprint_matches,
)
from app.services.cps_forwarding import cps_publisher_target_fingerprint
from app.scheduler_module.tasks import forward_tasks


class _Scalars:
    def __init__(self, value): self.value = value
    def first(self): return self.value


class _Result:
    def __init__(self, value): self.value = value
    def scalars(self): return _Scalars(self.value)


class _FakeDB:
    def __init__(self, conversion, previous_log, latest_log=None):
        if latest_log is None:
            latest_log = SimpleNamespace(id=previous_log.id + 1, success=True)
        self.results = [conversion, previous_log, latest_log]
        self.deleted = []
        self.committed = False
    async def execute(self, statement): return _Result(self.results.pop(0))
    async def delete(self, value): self.deleted.append(value)
    async def commit(self): self.committed = True
    async def rollback(self): pass
    async def get(self, model, key):
        return SimpleNamespace(
            id=key, forward_status="pending", advertiser_id=7, publisher_id=31,
            platform="test", conversion_id="conv-10", event_name="purchase",
        )


def _install_owned_lease_stubs(monkeypatch, task):
    async def renew(db, task_id, token): return task_id == task.id and token == task.lease_token
    async def delete_owned(db, task_id, token):
        if task_id != task.id or token != task.lease_token: return False
        await db.delete(task)
        await db.commit()
        return True
    monkeypatch.setattr(forward_tasks, "_renew_forward_task_lease", renew)
    monkeypatch.setattr(forward_tasks, "_delete_owned_forward_task", delete_owned)


@pytest.mark.asyncio
async def test_publisher_worker_passes_persisted_target_not_click_inference(monkeypatch):
    conversion = SimpleNamespace(id=10, click_id=None, advertiser_id=7, platform="test", conversion_id="conv-10", event_name="purchase")
    task = SimpleNamespace(id=20, conversion_id=10, publisher_id=31, product_id=None, cps_decision_id=444, retry_count=0, lease_token="a" * 32)
    db = _FakeDB(conversion, SimpleNamespace(id=100, success=False))
    _install_owned_lease_stubs(monkeypatch, task)
    captured = {}
    async def forward(conversion_arg, db_arg, **kwargs): captured.update(kwargs)
    monkeypatch.setattr(PostbackForwarder, "forward_to_publisher", forward)
    await forward_tasks.process_single_task(db, task)
    assert captured["target_publisher_id"] == 31
    assert captured["cps_decision_id"] == 444
    assert "target_product_id" not in captured
    assert db.deleted == [task]
    assert db.committed is True


@pytest.mark.asyncio
async def test_product_worker_passes_persisted_target_not_conversion_current_value(monkeypatch):
    conversion = SimpleNamespace(id=10, click_id=None, product_id=99)
    task = SimpleNamespace(id=20, conversion_id=10, publisher_id=None, product_id=41, retry_count=0, lease_token="c" * 32)
    db = _FakeDB(conversion, SimpleNamespace(id=100, success=False))
    _install_owned_lease_stubs(monkeypatch, task)
    captured = {}
    async def forward(conversion_arg, db_arg, **kwargs): captured.update(kwargs)
    monkeypatch.setattr(PostbackForwarder, "forward_to_product", forward)
    await forward_tasks.process_single_task(db, task)
    assert captured["target_product_id"] == 41
    assert "target_publisher_id" not in captured
    assert db.deleted == [task]
    assert db.committed is True


@pytest.mark.asyncio
async def test_worker_does_not_accept_stale_success_log_when_forwarder_skips(monkeypatch):
    conversion = SimpleNamespace(id=10, click_id=None)
    task = SimpleNamespace(id=20, conversion_id=10, publisher_id=31, product_id=None, retry_count=0, lease_token="b" * 32)
    stale_success = SimpleNamespace(id=100, success=True)
    db = _FakeDB(conversion, stale_success, stale_success)
    _install_owned_lease_stubs(monkeypatch, task)
    scheduled = []
    async def skipped_forward(*args, **kwargs): return None
    async def schedule(db_arg, task_arg, lease_token): scheduled.append((task_arg, lease_token))
    monkeypatch.setattr(PostbackForwarder, "forward_to_publisher", skipped_forward)
    monkeypatch.setattr(forward_tasks, "_schedule_or_drop_retry", schedule)
    await forward_tasks.process_single_task(db, task)
    assert scheduled == [(task, task.lease_token)]
    assert db.deleted == []
    assert db.committed is False


def test_persisted_publisher_target_overrides_stale_click_association_identity():
    click_data = {"publisher_id": 12, "offer_id": 88, "click_id": "click-1"}
    bound = _bind_publisher_target(click_data, 31)
    assert bound["publisher_id"] == 31
    assert bound["offer_id"] == 88
    assert bound["click_id"] == "click-1"
    assert click_data["publisher_id"] == 12


def test_non_queue_publisher_binding_preserves_click_association_identity():
    click_data = {"publisher_id": 12, "click_id": "click-1"}
    bound = _bind_publisher_target(click_data, None)
    assert bound == click_data
    assert bound is not click_data


@pytest.mark.asyncio
async def test_expired_or_replaced_lease_cannot_renew_or_delete(monkeypatch):
    task = SimpleNamespace(id=77, lease_token="old-token")
    async def reject_renew(db, task_id, token): return False
    async def forbidden_forward(*args, **kwargs): raise AssertionError("stale worker must not send")
    monkeypatch.setattr(forward_tasks, "_renew_forward_task_lease", reject_renew)
    monkeypatch.setattr(PostbackForwarder, "forward_to_publisher", forbidden_forward)
    db = _FakeDB(SimpleNamespace(id=10, click_id=None), SimpleNamespace(id=1, success=False))
    await forward_tasks.process_single_task(db, task)
    assert db.deleted == []


@pytest.mark.asyncio
async def test_worker_revalidates_lease_after_preparation_before_http(monkeypatch):
    conversion = SimpleNamespace(id=10, click_id=None)
    task = SimpleNamespace(id=78, conversion_id=10, publisher_id=31, product_id=None, retry_count=0, lease_token="d" * 32)
    db = _FakeDB(conversion, SimpleNamespace(id=100, success=False))
    renew_calls = []
    async def renew(db_arg, task_id, token):
        renew_calls.append((task_id, token))
        return len(renew_calls) == 1
    async def forbidden_forward(*args, **kwargs):
        raise AssertionError("HTTP must not start after the lease expires during preparation")
    monkeypatch.setattr(forward_tasks, "_renew_forward_task_lease", renew)
    monkeypatch.setattr(PostbackForwarder, "forward_to_publisher", forbidden_forward)
    await forward_tasks.process_single_task(db, task, lease_token=task.lease_token)
    assert renew_calls == [(task.id, task.lease_token), (task.id, task.lease_token)]
    assert db.deleted == []


@pytest.mark.asyncio
async def test_retry_queue_does_not_persist_expanded_request_pii(monkeypatch):
    import asyncio

    from app.core.postback import forwarder

    class QueueDB:
        def __init__(self):
            self.added = []

        async def execute(self, _statement):
            return _Result(None)

        def add(self, value):
            self.added.append(value)

        async def flush(self):
            return None

    async def lock_conversion(_db, _conversion_id):
        return True

    # 入队触发器由独立 Worker 处理；测试只检查事务中持久化的队列载荷。
    def discard_task(coro):
        coro.close()
        return None

    monkeypatch.setattr(forwarder, "_lock_conversion_for_queue_enqueue", lock_conversion)
    monkeypatch.setattr(asyncio, "create_task", discard_task)

    db = QueueDB()
    conversion = SimpleNamespace(id=501)

    await PostbackForwarder._enqueue_publisher_forward_retry(
        db=db,
        conversion=conversion,
        publisher_id=31,
        downstream_url=(
            "https://downstream.invalid/cb?click_id=private-click"
            "&ip=203.0.113.10&email=buyer@example.invalid"
        ),
        method="POST",
        params={"click_id": "private-click", "ip": "203.0.113.10"},
        json_data={"email": "buyer@example.invalid"},
    )
    await PostbackForwarder._enqueue_product_forward_retry(
        db=db,
        conversion=conversion,
        product_id=41,
        downstream_url=(
            "https://product.invalid/cb?click_id=private-click"
            "&ip=203.0.113.10&email=buyer@example.invalid"
        ),
        method="GET",
        params={"click_id": "private-click", "ip": "203.0.113.10"},
        json_data=None,
    )

    assert len(db.added) == 2
    for task in db.added:
        assert task.downstream_url == forwarder.FORWARD_QUEUE_REBUILD_MARKER
        assert task.request_params is None
        assert task.request_data is None
        assert task.conversion_id == conversion.id
    assert db.added[0].publisher_id == 31
    assert db.added[1].product_id == 41


@pytest.mark.asyncio
async def test_unknown_cps_decision_is_blocked_before_any_http_request(monkeypatch):
    conversion = SimpleNamespace(
        id=10, click_id=None, advertiser_id=7, platform="test",
        conversion_id="conv-10", event_name="purchase",
    )
    task = SimpleNamespace(
        id=21, conversion_id=10, publisher_id=31, product_id=None,
        cps_decision_id=445, retry_count=0, lease_token="e" * 32,
    )
    db = _FakeDB(conversion, SimpleNamespace(id=100, success=False))
    async def unknown_decision(model, key):
        return SimpleNamespace(
            id=key, forward_status="unknown", advertiser_id=7, publisher_id=31,
            platform="test", conversion_id="conv-10", event_name="purchase",
        )
    db.get = unknown_decision
    _install_owned_lease_stubs(monkeypatch, task)

    async def forbidden_forward(*args, **kwargs):
        raise AssertionError("unknown CPS decision must never reach the downstream HTTP client")

    monkeypatch.setattr(PostbackForwarder, "forward_to_publisher", forbidden_forward)
    await forward_tasks.process_single_task(db, task)

    assert db.deleted == [task]
    assert db.committed is True


def test_cps_target_guard_rejects_missing_or_changed_target_snapshot():
    publisher = SimpleNamespace(
        postback_url="https://downstream.example/postback",
        postback_method="GET",
        postback_success_check="200",
        is_active=True,
    )
    fingerprint = cps_publisher_target_fingerprint(publisher)
    decision = SimpleNamespace(
        rule_snapshot='{"publisher_target_fingerprint":"' + fingerprint + '","publisher_target_fingerprint_version":2}'
    )
    assert _cps_target_fingerprint_matches(decision, publisher) is True

    changed = SimpleNamespace(
        postback_url="https://rotated.example/postback",
        postback_method="GET",
        postback_success_check="200",
        is_active=True,
    )
    assert _cps_target_fingerprint_matches(decision, changed) is False
    assert _cps_target_fingerprint_matches(SimpleNamespace(rule_snapshot="{}"), publisher) is False
    assert _cps_target_fingerprint_matches(SimpleNamespace(rule_snapshot="not-json"), publisher) is False
