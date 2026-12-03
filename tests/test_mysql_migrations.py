"""MySQL 8.0 隔离迁移集成测试。

只连接 CI 显式注入的临时 MySQL 服务；未配置时跳过。
禁止从应用生产配置读取数据库连接串。
"""
from __future__ import annotations

import asyncio
import decimal

import hashlib
import ipaddress
import os
import secrets
from pathlib import Path

import pytest
import pymysql
import threading
from concurrent.futures import ThreadPoolExecutor

from app.db.migrations.sql_parser import split_mysql_statements


HOST = os.getenv("MYSQL_INTEGRATION_HOST")
DATABASE = os.getenv("MYSQL_INTEGRATION_DATABASE", "platform_ci")
_DESTRUCTIVE_TESTS_ENABLED = os.getenv("MYSQL_INTEGRATION_ALLOW_DESTRUCTIVE_TESTS") == "1"


def _is_loopback_host(host: str | None) -> bool:
    """只允许本机隔离 MySQL；禁止迁移测试误连远程/生产数据库。"""
    if not host:
        return False
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return False


_SAFE_MYSQL_CI = (
    os.getenv("UNIT_TEST") == "1"
    and os.getenv("GITHUB_ACTIONS") == "true"
    and _DESTRUCTIVE_TESTS_ENABLED
    and _is_loopback_host(HOST)
    and DATABASE == "platform_ci"
)

# CI 若显式开启了测试模式却未满足隔离条件，直接失败而不是静默跳过，
# 防止错误配置导致破坏性迁移测试连向非测试数据库。
if (os.getenv("GITHUB_ACTIONS") == "true" or (os.getenv("UNIT_TEST") == "1" and HOST)) and not _SAFE_MYSQL_CI:
    raise RuntimeError(
        "拒绝执行破坏性 MySQL 迁移测试：必须使用 loopback 主机、platform_ci 数据库，"
        "并显式设置 MYSQL_INTEGRATION_ALLOW_DESTRUCTIVE_TESTS=1"
    )

pytestmark = pytest.mark.skipif(
    not _SAFE_MYSQL_CI,
    reason="仅在 GitHub Actions 临时 MySQL 服务中运行破坏性迁移测试",
)


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("localhost", True),
        ("mysql", False),
        ("192.0.2.10", False),
        ("", False),
        (None, False),
    ],
)
def test_destructive_mysql_guard_only_accepts_loopback_hosts(host, expected):
    assert _is_loopback_host(host) is expected


def _connect():
    return pymysql.connect(
        host=HOST,
        port=int(os.getenv("MYSQL_INTEGRATION_PORT", "3306")),
        user=os.getenv("MYSQL_INTEGRATION_USER", "root"),
        password=os.getenv("MYSQL_INTEGRATION_PASSWORD", ""),
        database=os.getenv("MYSQL_INTEGRATION_DATABASE", "platform_ci"),
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
        read_timeout=10,
        write_timeout=10,
    )


def _run_sql_file(cursor, relative_path: str) -> None:
    sql = Path(relative_path).read_text(encoding="utf-8")
    # 集成测试与离线校验共用同一 SQL 解析器，避免测试使用简单 split(';')
    # 而掩盖字符串分号、块注释或 SQL_MODE 转义规则导致的生产执行差异。
    statements = split_mysql_statements(sql)
    for statement in statements:
        cursor.execute(statement)
        if cursor.description:
            cursor.fetchall()


def _index_columns(cursor, table_name: str, index_name: str) -> list[str]:
    """读取隔离 MySQL 索引的真实列顺序，避免只检查索引名称而漏掉 schema drift。"""
    allowed_tables = {"third_party_report_logs", "postback_forward_logs", "postback_forward_queue", "pending_postback_conversions"}
    if table_name not in allowed_tables:
        raise ValueError("unexpected migration test table")
    cursor.execute(f"SHOW INDEX FROM `{table_name}` WHERE Key_name = %s", (index_name,))
    rows = cursor.fetchall()
    return [
        row[4]
        for row in sorted(rows, key=lambda item: item[3])
    ]




def test_cpl_scope_restrict_migration_converts_exact_scope_fks_and_is_repeatable():
    """只将三条准确的 scope 外键改为 RESTRICT，重复执行保持相同结构。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS conversion_deduction_configs")
            cursor.execute("DROP TABLE IF EXISTS advertisers")
            cursor.execute("DROP TABLE IF EXISTS offers")
            cursor.execute("DROP TABLE IF EXISTS publishers")
            for table in ("advertisers", "offers", "publishers"):
                cursor.execute(
                    f"CREATE TABLE `{table}` (id INT NOT NULL PRIMARY KEY) "
                    "ENGINE=InnoDB"
                )
            cursor.execute(
                "CREATE TABLE conversion_deduction_configs ("
                "id INT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "advertiser_id INT NULL, offer_id INT NULL, publisher_id INT NULL, "
                "KEY idx_cpl_advertiser (advertiser_id), "
                "KEY idx_cpl_offer (offer_id), KEY idx_cpl_publisher (publisher_id), "
                "CONSTRAINT fk_test_cpl_advertiser FOREIGN KEY (advertiser_id) "
                "REFERENCES advertisers(id) ON DELETE CASCADE ON UPDATE RESTRICT, "
                "CONSTRAINT fk_test_cpl_offer FOREIGN KEY (offer_id) "
                "REFERENCES offers(id) ON DELETE CASCADE ON UPDATE RESTRICT, "
                "CONSTRAINT fk_test_cpl_publisher FOREIGN KEY (publisher_id) "
                "REFERENCES publishers(id) ON DELETE CASCADE ON UPDATE RESTRICT"
                ") ENGINE=InnoDB"
            )

            migration = "sql/migrations/20261125_cpl_deduction_scope_restrict_fks.sql"
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            cursor.execute(
                "SELECT k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, r.DELETE_RULE, r.UPDATE_RULE "
                "FROM information_schema.KEY_COLUMN_USAGE k "
                "JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
                "ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA "
                "AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME AND r.TABLE_NAME = k.TABLE_NAME "
                "WHERE k.CONSTRAINT_SCHEMA = DATABASE() "
                "AND k.TABLE_NAME = 'conversion_deduction_configs' "
                "AND k.REFERENCED_TABLE_NAME IS NOT NULL "
                "ORDER BY k.COLUMN_NAME"
            )
            assert cursor.fetchall() == (
                ("advertiser_id", "advertisers", "RESTRICT", "RESTRICT"),
                ("offer_id", "offers", "RESTRICT", "RESTRICT"),
                ("publisher_id", "publishers", "RESTRICT", "RESTRICT"),
            )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS conversion_deduction_configs")
            cursor.execute("DROP TABLE IF EXISTS advertisers")
            cursor.execute("DROP TABLE IF EXISTS offers")
            cursor.execute("DROP TABLE IF EXISTS publishers")
        connection.close()


def test_cpl_scope_restrict_migration_rejects_wrong_local_fk_column():
    """同一父表的错误列外键不能被当作 scope 外键，更不能被静默替换。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS conversion_deduction_configs")
            cursor.execute("DROP TABLE IF EXISTS advertisers")
            cursor.execute("DROP TABLE IF EXISTS offers")
            cursor.execute("DROP TABLE IF EXISTS publishers")
            for table in ("advertisers", "offers", "publishers"):
                cursor.execute(
                    f"CREATE TABLE `{table}` (id INT NOT NULL PRIMARY KEY) "
                    "ENGINE=InnoDB"
                )
            cursor.execute(
                "CREATE TABLE conversion_deduction_configs ("
                "id INT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "advertiser_id INT NULL, offer_id INT NULL, publisher_id INT NULL, "
                "unrelated_advertiser_id INT NULL, "
                "KEY idx_cpl_offer (offer_id), KEY idx_cpl_publisher (publisher_id), "
                "KEY idx_unrelated_advertiser (unrelated_advertiser_id), "
                "CONSTRAINT fk_unrelated_advertiser FOREIGN KEY (unrelated_advertiser_id) "
                "REFERENCES advertisers(id) ON DELETE RESTRICT ON UPDATE RESTRICT"
                ") ENGINE=InnoDB"
            )

            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261125_cpl_deduction_scope_restrict_fks.sql",
                )
            assert migration_error.value.args[0] == 1146

            cursor.execute(
                "SELECT COLUMN_NAME, REFERENCED_TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'conversion_deduction_configs' "
                "AND CONSTRAINT_NAME = 'fk_unrelated_advertiser'"
            )
            assert cursor.fetchall() == (("unrelated_advertiser_id", "advertisers"),)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS conversion_deduction_configs")
            cursor.execute("DROP TABLE IF EXISTS advertisers")
            cursor.execute("DROP TABLE IF EXISTS offers")
            cursor.execute("DROP TABLE IF EXISTS publishers")
        connection.close()


def _column_metadata(cursor, table_name: str, column_name: str):
    """读取字段类型、NULL 和默认值，核对迁移结果而不只核对字段名。"""
    allowed_tables = {"third_party_report_logs", "postback_forward_logs", "pending_postback_conversions", "clicks_archive"}
    if table_name not in allowed_tables:
        raise ValueError("unexpected migration test table")
    cursor.execute(f"SHOW COLUMNS FROM `{table_name}` LIKE %s", (column_name,))
    return cursor.fetchone()


def _event_key(source: str, adsid: str, event: str, conversion_id: str | None) -> str:
    # 必须与应用和 SQL migration 的身份规则一致：ViewContent 的 conversion_id
    # 可能由后续 Purchase 补写，仅用于关联，不属于 ViewContent 的幂等身份。
    identity_conversion_id = "" if event == "ViewContent" else (conversion_id or "")
    parts = (source or "", adsid or "", event or "", identity_conversion_id)
    identity = "".join(f"{len(part)}:{part}" for part in parts)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def test_click_archive_url_fields_migration_is_idempotent_and_preserves_existing_rows():
    """既有归档表只增加 URL 列；重复执行不得改写历史记录。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS clicks_archive")
            cursor.execute(
                "CREATE TABLE clicks_archive ("
                "id INT NOT NULL AUTO_INCREMENT, all_headers TEXT NULL, "
                "PRIMARY KEY (id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "INSERT INTO clicks_archive (all_headers) VALUES (%s)",
                ('{"x-test":"kept"}',),
            )

            migration = "sql/migrations/20261122_z_click_archive_url_fields.sql"
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            original = _column_metadata(cursor, "clicks_archive", "original_request_url")
            final = _column_metadata(cursor, "clicks_archive", "final_redirect_url")
            assert original is not None and original[1].lower() == "text" and original[2] == "YES"
            assert final is not None and final[1].lower() == "text" and final[2] == "YES"

            cursor.execute(
                "SELECT id, all_headers, original_request_url, final_redirect_url "
                "FROM clicks_archive ORDER BY id"
            )
            assert cursor.fetchall() == ((1, '{"x-test":"kept"}', None, None),)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS clicks_archive")
        connection.close()


def test_click_archive_url_fields_migration_rejects_wrong_existing_column_type():
    """同名 URL 列类型错误时必须 fail closed，不得当作迁移完成。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS clicks_archive")
            cursor.execute(
                "CREATE TABLE clicks_archive ("
                "id INT NOT NULL AUTO_INCREMENT, all_headers TEXT NULL, "
                "original_request_url VARCHAR(100) NULL, PRIMARY KEY (id)) "
                "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )

            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261122_z_click_archive_url_fields.sql",
                )
            assert migration_error.value.args[0] == 1060
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS clicks_archive")
        connection.close()



