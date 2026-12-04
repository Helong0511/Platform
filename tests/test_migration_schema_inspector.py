import pytest

from app.db.migrations.runner import MigrationRunnerError
from app.db.migrations.schema_inspector import (
    _redacted_endpoint,
    _view_definitions_complete,
    inspect_mysql_schema,
    schema_fingerprint,
)


def test_schema_fingerprint_is_stable_across_mapping_key_order():
    first = {"columns": [{"name": "id", "type": "bigint"}], "tables": []}
    second = {"tables": [], "columns": [{"type": "bigint", "name": "id"}]}
    assert schema_fingerprint(first) == schema_fingerprint(second)


def test_schema_fingerprint_changes_when_schema_metadata_changes():
    before = {"columns": [{"name": "id", "type": "int"}]}
    after = {"columns": [{"name": "id", "type": "bigint"}]}
    assert schema_fingerprint(before) != schema_fingerprint(after)


def test_schema_fingerprint_ignores_volatile_innodb_table_estimates():
    before = {
        "tables": [
            {"TABLE_NAME": "orders", "ENGINE": "InnoDB", "TABLE_ROWS": 10,
             "DATA_LENGTH": 4096, "INDEX_LENGTH": 1024}
        ]
    }
    after = {
        "tables": [
            {"TABLE_NAME": "orders", "ENGINE": "InnoDB", "TABLE_ROWS": 99,
             "DATA_LENGTH": 8192, "INDEX_LENGTH": 2048}
        ]
    }
    assert schema_fingerprint(before) == schema_fingerprint(after)


def test_schema_fingerprint_includes_default_value():
    first = {"columns": [{"name": "token", "default": "default-a"}]}
    second = {"columns": [{"name": "token", "default": "default-b"}]}
    assert schema_fingerprint(first) != schema_fingerprint(second)


@pytest.mark.asyncio
async def test_schema_inspector_rejects_non_mysql_dsn_without_connecting():
    with pytest.raises(MigrationRunnerError):
        await inspect_mysql_schema("postgresql://user:password@localhost/example")


def test_view_inventory_is_incomplete_when_visible_view_definition_is_missing():
    tables = [{"TABLE_NAME": "report_view", "TABLE_TYPE": "VIEW"}]
    assert _view_definitions_complete(tables, []) is False
    assert _view_definitions_complete(
        tables, [{"TABLE_NAME": "report_view", "VIEW_DEFINITION_SHA256": None}]
    ) is False


def test_view_inventory_is_complete_only_when_every_visible_view_has_a_hash():
    tables = [
        {"TABLE_NAME": "report_view", "TABLE_TYPE": "VIEW"},
        {"TABLE_NAME": "orders", "TABLE_TYPE": "BASE TABLE"},
    ]
    views = [{"TABLE_NAME": "report_view", "VIEW_DEFINITION_SHA256": "a" * 64}]
    assert _view_definitions_complete(tables, views) is True
    assert _view_definitions_complete([], []) is True


def test_schema_inspector_redacts_account_host_identity():
    from app.db.migrations.schema_inspector import _redacted_account_identity

    assert _redacted_account_identity("app_user@10.0.0.12") == "app_user@redacted"
    assert _redacted_account_identity("app_user@db.internal") == "app_user@redacted"
    assert _redacted_account_identity("app_user") == "redacted"
    assert _redacted_account_identity(None) == "unknown"


def test_schema_inspector_redacts_network_endpoint_and_socket_path():
    from sqlalchemy.engine import make_url

    tcp = _redacted_endpoint(make_url("mysql+asyncmy://user:secret@db.internal:3307/app"))
    socket = _redacted_endpoint(
        make_url("mysql+asyncmy://user:secret@localhost/app?unix_socket=%2Frun%2Fmysql%2Fmysql.sock")
    )

    assert tcp["host"] == "redacted"
    assert tcp["port"] == 3307
    assert tcp["host_fingerprint"]
    assert "db.internal" not in str(tcp)
    assert socket["host"] == "unix_socket"
    assert socket["port"] is None
    assert "/run/mysql" not in str(socket)


def test_schema_fingerprint_includes_trigger_routine_and_event_metadata():
    base = {
        "triggers": [{"TRIGGER_NAME": "orders_audit", "ACTION_STATEMENT_SHA256": "a" * 64}],
        "routines": [{"ROUTINE_NAME": "reconcile", "ROUTINE_DEFINITION_SHA256": "b" * 64}],
        "events": [{"EVENT_NAME": "cleanup", "EVENT_DEFINITION_SHA256": "c" * 64}],
    }
    changed_trigger = {
        **base,
        "triggers": [{"TRIGGER_NAME": "orders_audit", "ACTION_STATEMENT_SHA256": "d" * 64}],
    }
    changed_routine = {
        **base,
        "routines": [{"ROUTINE_NAME": "reconcile", "ROUTINE_DEFINITION_SHA256": "e" * 64}],
    }
    changed_event = {
        **base,
        "events": [{"EVENT_NAME": "cleanup", "EVENT_DEFINITION_SHA256": "f" * 64}],
    }

    original = schema_fingerprint(base)
    assert schema_fingerprint(changed_trigger) != original
    assert schema_fingerprint(changed_routine) != original
    assert schema_fingerprint(changed_event) != original


def test_extended_schema_inventory_queries_hash_definitions_without_returning_source():
    from app.db.migrations.schema_inspector import _QUERIES

    for section, hash_column in (
        ("triggers", "ACTION_STATEMENT_SHA256"),
        ("routines", "ROUTINE_DEFINITION_SHA256"),
        ("events", "EVENT_DEFINITION_SHA256"),
    ):
        assert section in _QUERIES
        assert hash_column in _QUERIES[section]
        assert "information_schema." in _QUERIES[section]

    assert "DEFINER_SHA256" in _QUERIES["events"]
    assert "SELECT EVENT_NAME, DEFINER," not in _QUERIES["events"]


def test_extended_definition_hash_completeness_fails_closed_on_null_hash():
    from app.db.migrations.schema_inspector import _hashed_definitions_complete

    assert _hashed_definitions_complete([], "definition_hash") is True
    assert _hashed_definitions_complete(
        [{"definition_hash": "a" * 64}], "definition_hash"
    ) is True
    assert _hashed_definitions_complete(
        [{"definition_hash": None}], "definition_hash"
    ) is False
