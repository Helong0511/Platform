from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.models.models import CPSForwardDecision, PostbackForwardQueue
from app.core.config import settings
from app.services.cps_forwarding import (
    enqueue_cps_forward_targets,
    cps_publisher_target_fingerprint,
    cps_conversion_source_fingerprint,
    cps_click_association_fingerprint,
    cps_decision_allows_delivery,
)


@pytest.fixture(autouse=True)
def _cps_snapshot_test_key(monkeypatch):
    import base64
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY", base64.urlsafe_b64encode(b"t" * 32).decode("ascii"))
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION", "test-v1")


class _Result:
    def __init__(self, value=None):
        self.value = value

    def scalars(self):
        return self

    def all(self):
        return self.value or []

    def first(self):
        return self.value

    def scalar_one_or_none(self):
        return self.value


class _FakeSession:
    def __init__(self, execute_results, publishers):
        self.execute_results = list(execute_results)
        self.publishers = publishers
        self.added = []
        self._next_decision_id = 100

    async def execute(self, _query):
        value = self.execute_results.pop(0)
        if isinstance(value, Exception):
            raise value
        return _Result(value)

    async def get(self, model, object_id):
        if model.__name__ == "Publisher":
            return self.publishers.get(object_id)
        return None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for obj in self.added:
            if isinstance(obj, CPSForwardDecision) and obj.id is None:
                obj.id = self._next_decision_id
                self._next_decision_id += 1


def _config(config_id, publisher_id, *, volume=False, volume_ratio="0", amount=False, amount_ratio="0"):
    return SimpleNamespace(
        id=config_id,
        advertiser_id=9,
        publisher_id=publisher_id,
        is_active=True,
        enable_volume_deduction=volume,
        volume_deduction_ratio=Decimal(volume_ratio),
        volume_deduction_strategy="deterministic_hash",
        enable_amount_deduction=amount,
        amount_deduction_ratio=Decimal(amount_ratio),
    )


def _publisher(publisher_id):
    return SimpleNamespace(
        id=publisher_id, is_active=True,
        postback_url="https://downstream.example/postback",
        postback_method="GET",
    )


def _conversion():
    return SimpleNamespace(
        id=500, platform="network-a", conversion_id="conv-500",
        event_name="purchase", advertiser_id=9,
        payout=Decimal("20.000000"), currency="USD", currency_source="upstream_payload",
    )


@pytest.mark.asyncio
async def test_cps_fans_out_to_each_active_publisher_with_independent_amount_snapshot():
    configs = [
        _config(1, 11, amount=True, amount_ratio="0.10"),
        _config(2, 22, amount=True, amount_ratio="0.25"),
    ]
    db = _FakeSession(
        [SimpleNamespace(id=500), configs, None, None, None, None],
        {11: _publisher(11), 22: _publisher(22)},
    )

    queued = await enqueue_cps_forward_targets(db, _conversion(), {"advertiser_id": 9})

    decisions = [item for item in db.added if isinstance(item, CPSForwardDecision)]
    queue_rows = [item for item in db.added if isinstance(item, PostbackForwardQueue)]
    assert queued == 2
    assert {item.publisher_id for item in decisions} == {11, 22}
    assert {item.publisher_id for item in queue_rows} == {11, 22}
    by_publisher = {item.publisher_id: item for item in decisions}
    assert by_publisher[11].final_amount == Decimal("18.000000")
    assert by_publisher[22].final_amount == Decimal("15.000000")
    assert all(row.cps_decision_id is not None for row in queue_rows)
    assert {item.currency_source for item in decisions} == {"upstream_payload"}
    import json
    assert all(len(json.loads(item.rule_snapshot)["publisher_target_fingerprint"]) == 64 for item in decisions)
    assert all(len(json.loads(item.rule_snapshot)["conversion_source_fingerprint"]) == 64 for item in decisions)
    assert all(len(json.loads(item.rule_snapshot)["click_association_fingerprint"]) == 64 for item in decisions)
    assert all(json.loads(item.rule_snapshot)["publisher_target_fingerprint_version"] == 2 for item in decisions)
    assert all(json.loads(item.rule_snapshot)["publisher_target_config_version"] == 1 for item in decisions)
    assert all(item.target_snapshot_ciphertext for item in decisions)
    assert all(item.target_snapshot_key_version == "test-v1" for item in decisions)
    assert all('"currency_source":"upstream_payload"' in item.rule_snapshot for item in decisions)