def test_click_archive_url_fields_migration_skips_when_archive_table_is_absent():
    """归档表尚未创建时 migration 应安全跳过，后续由服务完整 DDL 建表。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS clicks_archive")
            _run_sql_file(cursor, "sql/migrations/20261122_z_click_archive_url_fields.sql")
            cursor.execute("SHOW TABLES LIKE 'clicks_archive'")
            assert cursor.fetchone() is None
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS clicks_archive")
        connection.close()


def test_pending_postback_pii_retention_migration_is_idempotent_and_preserves_history():
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS pending_postback_conversions")
            cursor.execute(
                "CREATE TABLE pending_postback_conversions ("
                "id INT NOT NULL AUTO_INCREMENT, status VARCHAR(20) NOT NULL, "
                "created_at DATETIME NOT NULL, rejected_at DATETIME NULL, "
                "PRIMARY KEY (id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "INSERT INTO pending_postback_conversions (status, created_at) "
                "VALUES ('approved', '2026-01-01 00:00:00'), ('pending', '2026-01-01 00:00:00')"
            )

            migration = "sql/migrations/20261122_pending_postback_pii_retention.sql"
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            marker = _column_metadata(cursor, "pending_postback_conversions", "pii_scrubbed_at")
            assert marker is not None
            assert marker[1].lower() == "datetime"
            assert marker[2] == "YES"

            cursor.execute("SHOW INDEX FROM pending_postback_conversions")
            rows = [
                row for row in cursor.fetchall()
                if row[2] == "idx_pending_postback_pii_retention"
            ]
            assert len(rows) == 4
            assert all(row[1] == 1 for row in rows)
            assert [row[4] for row in sorted(rows, key=lambda row: row[3])] == [
                "pii_scrubbed_at", "status", "created_at", "id"
            ]

            cursor.execute(
                "SELECT status, pii_scrubbed_at FROM pending_postback_conversions ORDER BY id"
            )
            assert cursor.fetchall() == (("approved", None), ("pending", None))
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS pending_postback_conversions")
        connection.close()


def test_pending_postback_pii_migration_rejects_wrong_same_name_index():
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS pending_postback_conversions")
            cursor.execute(
                "CREATE TABLE pending_postback_conversions ("
                "id INT NOT NULL AUTO_INCREMENT, status VARCHAR(20) NOT NULL, "
                "created_at DATETIME NOT NULL, rejected_at DATETIME NULL, "
                "pii_scrubbed_at DATETIME NULL, PRIMARY KEY (id), "
                "KEY idx_pending_postback_pii_retention (status)) "
                "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )

            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261122_pending_postback_pii_retention.sql",
                )
            assert migration_error.value.args[0] == 1061

            cursor.execute("SHOW INDEX FROM pending_postback_conversions")
            rows = [
                row for row in cursor.fetchall()
                if row[2] == "idx_pending_postback_pii_retention"
            ]
            assert len(rows) == 1
            assert rows[0][4] == "status"
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS pending_postback_conversions")
        connection.close()


def test_event_key_migration_preserves_legacy_unique_index_when_new_key_collides():
    """新事件键碰撞时迁移失败，但旧唯一约束必须继续保护在线数据。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                """
                CREATE TABLE third_party_report_logs (
                    id INT NOT NULL AUTO_INCREMENT,
                    source VARCHAR(50) NOT NULL,
                    adsid VARCHAR(500) NOT NULL,
                    event VARCHAR(50) NOT NULL,
                    conversion_id VARCHAR(255) NULL,
                    event_key VARCHAR(64) NULL,
                    PRIMARY KEY (id),
                    UNIQUE KEY unique_source_adsid (source, adsid)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            collision_key = hashlib.sha256(b"synthetic-event-key-collision").hexdigest()
            cursor.executemany(
                "INSERT INTO third_party_report_logs "
                "(source, adsid, event, conversion_id, event_key) "
                "VALUES (%s, %s, %s, %s, %s)",
                [
                    ("source-a", "ad-a", "Purchase", "conv-a", collision_key),
                    ("source-b", "ad-b", "Purchase", "conv-b", collision_key),
                ],
            )

            with pytest.raises(pymysql.err.IntegrityError):
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261110_third_party_report_event_idempotency.sql",
                )

            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            index_names = {row[2] for row in cursor.fetchall()}
            assert "unique_source_adsid" in index_names
            assert "unique_event_key" not in index_names
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_event_migration_rejects_wrong_same_name_index_without_dropping_legacy_unique():
    """同名但错误的 event 索引必须阻断迁移，保留旧唯一约束，防止静默失去保护。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, source VARCHAR(50) NOT NULL, "
                "adsid VARCHAR(500) NOT NULL, event VARCHAR(50) NOT NULL, "
                "conversion_id VARCHAR(255) NULL, PRIMARY KEY (id), "
                "UNIQUE KEY unique_source_adsid (source, adsid), "
                "KEY unique_event_key (event)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261110_third_party_report_event_idempotency.sql",
                )
            assert migration_error.value.args[0] == 1061
            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            indexes = cursor.fetchall()
            index_names = {row[2] for row in indexes}
            assert "unique_source_adsid" in index_names
            assert "unique_event_key" in index_names
            wrong_index_columns = [row[4] for row in indexes if row[2] == "unique_event_key"]
            assert wrong_index_columns == ["event"]
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()

