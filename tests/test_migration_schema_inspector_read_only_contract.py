"""Schema inventory 的只读边界回归测试。

这些测试不替代真实 MySQL 8 集成测试；它们防止后续改动意外把
诊断查询扩展为 DDL/DML，或移除只读事务保护。
"""
import inspect
import re

from app.db.migrations.schema_inspector import _QUERIES, inspect_mysql_schema


_WRITE_SQL = re.compile(
    r"\\b(?:INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP|TRUNCATE|RENAME|GRANT|REVOKE|CALL)\\b",
    re.IGNORECASE,
)


def test_every_schema_inventory_statement_is_a_read_only_select():
    assert _QUERIES
    for section, statement in _QUERIES.items():
        normalized = statement.strip()
        assert normalized[:6].upper() == "SELECT", section
        assert _WRITE_SQL.search(normalized) is None, section


def test_schema_inspector_enables_read_only_session_before_metadata_reads():
    source = inspect.getsource(inspect_mysql_schema)
    read_only_position = source.index(
        'await connection.exec_driver_sql("SET SESSION TRANSACTION READ ONLY")'
    )
    transaction_position = source.index("async with connection.begin():")
    identity_read_position = source.index("SELECT DATABASE() AS database_name")
    assert read_only_position < transaction_position < identity_read_position


def test_ledger_inspection_is_select_only_and_does_not_create_missing_ledger():
    source = inspect.getsource(inspect_mysql_schema)
    assert "SELECT COUNT(*) FROM information_schema.TABLES" in source
    assert "SELECT revision, checksum, status, execution_order" in source
    assert not re.search(r"\\b(?:INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\\b", source, re.I)