@pytest.mark.asyncio
async def test_cps_volume_deduction_skips_only_the_target_publisher():
    configs = [
        _config(1, 11, volume=True, volume_ratio="1"),
        _config(2, 22),
    ]
    db = _FakeSession(
        [SimpleNamespace(id=500), configs, None, None, None],
        {11: _publisher(11), 22: _publisher(22)},
    )

    queued = await enqueue_cps_forward_targets(db, _conversion(), {"advertiser_id": 9})

    decisions = [item for item in db.added if isinstance(item, CPSForwardDecision)]
    queue_rows = [item for item in db.added if isinstance(item, PostbackForwardQueue)]
    assert queued == 1
    assert {item.publisher_id for item in decisions if item.decision == "volume_deducted"} == {11}
    assert {item.publisher_id for item in queue_rows} == {22}


@pytest.mark.asyncio
async def test_no_cps_binding_returns_legacy_fallback_signal():
    db = _FakeSession([SimpleNamespace(id=500), []], {})
    assert await enqueue_cps_forward_targets(db, _conversion(), {"advertiser_id": 9}) is None


@pytest.mark.asyncio
async def test_cps_configuration_storage_failure_propagates_fail_closed():
    db = _FakeSession([SimpleNamespace(id=500), RuntimeError("database unavailable")], {})
    with pytest.raises(RuntimeError):
        await enqueue_cps_forward_targets(db, _conversion(), {"advertiser_id": 9})


def test_cps_conversion_source_fingerprint_detects_request_source_mutation(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "test-secret-key-with-at-least-32-characters")
    original = _conversion()
    original.event_value = Decimal("5.00")
    original.ip = "192.0.2.10"
    original.click_id = "click-original"
    fingerprint = cps_conversion_source_fingerprint(original)

    changed_event = _conversion()
    changed_event.event_value = Decimal("6.00")
    changed_event.ip = "192.0.2.10"
    changed_event.click_id = "click-original"
    assert cps_conversion_source_fingerprint(changed_event) != fingerprint

    changed_click = _conversion()
    changed_click.event_value = Decimal("5.00")
    changed_click.ip = "192.0.2.10"
    changed_click.click_id = "click-changed"
    assert cps_conversion_source_fingerprint(changed_click) != fingerprint


def test_cps_conversion_source_fingerprint_is_keyed_and_fails_closed_without_key(monkeypatch):
    original = _conversion()
    monkeypatch.setattr(settings, "SECRET_KEY", "test-secret-key-with-at-least-32-characters")
    first = cps_conversion_source_fingerprint(original)
    monkeypatch.setattr(settings, "SECRET_KEY", "another-secret-key-with-at-least-32-characters")
    assert cps_conversion_source_fingerprint(original) != first
    monkeypatch.setattr(settings, "SECRET_KEY", "")
    assert cps_conversion_source_fingerprint(original) == ""



def test_cps_click_association_fingerprint_detects_url_params_and_attribution_changes(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "test-secret-key-with-at-least-32-characters")
    original = {
        "click_id": "click-1",
        "advertiser_id": 9,
        "offer_id": 31,
        "publisher_id": 11,
        "short_link_id": 7,
        "url_params": {"sub_id": ["alpha"], "click_id": ["click-1"]},
    }
    fingerprint = cps_click_association_fingerprint(original, 11)

    changed_params = {**original, "url_params": {"sub_id": ["beta"], "click_id": ["click-1"]}}
    assert cps_click_association_fingerprint(changed_params, 11) != fingerprint

    changed_offer = {**original, "offer_id": 32}
    assert cps_click_association_fingerprint(changed_offer, 11) != fingerprint

    changed_target = cps_click_association_fingerprint(original, 22)
    assert changed_target != fingerprint


