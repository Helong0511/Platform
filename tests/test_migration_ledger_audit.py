import hashlib

from app.db.migrations.ledger_audit import audit_ledger_rows
from app.db.migrations.manifest import Migration


def _manifest(tmp_path):
    migration_dir = tmp_path / "sql" / "migrations"
    migration_dir.mkdir(parents=True)
    entries = []
    for revision in (
        "20261204_audit_first",
        "20261204_audit_second",
    ):
        relative_path = f"sql/migrations/{revision}.sql"
        path = tmp_path / relative_path
        sql = f"-- {revision}\nSELECT 1;\n"
        path.write_text(sql, encoding="utf-8")
        entries.append(
            Migration(
                revision=revision,
                path=relative_path,
                sha256=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
            )
        )
    return tuple(entries)


def _row(revision, checksum, status="applied", execution_order=1):
    return {
        "revision": revision,
        "checksum": checksum,
        "status": status,
        "execution_order": execution_order,
        "started_at": None,
        "applied_at": None if status != "applied" else "2026-12-04 00:00:00",
        "error_type": "MigrationExecutionError" if status == "failed" else None,
    }


def test_missing_and_empty_ledgers_are_distinguished_and_blocked(tmp_path):
    manifest = _manifest(tmp_path)
    missing = audit_ledger_rows(
        [], ledger_present=False, repository_root=tmp_path, migrations=manifest
    )
    empty = audit_ledger_rows(
        [], ledger_present=True, repository_root=tmp_path, migrations=manifest
    )
    assert missing["state"] == "missing"
    assert empty["state"] == "empty"
    assert missing["blocked"] is True
    assert empty["blocked"] is True


def test_valid_prefix_reports_pending_revisions(tmp_path):
    manifest = _manifest(tmp_path)
    rows = [_row(manifest[0].revision, manifest[0].sha256)]
    audit = audit_ledger_rows(
        rows, ledger_present=True, repository_root=tmp_path, migrations=manifest
    )
    assert audit["state"] == "valid_prefix_pending"
    assert audit["blocked"] is True
    assert audit["applied_revision_count"] == 1
    assert audit["pending_revisions"] == [manifest[1].revision]


def test_running_and_failed_ledger_rows_have_distinct_blocked_states(tmp_path):
    manifest = _manifest(tmp_path)
    for status, expected_state in (
        ("running", "running_revision"),
        ("failed", "failed_revision"),
    ):
        audit = audit_ledger_rows(
            [_row(manifest[0].revision, manifest[0].sha256, status=status)],
            ledger_present=True,
            repository_root=tmp_path,
            migrations=manifest,
        )
        assert audit["state"] == expected_state
        assert audit["blocked"] is True
        assert audit["applied_revision_count"] is None
        assert audit["pending_revision_count"] is None


def test_unknown_ledger_status_is_invalid_and_blocked(tmp_path):
    manifest = _manifest(tmp_path)
    audit = audit_ledger_rows(
        [_row(manifest[0].revision, manifest[0].sha256, status="unknown")],
        ledger_present=True,
        repository_root=tmp_path,
        migrations=manifest,
    )
    assert audit["state"] == "invalid"
    assert audit["blocked"] is True


def test_checksum_drift_is_classified_and_blocked(tmp_path):
    manifest = _manifest(tmp_path)
    audit = audit_ledger_rows(
        [_row(manifest[0].revision, "0" * 64)],
        ledger_present=True,
        repository_root=tmp_path,
        migrations=manifest,
    )
    assert audit["state"] == "checksum_drift"
    assert audit["blocked"] is True


def test_non_contiguous_manifest_history_is_classified_and_blocked(tmp_path):
    manifest = _manifest(tmp_path)
    audit = audit_ledger_rows(
        [_row(manifest[1].revision, manifest[1].sha256)],
        ledger_present=True,
        repository_root=tmp_path,
        migrations=manifest,
    )
    assert audit["state"] == "non_contiguous_history"
    assert audit["blocked"] is True


def test_current_ledger_is_not_blocked(tmp_path):
    manifest = _manifest(tmp_path)
    rows = [
        _row(item.revision, item.sha256, execution_order=index)
        for index, item in enumerate(manifest, start=1)
    ]
    audit = audit_ledger_rows(
        rows, ledger_present=True, repository_root=tmp_path, migrations=manifest
    )
    assert audit["state"] == "current"
    assert audit["blocked"] is False
    assert audit["pending_revision_count"] == 0