def test_event_migration_rejects_wrong_legacy_unique_index_without_dropping_it():
    """同名但定义错误的旧索引必须阻断迁移，不能被迁移误删。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, source VARCHAR(50) NOT NULL, "
                "adsid VARCHAR(500) NOT NULL, event VARCHAR(50) NOT NULL, "
                "conversion_id VARCHAR(255) NULL, PRIMARY KEY (id), "
                "KEY unique_source_adsid (event)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "INSERT INTO third_party_report_logs "
                "(source, adsid, event, conversion_id) "
                "VALUES ('synthetic-source', 'synthetic-adsid', 'Purchase', 'synthetic-conversion')"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261110_third_party_report_event_idempotency.sql",
                )
            assert migration_error.value.args[0] == 1146
            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            indexes = cursor.fetchall()
            index_names = {row[2] for row in indexes}
            assert "unique_source_adsid" in index_names
            assert "unique_event_key" in index_names
            legacy_rows = [row for row in indexes if row[2] == "unique_source_adsid"]
            assert len(legacy_rows) == 1
            assert legacy_rows[0][1] == 1
            assert legacy_rows[0][4] == "event"
            cursor.execute(
                "SELECT source, adsid, event, conversion_id "
                "FROM third_party_report_logs WHERE id = 1"
            )
            assert cursor.fetchone() == (
                "synthetic-source", "synthetic-adsid", "Purchase", "synthetic-conversion"
            )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_outbox_migration_rejects_wrong_same_name_due_index():
    """错误的同名 Outbox 索引必须阻断迁移，不能被静默视为已存在。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, amount DECIMAL(12,2) NULL, "
                "status VARCHAR(20) NOT NULL DEFAULT 'pending', report_start_time DATETIME NULL, "
                "PRIMARY KEY (id), KEY idx_third_party_outbox_due (status)) "
                "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(cursor, "sql/migrations/20261111_third_party_report_outbox.sql")
            assert migration_error.value.args[0] == 1061
            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            indexes = cursor.fetchall()
            assert [row[4] for row in indexes if row[2] == "idx_third_party_outbox_due"] == ["status"]
            cursor.execute(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'third_party_report_logs' "
                "AND COLUMN_NAME = 'next_retry_time'"
            )
            assert cursor.fetchone() == ("next_retry_time",)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_outbox_migration_rejects_prefix_same_name_due_index():
    """列名正确但带前缀的同名 Outbox 索引不能冒充完整索引。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, outbox_enqueued TINYINT(1) NOT NULL DEFAULT 0, "
                "status VARCHAR(20) NOT NULL DEFAULT 'pending', next_retry_time DATETIME NULL, "
                "report_start_time DATETIME NULL, PRIMARY KEY (id), "
                "KEY idx_third_party_outbox_due "
                "(outbox_enqueued, status(5), next_retry_time, report_start_time, id)) "
                "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(cursor, "sql/migrations/20261111_third_party_report_outbox.sql")
            assert migration_error.value.args[0] == 1061
            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            indexes = [
                row for row in cursor.fetchall()
                if row[2] == "idx_third_party_outbox_due"
            ]
            assert len(indexes) == 5
            status_index = next(row for row in indexes if row[4] == "status")
            assert status_index[7] == 5
            assert all(row[1] == 1 for row in indexes)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_pii_migration_rejects_wrong_same_name_retention_index():
    """错误的同名 PII 扫描索引必须阻断迁移，避免跳过必要索引。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "completed_at DATETIME NULL, PRIMARY KEY (id), "
                "KEY idx_third_party_pii_retention (created_at)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "CREATE TABLE postback_forward_logs ("
                "id INT NOT NULL AUTO_INCREMENT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "completed_at DATETIME NULL, PRIMARY KEY (id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(cursor, "sql/migrations/20261112_third_party_report_pii_retention.sql")
            assert migration_error.value.args[0] == 1061
            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            indexes = cursor.fetchall()
            assert [row[4] for row in indexes if row[2] == "idx_third_party_pii_retention"] == ["created_at"]
            cursor.execute(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'third_party_report_logs' "
                "AND COLUMN_NAME = 'pii_scrubbed_at'"
            )
            assert cursor.fetchone() == ("pii_scrubbed_at",)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()

def test_pii_migration_rejects_unique_same_name_forward_retention_index():
    """下游转发日志的同名唯一索引不能冒充普通保留扫描索引。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "completed_at DATETIME NULL, PRIMARY KEY (id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "CREATE TABLE postback_forward_logs ("
                "id INT NOT NULL AUTO_INCREMENT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "completed_at DATETIME NULL, pii_scrubbed_at DATETIME NULL, "
                "PRIMARY KEY (id), UNIQUE KEY idx_forward_log_pii_retention "
                "(pii_scrubbed_at, created_at, id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(cursor, "sql/migrations/20261112_third_party_report_pii_retention.sql")
            assert migration_error.value.args[0] == 1061
            cursor.execute("SHOW INDEX FROM postback_forward_logs")
            rows = [row for row in cursor.fetchall() if row[2] == "idx_forward_log_pii_retention"]
            assert len(rows) == 3
            assert all(row[1] == 0 for row in rows)
            assert [row[4] for row in sorted(rows, key=lambda row: row[3])] == [
                "pii_scrubbed_at", "created_at", "id"
            ]
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()



def test_short_click_batch_migration_rejects_wrong_same_name_table():
    """短链接点击账本的错误同名表必须 fail-closed，且原表数据/结构不被覆盖。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS short_link_click_sync_batches")
            cursor.execute(
                "CREATE TABLE short_link_click_sync_batches ("
                "batch_id VARCHAR(64) NOT NULL PRIMARY KEY, "
                "short_code VARCHAR(20) NOT NULL"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            )
            cursor.execute(
                "INSERT INTO short_link_click_sync_batches (batch_id, short_code) "
                "VALUES ('keep-this-row', 'keep-code')"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261110_short_link_click_sync_idempotency.sql",
                )
            assert migration_error.value.args[0] == 1146
            cursor.execute(
                "SELECT batch_id, short_code FROM short_link_click_sync_batches"
            )
            assert cursor.fetchall() == (("keep-this-row", "keep-code"),)
            cursor.execute(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'short_link_click_sync_batches'"
            )
            assert cursor.fetchone()[0] == 2
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS short_link_click_sync_batches")
        connection.close()


def test_mysql_migrations_create_idempotency_schema_and_backfill_event_keys():
    baseline_schema = Path("sql/platform.sql").read_text(encoding="utf-8")
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            # 点击刷盘账本迁移可重复执行，不丢失已存在的数据。
            _run_sql_file(
                cursor,
                "sql/migrations/20261110_short_link_click_sync_idempotency.sql",
            )
            cursor.execute(
                "INSERT INTO short_link_click_sync_batches "
                "(batch_id, short_code, click_count) VALUES (%s, %s, %s)",
                ("ci-migration-batch", "ci-code", 3),
            )
            _run_sql_file(
                cursor,
                "sql/migrations/20261110_short_link_click_sync_idempotency.sql",
            )
            cursor.execute(
                "SELECT short_code, click_count FROM short_link_click_sync_batches "
                "WHERE batch_id = %s",
                ("ci-migration-batch",),
            )
            assert cursor.fetchone() == ("ci-code", 3)

            # 构造 main 旧版第三方日志结构及历史记录，验证真实 SQL 回填。
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                """
                CREATE TABLE third_party_report_logs (
                    id INT NOT NULL AUTO_INCREMENT,
                    source VARCHAR(50) NOT NULL,
                    adsid VARCHAR(500) NOT NULL,
                    event VARCHAR(50) NOT NULL,
                    conversion_id VARCHAR(255) NULL,
                    amount DECIMAL(12, 2) NULL,
                    email VARCHAR(255) NULL,
                    ip VARCHAR(50) NULL,
                    phone VARCHAR(50) NULL,
                    ua TEXT NULL,
                    report_params TEXT NULL,
                    response_body TEXT NULL,
                    log_id VARCHAR(100) NULL,
                    error_message TEXT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'pending',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    report_start_time DATETIME NULL,
                    completed_at DATETIME NULL,
                    PRIMARY KEY (id),
                    UNIQUE KEY unique_source_adsid (source, adsid)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                  COLLATE=utf8mb4_0900_ai_ci
                """
            )
            historical = ("短链", "广告|标识", "ViewContent", "转化:一")
            historical_case_variant = (
                "short-link", "case-variant-ad", "viewcontent", "case-sensitive-conversion"
            )
            cursor.executemany(
                "INSERT INTO third_party_report_logs "
                "(source, adsid, event, conversion_id) VALUES (%s, %s, %s, %s)",
                [historical, historical_case_variant],
            )

            # 构造历史下游转发日志，验证 PII 迁移同时覆盖该表且不改写历史内容。
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute(
                """
                CREATE TABLE postback_forward_logs (
                    id INT NOT NULL AUTO_INCREMENT,
                    conversion_id INT NOT NULL,
                    product_id INT NULL,
                    publisher_id INT NULL,
                    downstream_url VARCHAR(500) NOT NULL,
                    request_method VARCHAR(10) NOT NULL,
                    request_data TEXT NULL,
                    request_params TEXT NULL,
                    response_status INT NULL,
                    response_body TEXT NULL,
                    success BOOLEAN NOT NULL DEFAULT 0,
                    error_message TEXT NULL,
                    retry_count INT NOT NULL DEFAULT 0,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    completed_at DATETIME NULL,
                    PRIMARY KEY (id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                  COLLATE=utf8mb4_0900_ai_ci
                """
            )
            cursor.execute(
                "INSERT INTO postback_forward_logs "
                "(conversion_id, downstream_url, request_method, request_params, "
                "response_body, created_at, completed_at) "
                "VALUES (1, %s, 'GET', %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
                (
                    "https://downstream.invalid/cb?email=alice%40example.invalid",
                    '{"email":"alice@example.invalid","ip":"203.0.113.8"}',
                    '{"echo":"alice@example.invalid"}',
                ),
            )

            # 模拟迁移在首个 ADD COLUMN 成功后中断：字段已存在但尚未回填。
            cursor.execute(
                "ALTER TABLE third_party_report_logs "
                "ADD COLUMN event_key VARCHAR(64) NULL COMMENT 'CI interrupted migration' AFTER event"
            )
            _run_sql_file(
                cursor,
                "sql/migrations/20261110_third_party_report_event_idempotency.sql",
            )
            # 完整重复执行必须保持安全且不改写已回填的事件身份。
            _run_sql_file(
                cursor,
                "sql/migrations/20261110_third_party_report_event_idempotency.sql",
            )

            cursor.execute(
                "SELECT event_key FROM third_party_report_logs WHERE id = 1"
            )
            assert cursor.fetchone()[0] == _event_key(*historical)
            cursor.execute(
                "SELECT event_key FROM third_party_report_logs WHERE id = 2"
            )
            # MySQL 默认 *_ci 排序规则不应让 SQL 将小写 viewcontent 当作 ViewContent；
            # 必须与 Python 的大小写敏感事件身份算法一致。
            assert cursor.fetchone()[0] == _event_key(*historical_case_variant)

            # 新索引允许同一 source/adsid 的不同事件分别入账。
            source, adsid = "short_link", "same-ad-id"
            rows = [
                (source, adsid, "ViewContent", None),
                (source, adsid, "Purchase", "conversion-001"),
            ]
            for row in rows:
                cursor.execute(
                    "INSERT INTO third_party_report_logs "
                    "(source, adsid, event, conversion_id, event_key) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (*row, _event_key(*row)),
                )

            assert _event_key(*rows[0]) != _event_key(*rows[1])
            with pytest.raises(pymysql.err.IntegrityError):
                cursor.execute(
                    "INSERT INTO third_party_report_logs "
                    "(source, adsid, event, conversion_id, event_key) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (*rows[1], _event_key(*rows[1])),
                )

            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            index_names = {row[2] for row in cursor.fetchall()}
            assert "unique_event_key" in index_names
            assert "unique_source_adsid" not in index_names
            event_key_column = _column_metadata(cursor, "third_party_report_logs", "event_key")
            assert event_key_column[1].lower() == "varchar(64)"
            assert event_key_column[2] == "NO"
            assert _index_columns(cursor, "third_party_report_logs", "unique_event_key") == ["event_key"]

            # 模拟 Outbox 迁移在第一个字段已添加后中断；续跑应补齐其它字段和索引。
            cursor.execute(
                "ALTER TABLE third_party_report_logs "
                "ADD COLUMN outbox_enqueued TINYINT(1) NOT NULL DEFAULT 0"
            )
            _run_sql_file(
                cursor,
                "sql/migrations/20261111_third_party_report_outbox.sql",
            )
            # 重复执行不应因重复字段/索引而失败。
            _run_sql_file(
                cursor,
                "sql/migrations/20261111_third_party_report_outbox.sql",
            )
            cursor.execute(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'third_party_report_logs'"
            )
            outbox_columns = {row[0] for row in cursor.fetchall()}
            assert {
                "outbox_enqueued",
                "short_link_id",
                "cloak_name",
                "short_code",
                "click_time",
                "next_retry_time",
            }.issubset(outbox_columns)
            assert "facebook_access_token" not in outbox_columns

            cursor.execute(
                "SELECT outbox_enqueued FROM third_party_report_logs WHERE id = 1"
            )
            assert cursor.fetchone() == (0,)
            cursor.execute(
                "UPDATE third_party_report_logs SET outbox_enqueued = 1, short_link_id = 7, "
                "cloak_name = 'ci-cloak', short_code = 'ci-short', "
                "next_retry_time = CURRENT_TIMESTAMP WHERE id = 1"
            )
            cursor.execute(
                "SELECT outbox_enqueued, short_link_id, cloak_name, short_code "
                "FROM third_party_report_logs WHERE id = 1"
            )
            assert cursor.fetchone() == (1, 7, "ci-cloak", "ci-short")

            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            outbox_index_names = {row[2] for row in cursor.fetchall()}
            assert "idx_third_party_outbox_due" in outbox_index_names
            for column_name, expected_type in (
                ("outbox_enqueued", "tinyint(1)"),
                ("short_link_id", "int"),
                ("cloak_name", "varchar(100)"),
                ("short_code", "varchar(100)"),
                ("click_time", "datetime"),
                ("next_retry_time", "datetime"),
            ):
                metadata = _column_metadata(cursor, "third_party_report_logs", column_name)
                assert metadata is not None, column_name
                assert metadata[1].lower() == expected_type, column_name
            outbox_flag = _column_metadata(cursor, "third_party_report_logs", "outbox_enqueued")
            assert outbox_flag[2] == "NO"
            assert str(outbox_flag[4]) == "0"
            assert _index_columns(cursor, "third_party_report_logs", "idx_third_party_outbox_due") == [
                "outbox_enqueued", "status", "next_retry_time", "report_start_time", "id"
            ]

            # PII 清理迁移仅增加标记/索引，不在迁移时删除历史数据。
            cursor.execute(
                "UPDATE third_party_report_logs SET email = %s, ip = %s, phone = %s, "
                "ua = %s, report_params = %s, response_body = %s WHERE id = 1",
                (
                    "alice@example.invalid", "203.0.113.8", "4155550123",
                    "ci-private-agent", '{"email":"alice@example.invalid"}',
                    '{"echo":"alice@example.invalid"}',
                ),
            )
            # 模拟 PII 迁移在第一张表的清理标记列创建后中断。
            cursor.execute(
                "ALTER TABLE third_party_report_logs "
                "ADD COLUMN pii_scrubbed_at DATETIME NULL"
            )
            _run_sql_file(
                cursor,
                "sql/migrations/20261112_third_party_report_pii_retention.sql",
            )
            # 包括两个表的字段/索引在内，整份脚本可安全重跑。
            _run_sql_file(
                cursor,
                "sql/migrations/20261112_third_party_report_pii_retention.sql",
            )
            cursor.execute(
                "SELECT email, ip, phone, ua, report_params, response_body, "
                "pii_scrubbed_at, event_key FROM third_party_report_logs WHERE id = 1"
            )
            pii_row = cursor.fetchone()
            assert pii_row[:6] == (
                "alice@example.invalid", "203.0.113.8", "4155550123",
                "ci-private-agent", '{"email":"alice@example.invalid"}',
                '{"echo":"alice@example.invalid"}',
            )
            assert pii_row[6] is None
            assert pii_row[7] == _event_key(*historical)

            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            pii_index_names = {row[2] for row in cursor.fetchall()}
            assert "idx_third_party_pii_retention" in pii_index_names

            cursor.execute(
                "SELECT downstream_url, request_params, response_body, pii_scrubbed_at "
                "FROM postback_forward_logs WHERE id = 1"
            )
            forward_row = cursor.fetchone()
            assert forward_row == (
                "https://downstream.invalid/cb?email=alice%40example.invalid",
                '{"email":"alice@example.invalid","ip":"203.0.113.8"}',
                '{"echo":"alice@example.invalid"}',
                None,
            )
            cursor.execute("SHOW INDEX FROM postback_forward_logs")
            forward_index_names = {row[2] for row in cursor.fetchall()}
            assert "idx_forward_log_pii_retention" in forward_index_names
            for table_name in ("third_party_report_logs", "postback_forward_logs"):
                pii_metadata = _column_metadata(cursor, table_name, "pii_scrubbed_at")
                assert pii_metadata is not None
                assert pii_metadata[1].lower() == "datetime"
                assert pii_metadata[2] == "YES"
            assert _index_columns(cursor, "third_party_report_logs", "idx_third_party_pii_retention") == [
                "pii_scrubbed_at", "created_at", "id"
            ]
            assert _index_columns(cursor, "postback_forward_logs", "idx_forward_log_pii_retention") == [
                "pii_scrubbed_at", "created_at", "id"
            ]

            for column in (
                "pii_scrubbed_at",
                "idx_third_party_pii_retention",
                "idx_forward_log_pii_retention",
                "outbox_enqueued",
                "short_link_id",
                "cloak_name",
                "short_code",
                "click_time",
                "next_retry_time",
                "idx_third_party_outbox_due",
            ):
                assert column in baseline_schema

            # 使用两个独立 MySQL 连接真实竞争同一 Outbox 行的租约。
            # 这验证 InnoDB 条件 UPDATE 的实际仲裁，而不是仅模拟 rowcount。
            cursor.execute(
                "INSERT INTO third_party_report_logs "
                "(source, adsid, event, event_key, conversion_id, amount, status, "
                "outbox_enqueued, next_retry_time, report_start_time) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, 1, CURRENT_TIMESTAMP, NULL)",
                (
                    "postback", "ci-outbox-claim", "Purchase",
                    hashlib.sha256(b"ci-outbox-claim").hexdigest(),
                    "ci-outbox-conversion", "1.00", "pending",
                ),
            )
            cursor.execute(
                "SELECT id FROM third_party_report_logs WHERE adsid = %s",
                ("ci-outbox-claim",),
            )
            claim_row_id = cursor.fetchone()[0]

            barrier = threading.Barrier(2)

            def _claim_from_independent_connection():
                claim_connection = _connect()
                claim_connection.autocommit(False)
                try:
                    barrier.wait(timeout=5)
                    with claim_connection.cursor() as claim_cursor:
                        claim_cursor.execute(
                            "UPDATE third_party_report_logs "
                            "SET report_start_time = CURRENT_TIMESTAMP "
                            "WHERE id = %s AND outbox_enqueued = 1 "
                            "AND status IN ('pending', 'failed') "
                            "AND (report_start_time IS NULL OR "
                            "report_start_time < DATE_SUB(CURRENT_TIMESTAMP, INTERVAL 300 SECOND)) "
                            "AND (next_retry_time IS NULL OR next_retry_time <= CURRENT_TIMESTAMP)",
                            (claim_row_id,),
                        )
                        affected = claim_cursor.rowcount
                    claim_connection.commit()
                    return affected
                finally:
                    claim_connection.close()

            with ThreadPoolExecutor(max_workers=2) as executor:
                claim_results = list(
                    executor.map(
                        lambda _: _claim_from_independent_connection(),
                        range(2),
                    )
                )
            assert sorted(claim_results) == [0, 1], (
                "同一 Outbox 行只能由一个独立 MySQL worker 取得发送租约"
            )
    finally:
        connection.close()



def test_cap_reservation_migration_is_idempotent_and_matches_mysql_schema():
    """在 CI 专用 MySQL 8.0.16+ 实际执行账本迁移，核对 CHECK、字段、索引和 utf8mb4。"""
    baseline_schema = Path("sql/platform.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS cap_reservations" in baseline_schema
    assert "redis_token_cleaned" in baseline_schema
    for check_name in (
        "chk_cap_reservation_key_sha256",
        "chk_cap_reservation_offer_positive",
        "chk_cap_reservation_publisher_positive",
        "chk_cap_reservation_attempts_nonnegative",
        "chk_cap_reservation_kind_date",
        "chk_cap_reservation_state",
    ):
        assert check_name in baseline_schema

    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            migration = "sql/migrations/20261111_cap_reservation_ledger.sql"
            _run_sql_file(cursor, migration)
            # CREATE TABLE IF NOT EXISTS 必须允许重复部署，不得破坏既有账本数据。
            cursor.execute(
                "INSERT INTO cap_reservations "
                "(reservation_key, platform, conversion_id, event_name, offer_id, "
                "cap_kind, business_date, redis_counter_key, redis_token_key, state) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    "a" * 64, "ci", "conversion-1", "purchase", 77,
                    "daily", "2026-11-11", "counter:key",
                    "counter:key:reservation:" + "a" * 64, "PREPARED",
                ),
            )
            _run_sql_file(cursor, migration)

            cursor.execute(
                "SELECT reservation_key, state, redis_reserved, redis_token_cleaned "
                "FROM cap_reservations WHERE reservation_key = %s",
                ("a" * 64,),
            )
            assert cursor.fetchone() == ("a" * 64, "PREPARED", 0, 0)

            cursor.execute("SHOW CREATE TABLE cap_reservations")
            create_sql = cursor.fetchone()[1]
            assert "DEFAULT CHARSET=utf8mb4" in create_sql
            assert "COLLATE=utf8mb4_unicode_ci" in create_sql
            assert "redis_reserved" in create_sql
            assert "redis_token_cleaned" in create_sql

            cursor.execute("SHOW INDEX FROM cap_reservations")
            index_names = {row[2] for row in cursor.fetchall()}
            assert {
                "uq_cap_reservation_key",
                "idx_cap_reservation_state_updated",
                "idx_cap_reservation_lease",
                "idx_cap_reservation_event",
                "idx_cap_reservation_scope",
            }.issubset(index_names)

            cursor.execute(
                "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations' "
                "AND CONSTRAINT_TYPE = 'CHECK'"
            )
            check_names = {row[0] for row in cursor.fetchall()}
            assert {
                "chk_cap_reservation_key_sha256",
                "chk_cap_reservation_offer_positive",
                "chk_cap_reservation_publisher_positive",
                "chk_cap_reservation_attempts_nonnegative",
                "chk_cap_reservation_kind_date",
                "chk_cap_reservation_state",
            }.issubset(check_names)

            # 数据库必须真正拒绝非法账本语义，不能只依赖 Python Service 校验。
            with pytest.raises(pymysql.err.OperationalError) as check_error:
                cursor.execute(
                    "INSERT INTO cap_reservations "
                    "(reservation_key, platform, conversion_id, event_name, offer_id, "
                    "cap_kind, business_date, redis_counter_key, redis_token_key, state) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        "b" * 64, "ci", "conversion-invalid", "purchase", 77,
                        "daily", None, "counter:key", "counter:key:reservation:invalid",
                        "PREPARED",
                    ),
                )
            # MySQL CHECK 约束错误码 3819 在 PyMySQL 中映射为 OperationalError。
            assert check_error.value.args[0] == 3819

            cursor.execute(
                "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations'"
            )
            columns = {row[0]: (row[1].lower(), row[2]) for row in cursor.fetchall()}
            assert columns["id"] == ("int", "NO")
            assert columns["reservation_key"] == ("varchar(64)", "NO")
            assert columns["publisher_id"][1] == "YES"
            assert columns["business_date"][1] == "YES"
            assert columns["redis_reserved"] == ("tinyint(1)", "NO")
            assert columns["redis_token_cleaned"] == ("tinyint(1)", "NO")
    finally:
        connection.close()







