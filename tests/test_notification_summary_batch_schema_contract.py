"""通知汇总批次 ORM 与迁移清单契约测试。"""
from pathlib import Path

from app.db.migrations.manifest import MIGRATION_MANIFEST, validate_manifest
from app.models.postback import NotificationSummaryBatch
from app.scheduler_module.notification_summary_batches import build_notification_summary_batch_key


def test_notification_summary_batch_model_has_idempotency_and_recovery_constraints():
    table = NotificationSummaryBatch.__table__

    assert table.name == "notification_summary_batches"
    assert {"batch_key", "queue_key", "frequency", "payload_json", "status"} <= set(table.columns.keys())
    assert any(
        constraint.name == "uq_notification_summary_batch_key"
        for constraint in table.constraints
    )
    assert {
        "chk_notification_summary_frequency",
        "chk_notification_summary_status",
        "chk_notification_summary_lease_pair",
        "chk_notification_summary_sent_at",
    } <= {constraint.name for constraint in table.constraints}


def test_notification_summary_batch_migration_is_registered_and_checksum_valid():
    revision = "20261130_notification_summary_batches"
    assert any(item.revision == revision for item in MIGRATION_MANIFEST)
    root = Path(__file__).resolve().parents[1]
    validated = validate_manifest(root)
    assert any(item.revision == revision for item in validated)
    assert any(item.revision == "20261201_cps_z_currency_source_snapshot" for item in validated)



def test_notification_summary_batch_key_preserves_queue_order_and_is_queue_scoped():
    first = [
        {"conversion_id": 2, "payout": 1.25},
        {"conversion_id": 1, "payout": 2.50},
    ]
    reordered = list(reversed(first))
    assert build_notification_summary_batch_key("notification_queue:hourly:1", first) != (
        build_notification_summary_batch_key("notification_queue:hourly:1", reordered)
    )
    assert build_notification_summary_batch_key("notification_queue:hourly:1", first) != (
        build_notification_summary_batch_key("notification_queue:daily:1", first)
    )
