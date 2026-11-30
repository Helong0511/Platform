"""通知汇总批次 ORM 与迁移清单契约测试。"""
from pathlib import Path

from app.db.migrations.manifest import MIGRATION_MANIFEST, validate_manifest
from app.models.postback import NotificationSummaryBatch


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
    assert validated[-1].revision == revision
