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
