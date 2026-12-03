import pytest

from app.db.migrations.runner import MigrationRunnerError
from app.db.migrations.schema_inspector import inspect_mysql_schema, schema_fingerprint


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