def test_cap_reservation_migration_rejects_database_side_updated_at_trigger():
    """迁移表不能额外引入 ORM 模型未声明的数据库级 ON UPDATE 行为。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            _run_sql_file(cursor, "sql/migrations/20261111_cap_reservation_ledger.sql")
            cursor.execute(
                "ALTER TABLE cap_reservations MODIFY updated_at "
                "DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                "ON UPDATE CURRENT_TIMESTAMP"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261111_cap_reservation_ledger.sql",
                )
            assert migration_error.value.args[0] == 1146
            cursor.execute(
                "SELECT LOWER(EXTRA) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations' "
                "AND COLUMN_NAME = 'updated_at'"
            )
            assert "on update" in cursor.fetchone()[0]
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()


def test_cap_reservation_migration_rejects_wrong_column_default():
    """关键状态列的默认值漂移必须阻断迁移，不能只核对字段类型与 NULL 属性。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            _run_sql_file(cursor, "sql/migrations/20261111_cap_reservation_ledger.sql")
            cursor.execute(
                "ALTER TABLE cap_reservations ALTER COLUMN attempts SET DEFAULT 5"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261111_cap_reservation_ledger.sql",
                )
            assert migration_error.value.args[0] == 1146
            cursor.execute(
                "SELECT COLUMN_DEFAULT FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations' "
                "AND COLUMN_NAME = 'attempts'"
            )
            assert cursor.fetchone()[0] == "5"
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()


def test_cap_reservation_migration_rejects_non_unique_same_name_unique_index():
    """同名同列但唯一性错误的索引必须被拒绝，不能只比较索引名称与列顺序。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            _run_sql_file(cursor, "sql/migrations/20261111_cap_reservation_ledger.sql")
            cursor.execute("ALTER TABLE cap_reservations DROP INDEX uq_cap_reservation_key")
            cursor.execute(
                "ALTER TABLE cap_reservations ADD INDEX uq_cap_reservation_key (reservation_key)"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261111_cap_reservation_ledger.sql",
                )
            assert migration_error.value.args[0] == 1146
            cursor.execute(
                "SHOW INDEX FROM cap_reservations WHERE Key_name = %s",
                ("uq_cap_reservation_key",),
            )
            rows = cursor.fetchall()
            assert len(rows) == 1
            assert rows[0][1] == 1  # NON_UNIQUE：原错误索引仍存在且未被迁移改写
            assert rows[0][4] == "reservation_key"
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()


def test_cap_reservation_migration_rejects_wrong_same_name_table():
    """同名但结构错误的 Cap 账本表必须阻断迁移，不能被 IF NOT EXISTS 静默放过。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            cursor.execute(
                "CREATE TABLE cap_reservations ("
                "id INT NOT NULL AUTO_INCREMENT, reservation_key VARCHAR(64) NOT NULL, "
                "PRIMARY KEY (id), UNIQUE KEY uq_cap_reservation_key (reservation_key)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261111_cap_reservation_ledger.sql",
                )
            # MySQL 1146 为不存在表；PyMySQL 将其映射为 ProgrammingError。
            assert migration_error.value.args[0] == 1146
            cursor.execute(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations'"
            )
            assert {row[0] for row in cursor.fetchall()} == {"id", "reservation_key"}
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()


def test_mysql_outbox_commit_ack_loss_preserves_stable_event_identity():
    """在隔离 MySQL/InnoDB 上注入 COMMIT 响应丢失，验证两种提交结果都可安全恢复。

    此测试在 COMMIT 已由服务端执行后，故意让测试客户端抛出连接错误，
    模拟客户端未收到 COMMIT 响应；另验证事务实际回滚时，同一 event_key 可重试。
    不调用真实第三方接口，也不连接生产数据库。
    """
    table = "third_party_report_ack_loss_ci"
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS {table}")
            cursor.execute(
                f"CREATE TABLE {table} ("
                "id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "event_key CHAR(64) NOT NULL, "
                "status VARCHAR(20) NOT NULL, "
                "UNIQUE KEY uq_ack_loss_event_key (event_key)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )

        # 情形一：MySQL 已提交，但客户端没有收到 COMMIT ACK。
        committed_key = hashlib.sha256(b"ci-outbox-commit-ack-lost").hexdigest()
        connection.autocommit(False)
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} (event_key, status) VALUES (%s, %s)",
                (committed_key, "pending"),
            )
        connection.commit()

        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"UPDATE {table} SET status = %s WHERE event_key = %s",
                    ("success", committed_key),
                )
            connection.commit()  # InnoDB 服务端已确认事务提交。
            raise pymysql.err.OperationalError(
                2013, "simulated lost COMMIT acknowledgement after server commit"
            )
        except pymysql.err.OperationalError as exc:
            assert "simulated lost COMMIT acknowledgement" in str(exc)
        finally:
            connection.close()

        # 新连接核对真实持久化结果：成功状态已经提交，事件仍只有一条。
        verify = _connect()
        try:
            with verify.cursor() as cursor:
                cursor.execute(
                    f"SELECT status, COUNT(*) OVER () FROM {table} WHERE event_key = %s",
                    (committed_key,),
                )
                assert cursor.fetchone() == ("success", 1)
                with pytest.raises(pymysql.err.IntegrityError):
                    cursor.execute(
                        f"INSERT INTO {table} (event_key, status) VALUES (%s, %s)",
                        (committed_key, "pending"),
                    )
        finally:
            verify.close()

        # 情形二：连接故障发生在事务提交前，数据库回滚；同一 event_key 重试成功。
        rolled_back_key = hashlib.sha256(b"ci-outbox-commit-not-applied").hexdigest()
        retry_connection = _connect()
        retry_connection.autocommit(False)
        try:
            with retry_connection.cursor() as cursor:
                cursor.execute(
                    f"INSERT INTO {table} (event_key, status) VALUES (%s, %s)",
                    (rolled_back_key, "pending"),
                )
            retry_connection.commit()
            with retry_connection.cursor() as cursor:
                cursor.execute(
                    f"UPDATE {table} SET status = %s WHERE event_key = %s",
                    ("success", rolled_back_key),
                )
            retry_connection.rollback()
            raise pymysql.err.OperationalError(
                2013, "simulated connection loss before COMMIT was applied"
            )
        except pymysql.err.OperationalError as exc:
            assert "before COMMIT was applied" in str(exc)
        finally:
            retry_connection.close()

        retry_verify = _connect()
        try:
            retry_verify.autocommit(False)
            with retry_verify.cursor() as cursor:
                cursor.execute(
                    f"SELECT status FROM {table} WHERE event_key = %s",
                    (rolled_back_key,),
                )
                assert cursor.fetchone() == ("pending",)
                cursor.execute(
                    f"UPDATE {table} SET status = %s WHERE event_key = %s",
                    ("success", rolled_back_key),
                )
            retry_verify.commit()
            with retry_verify.cursor() as cursor:
                cursor.execute(
                    f"SELECT status, COUNT(*) OVER () FROM {table} WHERE event_key = %s",
                    (rolled_back_key,),
                )
                assert cursor.fetchone() == ("success", 1)
        finally:
            retry_verify.close()
    finally:
        cleanup = _connect()
        try:
            with cleanup.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
        finally:
            cleanup.close()


def _run_sql_file_with_ddl_interruption(cursor, relative_path: str, ddl_boundary: int) -> None:
    """在指定 DDL 执行完成后模拟进程退出；DDL 本身已提交，后续语句不再执行。"""
    sql = Path(relative_path).read_text(encoding="utf-8")
    # 故障注入必须使用与正常迁移相同的语句边界解析器。
    statements = split_mysql_statements(sql)
    ddl_count = 0
    for statement in statements:
        cursor.execute(statement)
        is_ddl_boundary = (
            statement.upper().startswith("ALTER TABLE ")
            or statement.upper() == "EXECUTE MIGRATION_STMT"
        )
        if is_ddl_boundary:
            ddl_count += 1
            if ddl_count == ddl_boundary:
                raise InterruptedError(
                    f"injected process exit after DDL boundary {ddl_boundary}"
                )
    raise AssertionError(
        f"DDL boundary {ddl_boundary} was not reached in {relative_path}; "
        f"observed {ddl_count} DDL boundaries"
    )


@pytest.mark.parametrize(
    ("migration_path", "ddl_boundary"),
    [
        ("sql/migrations/20261110_third_party_report_event_idempotency.sql", boundary)
        for boundary in range(1, 5)
    ] + [
        ("sql/migrations/20261111_third_party_report_outbox.sql", boundary)
        for boundary in range(1, 8)
    ] + [
        ("sql/migrations/20261112_third_party_report_pii_retention.sql", boundary)
        for boundary in range(1, 5)
    ],
)
def test_incremental_migrations_resume_after_each_ddl_boundary(migration_path, ddl_boundary):
    """逐个 DDL 边界模拟进程退出，随后重跑迁移并核验最终结构。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")

            if migration_path.endswith("event_idempotency.sql"):
                cursor.execute(
                    "CREATE TABLE third_party_report_logs ("
                    "id INT NOT NULL AUTO_INCREMENT, source VARCHAR(50) NOT NULL, "
                    "adsid VARCHAR(500) NOT NULL, event VARCHAR(50) NOT NULL, "
                    "conversion_id VARCHAR(255) NULL, PRIMARY KEY (id), "
                    "UNIQUE KEY unique_source_adsid (source, adsid)) "
                    "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
                )
                cursor.execute(
                    "INSERT INTO third_party_report_logs "
                    "(source, adsid, event, conversion_id) VALUES ('ci', 'ad-1', 'Purchase', 'conv-1')"
                )
            elif migration_path.endswith("outbox.sql"):
                cursor.execute(
                    "CREATE TABLE third_party_report_logs ("
                    "id INT NOT NULL AUTO_INCREMENT, amount DECIMAL(12,2) NULL, "
                    "status VARCHAR(20) NOT NULL DEFAULT 'pending', "
                    "report_start_time DATETIME NULL, PRIMARY KEY (id)) "
                    "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
                )
            else:
                cursor.execute(
                    "CREATE TABLE third_party_report_logs ("
                    "id INT NOT NULL AUTO_INCREMENT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                    "completed_at DATETIME NULL, PRIMARY KEY (id)) "
                    "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
                )
                cursor.execute(
                    "CREATE TABLE postback_forward_logs ("
                    "id INT NOT NULL AUTO_INCREMENT, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                    "completed_at DATETIME NULL, PRIMARY KEY (id)) "
                    "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
                )

            with pytest.raises(InterruptedError, match="injected process exit"):
                _run_sql_file_with_ddl_interruption(cursor, migration_path, ddl_boundary)

            # 新连接模拟进程重启，避免依赖旧连接的 session 状态或预处理语句。
        connection.close()
        connection = _connect()
        with connection.cursor() as cursor:
            _run_sql_file(cursor, migration_path)
            _run_sql_file(cursor, migration_path)

            if migration_path.endswith("event_idempotency.sql"):
                metadata = _column_metadata(cursor, "third_party_report_logs", "event_key")
                assert metadata is not None and metadata[1].lower() == "varchar(64)"
                assert metadata[2] == "NO"
                assert _index_columns(cursor, "third_party_report_logs", "unique_event_key") == ["event_key"]
                cursor.execute("SHOW INDEX FROM third_party_report_logs")
                assert "unique_source_adsid" not in {row[2] for row in cursor.fetchall()}
                cursor.execute("SELECT COUNT(*) FROM third_party_report_logs WHERE event_key IS NULL")
                assert cursor.fetchone()[0] == 0
            elif migration_path.endswith("outbox.sql"):
                assert _index_columns(
                    cursor, "third_party_report_logs", "idx_third_party_outbox_due"
                ) == ["outbox_enqueued", "status", "next_retry_time", "report_start_time", "id"]
                for column in (
                    "outbox_enqueued", "short_link_id", "cloak_name",
                    "short_code", "click_time", "next_retry_time",
                ):
                    assert _column_metadata(cursor, "third_party_report_logs", column) is not None
            else:
                for table_name, index_name in (
                    ("third_party_report_logs", "idx_third_party_pii_retention"),
                    ("postback_forward_logs", "idx_forward_log_pii_retention"),
                ):
                    metadata = _column_metadata(cursor, table_name, "pii_scrubbed_at")
                    assert metadata is not None and metadata[1].lower() == "datetime"
                    assert metadata[2] == "YES"
                    assert _index_columns(cursor, table_name, index_name) == [
                        "pii_scrubbed_at", "created_at", "id"
                    ]
    finally:
        if connection.open:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
                cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_pii_migration_rejects_descending_same_name_retention_index():
    """同名降序索引不能冒充 PII 清理任务要求的升序扫描索引。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, "
                "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "completed_at DATETIME NULL, pii_scrubbed_at DATETIME NULL, "
                "PRIMARY KEY (id), "
                "KEY idx_third_party_pii_retention "
                "(pii_scrubbed_at DESC, created_at, id)) "
                "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "CREATE TABLE postback_forward_logs ("
                "id INT NOT NULL AUTO_INCREMENT, "
                "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "completed_at DATETIME NULL, PRIMARY KEY (id)) "
                "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )

            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261112_third_party_report_pii_retention.sql",
                )
            assert migration_error.value.args[0] == 1061

            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            rows = [
                row for row in cursor.fetchall()
                if row[2] == "idx_third_party_pii_retention"
            ]
            assert len(rows) == 3
            assert all(row[1] == 1 for row in rows)
            assert [row[4] for row in sorted(rows, key=lambda row: row[3])] == [
                "pii_scrubbed_at", "created_at", "id"
            ]
            assert [row[5] for row in sorted(rows, key=lambda row: row[3])] == [
                "D", "A", "A"
            ]
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


