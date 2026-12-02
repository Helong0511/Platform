"""CPS 补发 Outbox fencing 租约结构契约测试。"""
from pathlib import Path

from app.models.cps import CPSForwardRetryOutbox


def test_retry_outbox_model_exposes_fencing_lease_fields():
    columns = CPSForwardRetryOutbox.__table__.columns
    assert {
        "lease_token",
        "lease_owner",
        "fencing_epoch",
        "lease_expires_at",
        "heartbeat_at",
        "dispatch_deadline_at",
    }.issubset(columns.keys())
    assert columns["fencing_epoch"].nullable is False
    assert columns["fencing_epoch"].default.arg == 0
    assert columns["fencing_epoch"].server_default.arg.text == "0"


def test_retry_outbox_model_requires_complete_processing_lease():
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in CPSForwardRetryOutbox.__table__.constraints
        if constraint.name == "chk_cps_retry_outbox_fencing_lease_v1"
    }
    assert len(checks) == 1
    expression = checks["chk_cps_retry_outbox_fencing_lease_v1"]
    for required in (
        "lease_token",
        "lease_owner",
        "fencing_epoch",
        "lease_expires_at",
        "heartbeat_at",
        "dispatch_deadline_at",
        "status = 'processing'",
    ):
        assert required in expression


def test_retry_outbox_fencing_migration_is_fail_closed_and_does_not_dispatch():
    migration = Path(
        "sql/migrations/20261202_cps_zzzzz_retry_outbox_fencing.sql"
    ).read_text(encoding="utf-8")
    assert "fencing_epoch BIGINT UNSIGNED NOT NULL DEFAULT 0" in migration
    assert "dispatch_deadline_at DATETIME(6)" in migration
    assert "heartbeat_at DATETIME(6)" in migration
    assert "lease_owner VARCHAR(128)" in migration
    assert "chk_cps_retry_outbox_fencing_lease_v1" in migration
    assert "status = ''processing''" in migration
    assert "CREATE EVENT" not in migration.upper()
    assert "HTTP" not in migration.upper()