def test_cps_click_association_fingerprint_fails_closed_without_key(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "")
    assert cps_click_association_fingerprint({"url_params": {"sub_id": ["x"]}}, 11) == ""


def test_cps_publisher_target_fingerprint_v2_is_keyed_and_versioned(monkeypatch):
    publisher = _publisher(11)
    publisher.postback_success_check = "200"
    monkeypatch.setattr(settings, "SECRET_KEY", "first-test-secret-key-with-more-than-32-bytes")
    first = cps_publisher_target_fingerprint(publisher, version=2)

    monkeypatch.setattr(settings, "SECRET_KEY", "second-test-secret-key-with-more-than-32-bytes")
    second = cps_publisher_target_fingerprint(publisher, version=2)
    assert first and second and first != second

    monkeypatch.setattr(settings, "SECRET_KEY", "")
    assert cps_publisher_target_fingerprint(publisher, version=2) == ""


def test_cps_publisher_target_fingerprint_v1_remains_read_only_compatible():
    import hashlib
    import json

    publisher = _publisher(11)
    publisher.postback_success_check = "200"
    payload = {
        "postback_url": publisher.postback_url,
        "postback_method": "GET",
        "postback_success_check": "200",
        "is_active": True,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert cps_publisher_target_fingerprint(publisher, version=1) == hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()


def test_cps_publisher_target_fingerprint_changes_when_delivery_configuration_changes():
    original = _publisher(11)
    original.postback_success_check = "200"
    original_fingerprint = cps_publisher_target_fingerprint(original)

    changed_url = _publisher(11)
    changed_url.postback_success_check = "200"
    changed_url.postback_url = "https://rotated.example/postback"
    assert cps_publisher_target_fingerprint(changed_url) != original_fingerprint

    changed_method = _publisher(11)
    changed_method.postback_success_check = "200"
    changed_method.postback_method = "POST"
    assert cps_publisher_target_fingerprint(changed_method) != original_fingerprint

    changed_success_rule = _publisher(11)
    changed_success_rule.postback_success_check = "success:true"
    assert cps_publisher_target_fingerprint(changed_success_rule) != original_fingerprint


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["sent", "unknown", "failed", "skipped"])
async def test_terminal_cps_decision_is_never_requeued(status):
    existing = SimpleNamespace(
        id=123,
        decision="forward",
        forward_status=status,
        publisher_id=11,
    )
    db = _FakeSession(
        [SimpleNamespace(id=500), [_config(1, 11)], existing],
        {11: _publisher(11)},
    )

    queued = await enqueue_cps_forward_targets(db, _conversion(), {"advertiser_id": 9})

    assert queued == 0
    assert db.added == []


@pytest.mark.parametrize(
    ("decision", "status", "allowed"),
    [
        ("forward", "pending", True),
        ("forward", "sent", False),
        ("forward", "failed", False),
        ("forward", "unknown", False),
        ("forward", "skipped", False),
        ("volume_deducted", "skipped", False),
        ("unexpected", "pending", False),
        (None, "pending", False),
    ],
)
def test_cps_worker_only_allows_forward_pending_decisions(decision, status, allowed):
    if decision is None:
        value = None
    else:
        value = SimpleNamespace(decision=decision, forward_status=status)

    assert cps_decision_allows_delivery(value) is allowed


@pytest.mark.asyncio
async def test_cps_target_fingerprint_unavailable_is_parked_before_queue_creation(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "")
    configs = [_config(1, 11)]
    db = _FakeSession([SimpleNamespace(id=500), configs, None], {11: _publisher(11)})

    queued = await enqueue_cps_forward_targets(db, _conversion(), {"advertiser_id": 9})

    decisions = [item for item in db.added if isinstance(item, CPSForwardDecision)]
    queue_rows = [item for item in db.added if isinstance(item, PostbackForwardQueue)]
    assert queued == 0
    assert len(decisions) == 1
    assert decisions[0].forward_status == "unknown"
    import json
    snapshot = json.loads(decisions[0].rule_snapshot)
    assert snapshot["publisher_target_fingerprint"] == ""
    assert snapshot["publisher_target_fingerprint_state"] == "unavailable_parked"
    assert queue_rows == []