@pytest.mark.parametrize(
    "wrong_table",
    ["third_party_report_logs", "postback_forward_logs"],
)
def test_pii_migration_rejects_automatic_default_on_retention_marker(wrong_table):
    """PII 清理标记不能带 CURRENT_TIMESTAMP 默认值，避免新记录被误标为已清理。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")

            third_party_marker = (
                "DATETIME NULL DEFAULT CURRENT_TIMESTAMP"
                if wrong_table == "third_party_report_logs"
                else "DATETIME NULL"
            )
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, "
                "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "completed_at DATETIME NULL, "
                f"pii_scrubbed_at {third_party_marker}, "
                "PRIMARY KEY (id), "
                "KEY idx_third_party_pii_retention "
                "(pii_scrubbed_at, created_at, id)) "
                "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )

            forward_marker = (
                "DATETIME NULL DEFAULT CURRENT_TIMESTAMP"
                if wrong_table == "postback_forward_logs"
                else "DATETIME NULL"
            )
            cursor.execute(
                "CREATE TABLE postback_forward_logs ("
                "id INT NOT NULL AUTO_INCREMENT, "
                "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "completed_at DATETIME NULL, "
                f"pii_scrubbed_at {forward_marker}, "
                "PRIMARY KEY (id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )

            with pytest.raises(pymysql.err.OperationalError) as migration_error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261112_third_party_report_pii_retention.sql",
                )
            assert migration_error.value.args[0] == 1060

            cursor.execute(
                "SELECT COLUMN_DEFAULT, EXTRA FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
                "AND COLUMN_NAME = 'pii_scrubbed_at'",
                (wrong_table,),
            )
            assert cursor.fetchone() == ("CURRENT_TIMESTAMP", "DEFAULT_GENERATED")
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_logs")
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_report_identity_scope_migration_keeps_all_legacy_rows_unresolved_and_is_rerunnable():
    """真实隔离 MySQL 验证新身份列、旧行默认 unresolved 与 migration 幂等。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                """
                CREATE TABLE third_party_report_logs (
                    id INT NOT NULL AUTO_INCREMENT,
                    event_key VARCHAR(64) NOT NULL,
                    outbox_enqueued TINYINT(1) NOT NULL DEFAULT 0,
                    status VARCHAR(20) NOT NULL,
                    next_retry_time DATETIME NULL,
                    report_start_time DATETIME NULL,
                    PRIMARY KEY (id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """
            )
            cursor.executemany(
                "INSERT INTO third_party_report_logs "
                "(event_key, outbox_enqueued, status) VALUES (%s, %s, %s)",
                [
                    ("legacy-direct-event-key", 0, "success"),
                    ("legacy-outbox-event-key", 1, "pending"),
                ],
            )

            migration = "sql/migrations/20261113_third_party_report_identity_scope.sql"
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            cursor.execute(
                "SELECT identity_scope, platform, destination_pixel_id "
                "FROM third_party_report_logs ORDER BY id"
            )
            rows = list(cursor.fetchall())
            assert rows == [
                ("legacy_unresolved", None, None),
                ("legacy_unresolved", None, None),
            ]

            assert _column_metadata(cursor, "third_party_report_logs", "platform")[1] == "varchar(100)"
            assert _column_metadata(cursor, "third_party_report_logs", "identity_scope")[1] == "varchar(32)"
            assert _column_metadata(cursor, "third_party_report_logs", "destination_pixel_id")[1] == "varchar(100)"
            assert _index_columns(
                cursor,
                "third_party_report_logs",
                "idx_third_party_scope_due",
            ) == [
                "identity_scope",
                "platform",
                "outbox_enqueued",
                "status",
                "next_retry_time",
                "report_start_time",
                "id",
            ]
            cursor.execute(
                "SELECT COUNT(*) FROM third_party_report_logs "
                "WHERE identity_scope <> 'legacy_unresolved' "
                "OR platform IS NOT NULL OR destination_pixel_id IS NOT NULL"
            )
            assert cursor.fetchone()[0] == 0
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_report_identity_lock_migration_creates_permanent_collision_checked_lock_table():
    """隔离 MySQL 验证身份锁表 DDL 可重跑且锁键为唯一主键。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_identity_locks")
            migration = "sql/migrations/20261113_third_party_report_identity_scope_locks.sql"
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            cursor.execute("SHOW COLUMNS FROM third_party_report_identity_locks")
            columns = {row[0]: row[1].lower() for row in cursor.fetchall()}
            assert columns["identity_key"] == "char(64)"
            assert columns["identity_fingerprint"] == "binary(64)"
            assert columns["created_at"] == "datetime"

            cursor.execute("SHOW INDEX FROM third_party_report_identity_locks")
            primary = [
                row[4]
                for row in cursor.fetchall()
                if row[2] == "PRIMARY"
            ]
            assert primary == ["identity_key"]

            identity_key = "a" * 64
            identity_value = "4:meta10:click-1238:Purchase7:conv-01".encode("utf-8")
            fingerprint = hashlib.sha512(identity_value).digest()
            cursor.execute(
                "INSERT INTO third_party_report_identity_locks "
                "(identity_key, identity_fingerprint) VALUES (%s, %s)",
                (identity_key, fingerprint),
            )
            cursor.execute(
                "SELECT identity_fingerprint FROM third_party_report_identity_locks "
                "WHERE identity_key = %s",
                (identity_key,),
            )
            assert cursor.fetchone()[0] == fingerprint

            # 同名但物理结构错误的表不能被 IF NOT EXISTS 静默接受。
            cursor.execute("DROP TABLE third_party_report_identity_locks")
            cursor.execute(
                "CREATE TABLE third_party_report_identity_locks ("
                "identity_key CHAR(64) NOT NULL PRIMARY KEY"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(cursor, migration)
            assert migration_error.value.args[0] == 1146
            cursor.execute("SHOW COLUMNS FROM third_party_report_identity_locks")
            assert [row[0] for row in cursor.fetchall()] == ["identity_key"]
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_identity_locks")
        connection.close()

def test_cap_reservation_schema_guard_accepts_innodb_single_id_primary_key():
    """Cap 账本物理结构正确时，独立版本化后置核验必须通过。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            _run_sql_file(cursor, "sql/migrations/20261111_cap_reservation_ledger.sql")
            _run_sql_file(cursor, "sql/migrations/20261113_cap_reservation_schema_guard.sql")
            cursor.execute(
                "SELECT ENGINE FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations'"
            )
            assert cursor.fetchone()[0] == "InnoDB"
            cursor.execute(
                "SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) "
                "FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations' "
                "AND INDEX_NAME = 'PRIMARY'"
            )
            assert cursor.fetchone()[0] == "id"
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()


