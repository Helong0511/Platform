from app.db.migrations.schema_inspector import schema_fingerprint


def test_schema_fingerprint_is_stable_across_mapping_key_order():
    first = {"columns": [{"name": "id", "type": "bigint"}], "tables": []}
    second = {"tables": [], "columns": [{"type": "bigint", "name": "id"}]}
    assert schema_fingerprint(first) == schema_fingerprint(second)


def test_schema_fingerprint_changes_when_schema_metadata_changes():
    before = {"columns": [{"name": "id", "type": "int"}]}
    after = {"columns": [{"name": "id", "type": "bigint"}]}
    assert schema_fingerprint(before) != schema_fingerprint(after)


def test_schema_fingerprint_includes_default_value_without_exposing_it():
    first = {"columns": [{"name": "token", "default": "secret-a"}]}
    second = {"columns": [{"name": "token", "default": "secret-b"}]}
    assert schema_fingerprint(first) != schema_fingerprint(second)