def test_cap_reservation_schema_guard_rejects_myisam_table():
    """同名表即使使用 id 主键，只要不是 InnoDB 就必须失败关闭。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            # 使用最小 MyISAM 表，避免 MyISAM 的 1000-byte 索引上限干扰引擎校验本身。
            cursor.execute(
                "CREATE TABLE cap_reservations (id INT NOT NULL, PRIMARY KEY (id)) "
                "ENGINE=MyISAM DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(cursor, "sql/migrations/20261113_cap_reservation_schema_guard.sql")
            assert migration_error.value.args[0] == 1146
            cursor.execute(
                "SELECT ENGINE FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations'"
            )
            assert cursor.fetchone()[0] == "MyISAM"
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()


def test_cap_reservation_schema_guard_rejects_composite_primary_key():
    """主键唯一但列定义错误（id, offer_id）时不能通过物理结构核验。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            _run_sql_file(cursor, "sql/migrations/20261111_cap_reservation_ledger.sql")
            cursor.execute(
                "ALTER TABLE cap_reservations DROP PRIMARY KEY, "
                "ADD PRIMARY KEY (id, offer_id)"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(cursor, "sql/migrations/20261113_cap_reservation_schema_guard.sql")
            assert migration_error.value.args[0] == 1146
            cursor.execute(
                "SELECT GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) "
                "FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cap_reservations' "
                "AND INDEX_NAME = 'PRIMARY'"
            )
            assert cursor.fetchone()[0] == "id,offer_id"
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()

def test_cap_reservation_key_hex_migration_enforces_lowercase_sha256():
    """MySQL 必须拒绝非十六进制和大写 key，同时接受真实 SHA-256。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            _run_sql_file(cursor, "sql/migrations/20261111_cap_reservation_ledger.sql")
            _run_sql_file(cursor, "sql/migrations/20261113_cap_reservation_schema_guard.sql")
            _run_sql_file(cursor, "sql/migrations/20261113_cap_reservation_key_hex.sql")
            # 已有同名且定义正确的约束应通过后置核验，迁移可安全重复校验。
            _run_sql_file(cursor, "sql/migrations/20261113_cap_reservation_key_hex.sql")

            common = {
                "platform": "ci",
                "conversion_id": "synthetic-conversion",
                "event_name": "purchase",
                "offer_id": 77,
                "publisher_id": None,
                "cap_kind": "total",
                "business_date": None,
                "redis_counter_key": "counter:key",
                "redis_token_key": "counter:key:reservation",
                "redis_reserved": 0,
                "redis_token_cleaned": 0,
                "state": "PREPARED",
                "attempts": 0,
            }
            insert_sql = (
                "INSERT INTO cap_reservations "
                "(reservation_key, platform, conversion_id, event_name, offer_id, publisher_id, "
                "cap_kind, business_date, redis_counter_key, redis_token_key, redis_reserved, "
                "redis_token_cleaned, state, attempts) "
                "VALUES (%(reservation_key)s, %(platform)s, %(conversion_id)s, %(event_name)s, "
                "%(offer_id)s, %(publisher_id)s, %(cap_kind)s, %(business_date)s, "
                "%(redis_counter_key)s, %(redis_token_key)s, %(redis_reserved)s, "
                "%(redis_token_cleaned)s, %(state)s, %(attempts)s)"
            )
            valid_key = hashlib.sha256(b"synthetic-cap-reservation").hexdigest()
            cursor.execute(insert_sql, {**common, "reservation_key": valid_key})

            for invalid_key in ("g" * 64, "A" * 64, "a" * 63 + "G"):
                # MySQL 8.0 对 CHECK 约束违规返回 ER_CHECK_CONSTRAINT_VIOLATED (3819)，
                # PyMySQL 将该服务端错误映射为 OperationalError，而不是 IntegrityError。
                with pytest.raises(pymysql.err.OperationalError) as constraint_error:
                    cursor.execute(insert_sql, {**common, "reservation_key": invalid_key})
                assert constraint_error.value.args[0] == 3819
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()


def test_cap_reservation_key_hex_migration_rejects_wrong_named_constraint():
    """同名 CHECK 若定义不正确，迁移必须失败关闭而非跳过。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
            _run_sql_file(cursor, "sql/migrations/20261111_cap_reservation_ledger.sql")
            cursor.execute(
                "ALTER TABLE cap_reservations ADD CONSTRAINT chk_cap_reservation_key_hex "
                "CHECK (LENGTH(reservation_key) = 64)"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as migration_error:
                _run_sql_file(cursor, "sql/migrations/20261113_cap_reservation_key_hex.sql")
            assert migration_error.value.args[0] == 1146
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cap_reservations")
        connection.close()


def test_platform_binary_collation_migration_is_idempotent_and_preserves_identity_values():
    """真实 MySQL 验证旧 ai_ci 列升级、精确比较、索引保留及重复执行。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT, "
                "platform VARCHAR(100) CHARACTER SET utf8mb4 "
                "COLLATE utf8mb4_0900_ai_ci NULL DEFAULT NULL, "
                "PRIMARY KEY (id), KEY idx_platform_identity_probe (platform)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 "
                "COLLATE=utf8mb4_0900_ai_ci"
            )
            cursor.executemany(
                "INSERT INTO third_party_report_logs (platform) VALUES (%s)",
                [("meta",), ("cafe",)],
            )

            migration_path = (
                "sql/migrations/"
                "20261114_third_party_report_platform_binary_collation.sql"
            )
            _run_sql_file(cursor, migration_path)
            # PREPARE/EXECUTE 路径和迁移后核验必须可安全重复执行。
            _run_sql_file(cursor, migration_path)

            cursor.execute(
                "SELECT COLUMN_TYPE, IS_NULLABLE, CHARACTER_SET_NAME, COLLATION_NAME "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'third_party_report_logs' "
                "AND COLUMN_NAME = 'platform'"
            )
            assert cursor.fetchone() == (
                "varchar(100)", "YES", "utf8mb4", "utf8mb4_bin"
            )

            cursor.execute(
                "SELECT platform FROM third_party_report_logs ORDER BY id"
            )
            assert cursor.fetchall() == (("meta",), ("cafe",))

            cursor.execute(
                "SELECT COUNT(*) FROM third_party_report_logs WHERE platform = 'META'"
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT COUNT(*) FROM third_party_report_logs WHERE platform = 'café'"
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT COUNT(*) FROM third_party_report_logs WHERE platform = 'meta'"
            )
            assert cursor.fetchone()[0] == 1

            cursor.execute("SHOW INDEX FROM third_party_report_logs")
            indexes = cursor.fetchall()
            assert [row[4] for row in indexes if row[2] == "idx_platform_identity_probe"] == [
                "platform"
            ]
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_manual_retry_budget_migration_is_idempotent_and_preserves_existing_rows():
    """真实 MySQL 验证旧 Outbox 行默认计数为 0，迁移可重复执行。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id INT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "status VARCHAR(20) NOT NULL"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.executemany(
                "INSERT INTO third_party_report_logs (status) VALUES (%s)",
                [("failed",), ("success",)],
            )

            migration_path = (
                "sql/migrations/"
                "20261114_third_party_report_manual_retry_budget.sql"
            )
            _run_sql_file(cursor, migration_path)
            _run_sql_file(cursor, migration_path)

            cursor.execute(
                "SELECT COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'third_party_report_logs' "
                "AND COLUMN_NAME = 'manual_retry_count'"
            )
            assert cursor.fetchone() == ("int", "NO", "0")

            cursor.execute(
                "SELECT manual_retry_count FROM third_party_report_logs ORDER BY id"
            )
            assert cursor.fetchall() == ((0,), (0,))

            cursor.execute(
                "UPDATE third_party_report_logs "
                "SET manual_retry_count = manual_retry_count + 1 WHERE id = 1"
            )
            cursor.execute(
                "SELECT manual_retry_count FROM third_party_report_logs WHERE id = 1"
            )
            assert cursor.fetchone() == (1,)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()



def test_forward_queue_lease_migration_is_idempotent_and_preserves_legacy_rows():
    """真实 MySQL 验证旧队列保持无租约、迁移幂等及字段物理定义。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_queue")
            cursor.execute(
                "CREATE TABLE postback_forward_queue ("
                "id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "next_retry_time DATETIME NOT NULL, retry_count INT NOT NULL DEFAULT 0"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "INSERT INTO postback_forward_queue (next_retry_time) "
                "VALUES (UTC_TIMESTAMP())"
            )
            migration_path = "sql/migrations/20261116_postback_forward_queue_lease_fencing.sql"
            _run_sql_file(cursor, migration_path)
            _run_sql_file(cursor, migration_path)

            cursor.execute(
                "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, CHARACTER_SET_NAME, COLLATION_NAME "
                "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
                "AND TABLE_NAME='postback_forward_queue' "
                "AND COLUMN_NAME IN ('lease_token','lease_expires_at') ORDER BY COLUMN_NAME"
            )
            assert cursor.fetchall() == (
                ("lease_expires_at", "datetime(6)", "YES", None, None),
                ("lease_token", "char(32)", "YES", "ascii", "ascii_bin"),
            )
            cursor.execute(
                "SELECT lease_token, lease_expires_at FROM postback_forward_queue WHERE id=1"
            )
            assert cursor.fetchone() == (None, None)

            with pytest.raises(pymysql.err.OperationalError):
                cursor.execute(
                    "UPDATE postback_forward_queue SET lease_token='invalid', "
                    "lease_expires_at=UTC_TIMESTAMP(6) WHERE id=1"
                )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_queue")
        connection.close()


def test_forward_queue_expired_worker_cannot_mutate_after_takeover():
    """真实 MySQL 顺序模拟 A 租约过期、B 接管后，A 的续租/删除均被 fencing 拒绝。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_queue")
            cursor.execute(
                "CREATE TABLE postback_forward_queue ("
                "id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "next_retry_time DATETIME(6) NOT NULL, retry_count INT NOT NULL DEFAULT 0, "
                "lease_token CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL, "
                "lease_expires_at DATETIME(6) NULL, "
                "CONSTRAINT chk_forward_queue_lease_pair_v1 CHECK ("
                "(lease_token IS NULL AND lease_expires_at IS NULL) OR "
                "(lease_token IS NOT NULL AND CHAR_LENGTH(lease_token)=32 AND lease_expires_at IS NOT NULL))"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "INSERT INTO postback_forward_queue "
                "(next_retry_time, lease_token, lease_expires_at) "
                "VALUES (UTC_TIMESTAMP(6)-INTERVAL 10 SECOND, "
                "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', UTC_TIMESTAMP(6)+INTERVAL 300 SECOND)"
            )
            # A 先成功领取 300 秒租约；随后通过数据库时钟推进到过期状态。
            cursor.execute(
                "UPDATE postback_forward_queue SET lease_expires_at=UTC_TIMESTAMP(6)-INTERVAL 1 SECOND WHERE id=1"
            )
            # B 在数据库时钟确认 A 已过期后取得全新随机租约。
            cursor.execute(
                "UPDATE postback_forward_queue SET lease_token=%s, "
                "lease_expires_at=UTC_TIMESTAMP(6)+INTERVAL 300 SECOND "
                "WHERE id=1 AND next_retry_time<=UTC_TIMESTAMP(6) "
                "AND (lease_token IS NULL OR lease_expires_at<=UTC_TIMESTAMP(6))",
                ("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",),
            )
            assert cursor.rowcount == 1

            # A 的续租和终态删除都必须因为 token 不匹配而影响 0 行。
            cursor.execute(
                "UPDATE postback_forward_queue SET lease_expires_at=UTC_TIMESTAMP(6)+INTERVAL 300 SECOND "
                "WHERE id=1 AND lease_token=%s AND lease_expires_at>UTC_TIMESTAMP(6)",
                ("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",),
            )
            assert cursor.rowcount == 0
            cursor.execute(
                "DELETE FROM postback_forward_queue "
                "WHERE id=1 AND lease_token=%s AND lease_expires_at>UTC_TIMESTAMP(6)",
                ("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",),
            )
            assert cursor.rowcount == 0
            cursor.execute(
                "UPDATE postback_forward_queue SET retry_count=retry_count+1, "
                "next_retry_time=UTC_TIMESTAMP(6)+INTERVAL 60 SECOND "
                "WHERE id=1 AND lease_token=%s AND lease_expires_at>UTC_TIMESTAMP(6)",
                ("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",),
            )
            assert cursor.rowcount == 0

            # B 仍可完成自己的任务；next_retry_time 在领取期间保持原业务时间。
            cursor.execute(
                "SELECT lease_token, next_retry_time <= UTC_TIMESTAMP(6) "
                "FROM postback_forward_queue WHERE id=1"
            )
            assert cursor.fetchone() == ("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", 1)
            cursor.execute(
                "DELETE FROM postback_forward_queue "
                "WHERE id=1 AND lease_token=%s AND lease_expires_at>UTC_TIMESTAMP(6)",
                ("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",),
            )
            assert cursor.rowcount == 1
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_queue")
        connection.close()


def test_forward_queue_lease_migration_rejects_wrong_same_name_check_constraint():
    """同名但语义更宽松的 CHECK 不得被误认为正确迁移结构。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_queue")
            cursor.execute(
                "CREATE TABLE postback_forward_queue ("
                "id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "next_retry_time DATETIME(6) NOT NULL, retry_count INT NOT NULL DEFAULT 0, "
                "lease_token CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL, "
                "lease_expires_at DATETIME(6) NULL, "
                "CONSTRAINT chk_forward_queue_lease_pair_v1 CHECK "
                "(lease_token IS NULL OR lease_expires_at IS NULL)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261116_postback_forward_queue_lease_fencing.sql",
                )
            assert error.value.args[0] == 1146
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS postback_forward_queue")
        connection.close()


def test_report_random_lease_migration_rejects_not_enforced_check_constraint():
    """同名且表达式正确但 NOT ENFORCED 的 CHECK 仍必须阻断迁移。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
            cursor.execute(
                "CREATE TABLE third_party_report_logs ("
                "id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "report_start_time DATETIME NULL, "
                "lease_token CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL, "
                "CONSTRAINT chk_third_party_report_lease_token_v1 CHECK "
                "(lease_token IS NULL OR "
                "(lease_token REGEXP '^[0-9a-f]{32}$' AND report_start_time IS NOT NULL)) "
                "NOT ENFORCED"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            with pytest.raises(pymysql.err.ProgrammingError) as error:
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261116_third_party_report_random_lease_token.sql",
                )
            assert error.value.args[0] == 1146
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS third_party_report_logs")
        connection.close()


def test_password_hash_column_migration_widens_existing_users_without_data_loss():
    """真实 MySQL 验证旧 VARCHAR(100) 用户表可安全扩展至正式基线的 191。"""
    database = f"platform_ci_password_{secrets.token_hex(5)}"
    root = pymysql.connect(
        host=HOST,
        port=int(os.getenv("MYSQL_INTEGRATION_PORT", "3306")),
        user=os.getenv("MYSQL_INTEGRATION_USER", "root"),
        password=os.getenv("MYSQL_INTEGRATION_PASSWORD", ""),
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
        read_timeout=10,
        write_timeout=10,
    )
    target = None
    try:
        with root.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE `{database}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
        target = pymysql.connect(
            host=HOST,
            port=int(os.getenv("MYSQL_INTEGRATION_PORT", "3306")),
            user=os.getenv("MYSQL_INTEGRATION_USER", "root"),
            password=os.getenv("MYSQL_INTEGRATION_PASSWORD", ""),
            database=database,
            charset="utf8mb4",
            autocommit=True,
            connect_timeout=5,
            read_timeout=10,
            write_timeout=10,
        )
        existing_hash = "$2b$12$synthetic-existing-password-hash-preserved"
        with target.cursor() as cursor:
            cursor.execute(
                "CREATE TABLE users ("
                "id INT NOT NULL PRIMARY KEY, "
                "hashed_password VARCHAR(100) NOT NULL COMMENT '用户Hash密码'"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
            )
            cursor.execute(
                "INSERT INTO users (id, hashed_password) VALUES (1, %s)",
                (existing_hash,),
            )
            _run_sql_file(
                cursor,
                "sql/migrations/20261119_users_password_hash_length.sql",
            )
            cursor.execute("SHOW COLUMNS FROM users LIKE 'hashed_password'")
            column = cursor.fetchone()
            assert column[1].upper() == "VARCHAR(191)"
            cursor.execute("SELECT hashed_password FROM users WHERE id = 1")
            assert cursor.fetchone()[0] == existing_hash
    finally:
        if target is not None:
            target.close()
        with root.cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `{database}`")
        root.close()



def test_ad_data_cache_generation_outbox_migration_is_idempotent_and_schema_complete():
    """真实 MySQL 验证两张表、唯一键、调度索引、检查约束及初始 Generation。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cache_invalidation_outbox")
            cursor.execute("DROP TABLE IF EXISTS cache_namespace_generations")

            migration = "sql/migrations/20261123_ad_data_cache_generation_outbox.sql"
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            cursor.execute(
                "SELECT TABLE_NAME, ENGINE, TABLE_COLLATION "
                "FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME IN ('cache_namespace_generations', 'cache_invalidation_outbox')"
            )
            tables = {row[0]: row[1:] for row in cursor.fetchall()}
            assert tables == {
                "cache_namespace_generations": ("InnoDB", "utf8mb4_unicode_ci"),
                "cache_invalidation_outbox": ("InnoDB", "utf8mb4_unicode_ci"),
            }

            cursor.execute(
                "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'cache_namespace_generations'"
            )
            generation_columns = {row[0]: row[1:] for row in cursor.fetchall()}
            assert generation_columns["namespace"] == ("varchar(64)", "NO")
            assert generation_columns["generation"] == ("bigint", "NO")
            assert generation_columns["updated_at"] == ("datetime", "NO")

            cursor.execute(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'cache_invalidation_outbox'"
            )
            outbox_columns = {row[0] for row in cursor.fetchall()}
            assert outbox_columns == {
                "id", "event_key", "namespace", "generation", "status",
                "attempt_count", "max_attempts", "next_retry_time", "locked_by",
                "lease_token", "lease_until", "last_error_type", "created_at", "completed_at",
            }

            cursor.execute(
                "SELECT INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME "
                "FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cache_invalidation_outbox'"
            )
            indexes = {}
            for index_name, non_unique, sequence, column_name in cursor.fetchall():
                indexes.setdefault(index_name, {"non_unique": non_unique, "columns": []})
                indexes[index_name]["columns"].append((sequence, column_name))
            assert [name for _, name in sorted(indexes["uq_cache_invalidation_event_key"]["columns"])] == ["event_key"]
            assert indexes["uq_cache_invalidation_event_key"]["non_unique"] == 0
            assert [name for _, name in sorted(indexes["idx_cache_invalidation_due"]["columns"])] == [
                "status", "next_retry_time", "lease_until", "id"
            ]
            assert [name for _, name in sorted(indexes["idx_cache_invalidation_namespace_generation"]["columns"])] == [
                "namespace", "generation"
            ]

            cursor.execute(
                "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA = DATABASE() "
                "AND TABLE_NAME IN ('cache_namespace_generations', 'cache_invalidation_outbox') "
                "AND CONSTRAINT_TYPE = 'CHECK'"
            )
            checks = {row[0] for row in cursor.fetchall()}
            assert checks == {
                "chk_cache_namespace_generation_positive",
                "chk_cache_invalidation_status",
                "chk_cache_invalidation_counters",
            }

            cursor.execute(
                "SELECT namespace, generation FROM cache_namespace_generations"
            )
            assert cursor.fetchall() == (("ad_data", 1),)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cache_invalidation_outbox")
            cursor.execute("DROP TABLE IF EXISTS cache_namespace_generations")
        connection.close()


def test_ad_data_cache_generation_migration_rejects_wrong_existing_table_shape():
    """同名但字段错误的 Generation 表必须阻断迁移，不能静默接受。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cache_invalidation_outbox")
            cursor.execute("DROP TABLE IF EXISTS cache_namespace_generations")
            cursor.execute(
                "CREATE TABLE cache_namespace_generations ("
                "namespace VARCHAR(32) NOT NULL PRIMARY KEY"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            )
            with pytest.raises(pymysql.err.OperationalError):
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261123_ad_data_cache_generation_outbox.sql",
                )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cache_invalidation_outbox")
            cursor.execute("DROP TABLE IF EXISTS cache_namespace_generations")
        connection.close()


def test_ad_data_cache_generation_migration_rejects_wrong_existing_outbox_table():
    """同名但缺少必要字段/索引的 Outbox 表必须 fail closed。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cache_invalidation_outbox")
            cursor.execute("DROP TABLE IF EXISTS cache_namespace_generations")
            cursor.execute(
                "CREATE TABLE cache_namespace_generations ("
                "namespace VARCHAR(64) NOT NULL PRIMARY KEY, "
                "generation BIGINT NOT NULL DEFAULT 1, "
                "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                "ON UPDATE CURRENT_TIMESTAMP, "
                "CONSTRAINT chk_cache_namespace_generation_positive CHECK (generation > 0)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            )
            cursor.execute(
                "INSERT INTO cache_namespace_generations (namespace, generation) VALUES ('ad_data', 1)"
            )
            cursor.execute(
                "CREATE TABLE cache_invalidation_outbox ("
                "id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            )
            with pytest.raises(pymysql.err.ProgrammingError):
                _run_sql_file(
                    cursor,
                    "sql/migrations/20261123_ad_data_cache_generation_outbox.sql",
                )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cache_invalidation_outbox")
            cursor.execute("DROP TABLE IF EXISTS cache_namespace_generations")
        connection.close()



@pytest.mark.asyncio
async def test_mysql_cache_generation_updates_are_serialized_and_outbox_is_transactional():
    """真实 MySQL 并发递增不得丢版本；回滚必须同时撤销 Generation 与 Outbox。"""
    from urllib.parse import quote_plus

    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models.models import CacheInvalidationOutbox, CacheNamespaceGeneration
    from app.services.cache_invalidation_outbox import advance_cache_generation

    connection = _connect()
    engine = None
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cache_invalidation_outbox")
            cursor.execute("DROP TABLE IF EXISTS cache_namespace_generations")
            _run_sql_file(
                cursor,
                "sql/migrations/20261123_ad_data_cache_generation_outbox.sql",
            )

        password = quote_plus(os.getenv("MYSQL_INTEGRATION_PASSWORD", ""))
        user = quote_plus(os.getenv("MYSQL_INTEGRATION_USER", "root"))
        engine = create_async_engine(
            f"mysql+aiomysql://{user}:{password}@{HOST}:"
            f"{int(os.getenv('MYSQL_INTEGRATION_PORT', '3306'))}/{DATABASE}?charset=utf8mb4",
            pool_pre_ping=True,
            pool_size=10,
            max_overflow=0,
        )
        session_factory = async_sessionmaker(
            bind=engine,
            expire_on_commit=False,
            autoflush=False,
        )

        async def bump_generation():
            async with session_factory() as session:
                generation = await advance_cache_generation(session)
                await session.commit()
                return generation

        generations = await asyncio.gather(*(bump_generation() for _ in range(8)))
        assert sorted(generations) == list(range(2, 10))

        async with session_factory() as session:
            current_generation = await session.scalar(
                select(CacheNamespaceGeneration.generation).where(
                    CacheNamespaceGeneration.namespace == "ad_data"
                )
            )
            outbox_count = await session.scalar(
                select(func.count(CacheInvalidationOutbox.id))
            )
            event_generations = (
                await session.scalars(
                    select(CacheInvalidationOutbox.generation).order_by(
                        CacheInvalidationOutbox.generation
                    )
                )
            ).all()
            assert current_generation == 9
            assert outbox_count == 8
            assert event_generations == list(range(2, 10))

        async with session_factory() as session:
            rolled_back_generation = await advance_cache_generation(session)
            assert rolled_back_generation == 10
            await session.rollback()

        async with session_factory() as session:
            current_generation = await session.scalar(
                select(CacheNamespaceGeneration.generation).where(
                    CacheNamespaceGeneration.namespace == "ad_data"
                )
            )
            outbox_count = await session.scalar(
                select(func.count(CacheInvalidationOutbox.id))
            )
            assert current_generation == 9
            assert outbox_count == 8
    finally:
        if engine is not None:
            await engine.dispose()
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cache_invalidation_outbox")
            cursor.execute("DROP TABLE IF EXISTS cache_namespace_generations")
        connection.close()


def test_conversion_deduction_log_conversion_fk_migration_is_idempotent_and_preserves_log():
    """升级 BIGINT 子字段后建立 FK；重复执行安全，删除转化只清空关联 ID。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS conversion_deduction_logs")
            cursor.execute("DROP TABLE IF EXISTS postback_conversions")
            cursor.execute(
                "CREATE TABLE postback_conversions ("
                "id INT NOT NULL AUTO_INCREMENT, PRIMARY KEY (id)"
                ") ENGINE=InnoDB"
            )
            cursor.execute(
                "CREATE TABLE conversion_deduction_logs ("
                "id BIGINT NOT NULL AUTO_INCREMENT, "
                "conversion_id BIGINT NULL, "
                "original_amount DECIMAL(12,4) NOT NULL, "
                "deducted_amount DECIMAL(12,4) NULL DEFAULT 0.00, "
                "final_amount DECIMAL(12,4) NOT NULL, "
                "PRIMARY KEY (id), KEY idx_conversion_id (conversion_id)"
                ") ENGINE=InnoDB"
            )
            cursor.execute("INSERT INTO postback_conversions VALUES ()")
            cursor.execute(
                "INSERT INTO conversion_deduction_logs "
                "(conversion_id, original_amount, deducted_amount, final_amount) "
                "VALUES (1, 1.2345, 0.1234, 1.1111)"
            )

            migration = (
                "sql/migrations/"
                "20261127_conversion_deduction_log_conversion_fk.sql"
            )
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            cursor.execute(
                "SHOW COLUMNS FROM conversion_deduction_logs LIKE 'conversion_id'"
            )
            column = cursor.fetchone()
            assert column is not None
            assert column[1].lower() == "int"
            assert column[2] == "YES"
            cursor.execute("SHOW COLUMNS FROM conversion_deduction_logs LIKE 'id'")
            log_id_column = cursor.fetchone()
            assert log_id_column is not None
            assert log_id_column[1].lower() == "int"
            assert log_id_column[2] == "NO"
            assert "auto_increment" in log_id_column[5].lower()
            for amount_column in ("original_amount", "deducted_amount", "final_amount"):
                cursor.execute(
                    f"SELECT DATA_TYPE, NUMERIC_PRECISION, NUMERIC_SCALE "
                    f"FROM information_schema.COLUMNS "
                    f"WHERE TABLE_SCHEMA = DATABASE() "
                    f"AND TABLE_NAME = 'conversion_deduction_logs' "
                    f"AND COLUMN_NAME = %s",
                    (amount_column,),
                )
                assert cursor.fetchone() == ("decimal", 24, 6)
            cursor.execute(
                "SELECT original_amount, deducted_amount, final_amount "
                "FROM conversion_deduction_logs WHERE id = 1"
            )
            assert cursor.fetchone() == (
                decimal.Decimal("1.234500"),
                decimal.Decimal("0.123400"),
                decimal.Decimal("1.111100"),
            )

            cursor.execute(
                "SELECT DELETE_RULE, UPDATE_RULE "
                "FROM information_schema.REFERENTIAL_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'conversion_deduction_logs' "
                "AND CONSTRAINT_NAME = 'fk_cdl_postback_conversion'"
            )
            assert cursor.fetchone() == ("SET NULL", "RESTRICT")

            cursor.execute("DELETE FROM postback_conversions WHERE id = 1")
            cursor.execute(
                "SELECT conversion_id FROM conversion_deduction_logs WHERE id = 1"
            )
            assert cursor.fetchone() == (None,)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS conversion_deduction_logs")
            cursor.execute("DROP TABLE IF EXISTS postback_conversions")
        connection.close()


def test_conversion_deduction_log_conversion_fk_migration_rejects_orphans_before_alter():
    """孤儿引用存在时拒绝迁移，不能先收窄字段或丢弃扣减日志。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS conversion_deduction_logs")
            cursor.execute("DROP TABLE IF EXISTS postback_conversions")
            cursor.execute(
                "CREATE TABLE postback_conversions ("
                "id INT NOT NULL AUTO_INCREMENT, PRIMARY KEY (id)"
                ") ENGINE=InnoDB"
            )
            cursor.execute(
                "CREATE TABLE conversion_deduction_logs ("
                "id BIGINT NOT NULL AUTO_INCREMENT, "
                "conversion_id BIGINT NULL, PRIMARY KEY (id)"
                ") ENGINE=InnoDB"
            )
            cursor.execute(
                "INSERT INTO conversion_deduction_logs (conversion_id) VALUES (987654)"
            )

            with pytest.raises(pymysql.MySQLError):
                _run_sql_file(
                    cursor,
                    "sql/migrations/"
                    "20261127_conversion_deduction_log_conversion_fk.sql",
                )

            cursor.execute(
                "SHOW COLUMNS FROM conversion_deduction_logs LIKE 'conversion_id'"
            )
            column = cursor.fetchone()
            assert column is not None
            assert column[1].lower() == "bigint"
            cursor.execute("SHOW COLUMNS FROM conversion_deduction_logs LIKE 'id'")
            log_id_column = cursor.fetchone()
            assert log_id_column is not None
            assert log_id_column[1].lower() == "bigint"
            cursor.execute(
                "SELECT conversion_id FROM conversion_deduction_logs WHERE id = 1"
            )
            assert cursor.fetchone() == (987654,)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS conversion_deduction_logs")
            cursor.execute("DROP TABLE IF EXISTS postback_conversions")
        connection.close()

def test_postback_payout_decimal_precision_migration_is_idempotent_and_preserves_values():
    """Postback 金额精度迁移覆盖四张表，重复执行不改写既有金额。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE TEMPORARY TABLE postback_conversions ("
                "event_value DECIMAL(12,4) NULL, "
                "original_payout DECIMAL(12,4) NULL, "
                "payout DECIMAL(12,4) NULL) ENGINE=InnoDB"
            )
            cursor.execute(
                "CREATE TEMPORARY TABLE pending_postback_conversions ("
                "event_value DECIMAL(12,4) NULL, "
                "original_payout DECIMAL(12,4) NULL, "
                "payout DECIMAL(12,4) NULL) ENGINE=InnoDB"
            )
            cursor.execute(
                "CREATE TEMPORARY TABLE cloak_configs ("
                "report_value DECIMAL(12,4) NULL, "
                "load_report_value DECIMAL(12,4) NULL, "
                "postback_report_value DECIMAL(12,4) NULL) ENGINE=InnoDB"
            )
            cursor.execute(
                "CREATE TEMPORARY TABLE third_party_report_logs ("
                "amount DECIMAL(12,4) NULL) ENGINE=InnoDB"
            )
            cursor.execute(
                "INSERT INTO postback_conversions VALUES (1.2345, 2.3456, 3.4567)"
            )
            cursor.execute(
                "INSERT INTO pending_postback_conversions VALUES (4.5678, 5.6789, 6.7891)"
            )
            cursor.execute(
                "INSERT INTO cloak_configs VALUES (7.8912, 8.9123, 9.1234)"
            )
            cursor.execute("INSERT INTO third_party_report_logs VALUES (1.9876)")

            migration = "sql/migrations/20261129_postback_payout_decimal_precision.sql"
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            expected = {
                "postback_conversions": ("event_value", "original_payout", "payout"),
                "pending_postback_conversions": ("event_value", "original_payout", "payout"),
                "cloak_configs": ("report_value", "load_report_value", "postback_report_value"),
                "third_party_report_logs": ("amount",),
            }
            for table_name, column_names in expected.items():
                for column_name in column_names:
                    cursor.execute(
                        "SHOW COLUMNS FROM `" + table_name + "` LIKE %s",
                        (column_name,),
                    )
                    row = cursor.fetchone()
                    assert row is not None
                    assert row[1].lower() == "decimal(24,6)"

            cursor.execute(
                "SELECT event_value, original_payout, payout FROM postback_conversions"
            )
            assert tuple(decimal.Decimal(str(value)) for value in cursor.fetchone()) == (
                decimal.Decimal("1.2345"), decimal.Decimal("2.3456"), decimal.Decimal("3.4567")
            )
            cursor.execute(
                "SELECT event_value, original_payout, payout FROM pending_postback_conversions"
            )
            assert tuple(decimal.Decimal(str(value)) for value in cursor.fetchone()) == (
                decimal.Decimal("4.5678"), decimal.Decimal("5.6789"), decimal.Decimal("6.7891")
            )
            cursor.execute(
                "SELECT report_value, load_report_value, postback_report_value "
                "FROM cloak_configs"
            )
            assert tuple(decimal.Decimal(str(value)) for value in cursor.fetchone()) == (
                decimal.Decimal("7.8912"), decimal.Decimal("8.9123"), decimal.Decimal("9.1234")
            )
            cursor.execute("SELECT amount FROM third_party_report_logs")
            assert decimal.Decimal(str(cursor.fetchone()[0])) == decimal.Decimal("1.9876")
    finally:
        connection.close()

def test_offer_currency_migration_marks_existing_rows_unknown_and_new_rows_usd_fallback():
    """同一迁移先标记存量未知；迁移后的新 Offer 继续使用 USD 兜底。"""
    connection = _connect()
    schema_name = f"platform_ci_offer_currency_{secrets.token_hex(6)}"
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE `{schema_name}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
            cursor.execute(f"USE `{schema_name}`")
            cursor.execute(
                "CREATE TABLE offers ("
                "id INT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "payout DECIMAL(24,6) NULL, "
                "affiliate_payout DECIMAL(24,6) NULL) ENGINE=InnoDB"
            )
            cursor.execute(
                "INSERT INTO offers (payout, affiliate_payout) "
                "VALUES (12.345678, 9.876543)"
            )
            cursor.execute(
                "INSERT INTO offers (payout, affiliate_payout) "
                "VALUES (98.765432, 87.654321)"
            )

            _run_sql_file(cursor, "sql/migrations/20261127_offer_payout_currency.sql")

            cursor.execute(
                "SELECT payout, affiliate_payout, payout_currency, payout_currency_source "
                "FROM offers ORDER BY id"
            )
            rows = cursor.fetchall()
            assert tuple(str(value) for value in rows[0]) == (
                "12.345678", "9.876543", "USD", "legacy_unknown"
            )
            assert tuple(str(value) for value in rows[1]) == (
                "98.765432", "87.654321", "USD", "legacy_unknown"
            )

            cursor.execute(
                "INSERT INTO offers (payout, affiliate_payout) VALUES (1.234567, 0.987654)"
            )
            cursor.execute(
                "SELECT payout_currency, payout_currency_source "
                "FROM offers WHERE id = LAST_INSERT_ID()"
            )
            assert cursor.fetchone() == ("USD", "system_fallback_usd")
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"DROP DATABASE IF EXISTS `{schema_name}`")
        finally:
            connection.close()


def test_notification_summary_batch_migration_is_idempotent_and_creates_required_constraints():
    """真实执行批次迁移两次，确认 DDL 可重复且结构/索引/检查约束完整。"""
    connection = _connect()
    migration = "sql/migrations/20261130_notification_summary_batches.sql"
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS notification_summary_batches")
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)

            cursor.execute(
                "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE "
                "FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'notification_summary_batches'"
            )
            columns = {name: (data_type, nullable) for name, data_type, nullable in cursor.fetchall()}
            assert columns["batch_key"] == ("char", "NO")
            assert columns["payload_json"] == ("mediumtext", "NO")
            assert columns["client_id"] == ("int", "YES")
            assert columns["product_id"] == ("int", "YES")
            assert columns["status"] == ("varchar", "NO")

            cursor.execute(
                "SELECT INDEX_NAME, NON_UNIQUE FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'notification_summary_batches'"
            )
            indexes = {(name, non_unique) for name, non_unique in cursor.fetchall()}
            assert ("uq_notification_summary_batch_key", 0) in indexes
            assert ("idx_notification_summary_status_lease", 1) in indexes
            assert ("idx_notification_summary_client_created", 1) in indexes
            assert ("idx_notification_summary_product_created", 1) in indexes

            cursor.execute(
                "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'notification_summary_batches' "
                "AND CONSTRAINT_TYPE = 'CHECK'"
            )
            checks = {row[0] for row in cursor.fetchall()}
            assert checks == {
                "chk_notification_summary_frequency",
                "chk_notification_summary_status",
                "chk_notification_summary_lease_pair",
                "chk_notification_summary_sent_at",
            }

            cursor.execute(
                "SELECT ENGINE, TABLE_COLLATION FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'notification_summary_batches'"
            )
            assert cursor.fetchone() == ("InnoDB", "utf8mb4_0900_ai_ci")
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS notification_summary_batches")
        connection.close()


def test_cps_many_to_many_migration_preserves_pair_and_event_target_isolation():
    """CPS migration 在隔离 MySQL 上验证 M:N 配对、逐 Publisher 幂等和队列关联列。"""
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cps_forward_decisions")
            cursor.execute("DROP TABLE IF EXISTS cps_binding_configs")
            cursor.execute("DROP TABLE IF EXISTS postback_forward_queue")
            cursor.execute("DROP TABLE IF EXISTS advertisers")
            cursor.execute("DROP TABLE IF EXISTS publishers")
            cursor.execute(
                "CREATE TABLE advertisers (id INT NOT NULL PRIMARY KEY) ENGINE=InnoDB"
            )
            cursor.execute(
                "CREATE TABLE publishers (id INT NOT NULL PRIMARY KEY) ENGINE=InnoDB"
            )
            cursor.execute(
                "CREATE TABLE postback_forward_queue (id BIGINT NOT NULL PRIMARY KEY) ENGINE=InnoDB"
            )
            cursor.execute("INSERT INTO advertisers (id) VALUES (1), (2)")
            cursor.execute("INSERT INTO publishers (id) VALUES (11), (22)")

            _run_sql_file(cursor, "sql/migrations/20261201_cps_many_to_many_bindings.sql")

            cursor.execute(
                "INSERT INTO cps_binding_configs "
                "(advertiser_id, publisher_id, created_at, updated_at) "
                "VALUES (1, 11, NOW(6), NOW(6)), (1, 22, NOW(6), NOW(6)), "
                "(2, 11, NOW(6), NOW(6))"
            )
            cursor.execute("SELECT COUNT(*) FROM cps_binding_configs")
            assert cursor.fetchone()[0] == 3

            decision_sql = (
                "INSERT INTO cps_forward_decisions "
                "(platform, conversion_id, event_name, advertiser_id, publisher_id, "
                "idempotency_key, decision, forward_status, original_amount, deducted_amount, "
                "final_amount, currency, rule_snapshot) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'forward', 'pending', 10.000000, "
                "1.000000, 9.000000, 'USD', '{}')"
            )
            cursor.execute(decision_sql, ("net", "conv-1", "purchase", 1, 11, "a" * 64))
            cursor.execute(decision_sql, ("net", "conv-1", "purchase", 1, 22, "b" * 64))
            # 同一事件标识来自不同上游广告主时，仍可独立投递到同一 Publisher。
            cursor.execute(decision_sql, ("net", "conv-1", "purchase", 2, 11, "d" * 64))
            with pytest.raises(pymysql.err.IntegrityError) as duplicate:
                cursor.execute(
                    decision_sql, ("net", "conv-1", "purchase", 1, 11, "c" * 64)
                )
            assert duplicate.value.args[0] == 1062

            cursor.execute(
                "SHOW COLUMNS FROM postback_forward_queue LIKE 'cps_decision_id'"
            )
            assert cursor.fetchone() is not None
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cps_forward_decisions")
            cursor.execute("DROP TABLE IF EXISTS cps_binding_configs")
            cursor.execute("DROP TABLE IF EXISTS postback_forward_queue")
            cursor.execute("DROP TABLE IF EXISTS advertisers")
            cursor.execute("DROP TABLE IF EXISTS publishers")
        connection.close()



def test_cps_retry_outbox_fencing_migration_is_idempotent_and_enforces_lease_pair():
    """在隔离 MySQL 验证 fencing 迁移可重跑，且 CHECK 拒绝不完整租约。"""
    connection = _connect()
    migration = "sql/migrations/20261202_cps_zzzzz_retry_outbox_fencing.sql"
    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cps_forward_retry_outbox")
            cursor.execute(
                "CREATE TABLE cps_forward_retry_outbox ("
                "id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
                "attempt_id BIGINT NOT NULL, "
                "status VARCHAR(24) NOT NULL DEFAULT 'pending', "
                "available_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6), "
                "lease_token CHAR(32) NULL, "
                "lease_expires_at DATETIME(6) NULL, "
                "dispatch_count INT NOT NULL DEFAULT 0, "
                "created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6), "
                "updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) "
                "ON UPDATE CURRENT_TIMESTAMP(6), "
                "UNIQUE KEY uq_cps_retry_outbox_attempt (attempt_id)"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            )
            _run_sql_file(cursor, migration)
            _run_sql_file(cursor, migration)
            cursor.execute(
                "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT "
                "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'cps_forward_retry_outbox'"
            )
            columns = {name: (column_type, nullable, default) for name, column_type, nullable, default in cursor.fetchall()}
            assert columns["lease_owner"] == ("varchar(128)", "YES", None)
            assert columns["fencing_epoch"] == ("bigint unsigned", "NO", "0")
            assert columns["heartbeat_at"] == ("datetime(6)", "YES", None)
            assert columns["dispatch_deadline_at"] == ("datetime(6)", "YES", None)
            cursor.execute(
                "SELECT ENFORCED FROM information_schema.TABLE_CONSTRAINTS "
                "WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'cps_forward_retry_outbox' "
                "AND CONSTRAINT_NAME = 'chk_cps_retry_outbox_fencing_lease_v1'"
            )
            assert cursor.fetchone() == ("YES",)
            cursor.execute(
                "INSERT INTO cps_forward_retry_outbox (attempt_id, status) VALUES (1, 'pending')"
            )
            with pytest.raises(pymysql.MySQLError):
                cursor.execute(
                    "INSERT INTO cps_forward_retry_outbox (attempt_id, status, lease_token) "
                    "VALUES (2, 'processing', %s)", ("a" * 32,)
                )
            cursor.execute(
                "INSERT INTO cps_forward_retry_outbox "
                "(attempt_id, status, lease_token, lease_owner, fencing_epoch, lease_expires_at, heartbeat_at, dispatch_deadline_at) "
                "VALUES (3, 'processing', %s, 'worker-a', 1, NOW(6) + INTERVAL 30 SECOND, "
                "NOW(6), NOW(6) + INTERVAL 60 SECOND)", ("b" * 32,)
            )
            with pytest.raises(pymysql.MySQLError):
                cursor.execute(
                    "UPDATE cps_forward_retry_outbox SET status = 'failed' WHERE attempt_id = 3"
                )
            cursor.execute(
                "UPDATE cps_forward_retry_outbox SET status = 'failed', lease_token = NULL, "
                "lease_owner = NULL, lease_expires_at = NULL, heartbeat_at = NULL, "
                "dispatch_deadline_at = NULL WHERE attempt_id = 3"
            )
            cursor.execute(
                "SELECT status, fencing_epoch FROM cps_forward_retry_outbox WHERE attempt_id = 3"
            )
            assert cursor.fetchone() == ("failed", 1)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS cps_forward_retry_outbox")
        connection.close()


def test_mysql8_schema_inventory_reads_trigger_routine_and_event_hashes():
    """真实 MySQL 8 验证扩展 information_schema 查询与定义摘要可执行。"""
    from app.db.migrations.schema_inspector import _QUERIES

    connection = _connect()
    table = "_schema_inventory_probe"
    trigger = "_schema_inventory_probe_trg"
    routine = "_schema_inventory_probe_proc"
    event = "_schema_inventory_probe_evt"
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP EVENT IF EXISTS `{event}`")
            cursor.execute(f"DROP PROCEDURE IF EXISTS `{routine}`")
            cursor.execute(f"DROP TRIGGER IF EXISTS `{trigger}`")
            cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
            cursor.execute(
                f"CREATE TABLE `{table}` (id INT NOT NULL) ENGINE=InnoDB"
            )
            cursor.execute(
                f"CREATE TRIGGER `{trigger}` BEFORE INSERT ON `{table}` "
                "FOR EACH ROW SET NEW.id = NEW.id"
            )
            cursor.execute(
                f"CREATE PROCEDURE `{routine}`() SELECT 1"
            )
            cursor.execute(
                f"CREATE EVENT `{event}` ON SCHEDULE AT "
                "CURRENT_TIMESTAMP + INTERVAL 1 DAY DISABLE "
                f"DO INSERT INTO `{table}` (id) VALUES (1)"
            )

            expected = (
                ("triggers", "TRIGGER_NAME", trigger, "ACTION_STATEMENT_SHA256"),
                ("routines", "ROUTINE_NAME", routine, "ROUTINE_DEFINITION_SHA256"),
                ("events", "EVENT_NAME", event, "EVENT_DEFINITION_SHA256"),
            )
            for section, name_column, expected_name, hash_column in expected:
                cursor.execute(_QUERIES[section])
                names = [column[0] for column in cursor.description]
                rows = [dict(zip(names, row)) for row in cursor.fetchall()]
                match = next(row for row in rows if row[name_column] == expected_name)
                assert match[hash_column] is not None
                assert len(match[hash_column]) == 64
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f"DROP EVENT IF EXISTS `{event}`")
            cursor.execute(f"DROP PROCEDURE IF EXISTS `{routine}`")
            cursor.execute(f"DROP TRIGGER IF EXISTS `{trigger}`")
            cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
        connection.close()
