"""只读 MySQL schema inventory 与稳定指纹。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.migrations.runner import MigrationRunnerError
from app.db.migrations.ledger_audit import audit_ledger_rows


_QUERIES = {
    "tables": """
        SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_COLLATION,
               TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, CREATE_OPTIONS
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE()
        ORDER BY TABLE_NAME
    """,
    "columns": """
        SELECT TABLE_NAME, ORDINAL_POSITION, COLUMN_NAME, COLUMN_TYPE,
               IS_NULLABLE, COLUMN_DEFAULT, EXTRA, GENERATION_EXPRESSION,
               CHARACTER_SET_NAME, COLLATION_NAME
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
        ORDER BY TABLE_NAME, ORDINAL_POSITION
    """,
    "indexes": """
        SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX,
               COLUMN_NAME, COLLATION, SUB_PART, NULLABLE, INDEX_TYPE
        FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
        ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX
    """,
    "constraints": """
        SELECT tc.TABLE_NAME, tc.CONSTRAINT_NAME, tc.CONSTRAINT_TYPE,
               kcu.COLUMN_NAME, kcu.ORDINAL_POSITION,
               kcu.REFERENCED_TABLE_NAME, kcu.REFERENCED_COLUMN_NAME
        FROM information_schema.TABLE_CONSTRAINTS AS tc
        LEFT JOIN information_schema.KEY_COLUMN_USAGE AS kcu
          ON kcu.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA
         AND kcu.TABLE_NAME = tc.TABLE_NAME
         AND kcu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
        WHERE tc.CONSTRAINT_SCHEMA = DATABASE()
        ORDER BY tc.TABLE_NAME, tc.CONSTRAINT_NAME, kcu.ORDINAL_POSITION
    """,
    "checks": """
        SELECT tc.TABLE_NAME, tc.CONSTRAINT_NAME, cc.CHECK_CLAUSE
        FROM information_schema.TABLE_CONSTRAINTS AS tc
        JOIN information_schema.CHECK_CONSTRAINTS AS cc
          ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA
         AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
        WHERE tc.CONSTRAINT_SCHEMA = DATABASE()
          AND tc.CONSTRAINT_TYPE = 'CHECK'
        ORDER BY tc.TABLE_NAME, tc.CONSTRAINT_NAME
    """,
    "views": """
        SELECT TABLE_NAME,
               SHA2(VIEW_DEFINITION, 256) AS VIEW_DEFINITION_SHA256,
               CHECK_OPTION, IS_UPDATABLE, SECURITY_TYPE,
               CHARACTER_SET_CLIENT, COLLATION_CONNECTION
        FROM information_schema.VIEWS
        WHERE TABLE_SCHEMA = DATABASE()
        ORDER BY TABLE_NAME
    """,
    "triggers": """
        SELECT TRIGGER_NAME, EVENT_OBJECT_TABLE, ACTION_TIMING,
               EVENT_MANIPULATION, ACTION_ORDER, SQL_MODE,
               SHA2(ACTION_STATEMENT, 256) AS ACTION_STATEMENT_SHA256
        FROM information_schema.TRIGGERS
        WHERE TRIGGER_SCHEMA = DATABASE()
        ORDER BY EVENT_OBJECT_TABLE, TRIGGER_NAME
    """,
    "routines": """
        SELECT ROUTINE_NAME, ROUTINE_TYPE, DATA_TYPE, SQL_DATA_ACCESS,
               IS_DETERMINISTIC, SECURITY_TYPE, SQL_MODE,
               SHA2(ROUTINE_DEFINITION, 256) AS ROUTINE_DEFINITION_SHA256
        FROM information_schema.ROUTINES
        WHERE ROUTINE_SCHEMA = DATABASE()
        ORDER BY ROUTINE_TYPE, ROUTINE_NAME
    """,
    "events": """
        SELECT EVENT_NAME, SHA2(DEFINER, 256) AS DEFINER_SHA256, TIME_ZONE, EVENT_TYPE, EXECUTE_AT,
               INTERVAL_VALUE, INTERVAL_FIELD, STARTS, ENDS,
               STATUS, ON_COMPLETION, SQL_MODE,
               SHA2(EVENT_DEFINITION, 256) AS EVENT_DEFINITION_SHA256
        FROM information_schema.EVENTS
        WHERE EVENT_SCHEMA = DATABASE()
        ORDER BY EVENT_NAME
    """,
}


def _json_value(value: Any) -> Any:
    """将驱动返回值规范化为稳定 JSON 类型。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _view_definitions_complete(
    table_rows: list[dict[str, Any]],
    view_rows: list[dict[str, Any]],
) -> bool:
    """确保 TABLES 中可见的每个视图都有对应且非空的定义摘要。"""
    expected_view_count = sum(
        1 for row in table_rows if row.get("TABLE_TYPE") == "VIEW"
    )
    return len(view_rows) == expected_view_count and all(
        row.get("VIEW_DEFINITION_SHA256") is not None for row in view_rows
    )


def _hashed_definitions_complete(
    rows: list[dict[str, Any]],
    hash_field: str,
) -> bool:
    """拒绝把可见但无定义摘要的触发器/例程/事件当作完整指纹。"""
    return all(row.get(hash_field) is not None for row in rows)


def _redacted_account_identity(value: Any) -> str:
    """仅保留 MySQL 账号名；脱敏 CURRENT_USER() 中的来源主机部分。"""
    if not isinstance(value, str) or not value.strip():
        return "unknown"
    account = value.strip()
    username, separator, _host = account.partition("@")
    if not separator:
        return "redacted"
    return f"{username}@redacted" if username else "redacted"


def _redacted_endpoint(url) -> dict[str, Any]:
    """返回可关联但不可直接识别内网主机/Socket 路径的端点信息。"""
    socket_path = url.query.get("unix_socket")
    if isinstance(socket_path, (tuple, list)):
        socket_path = socket_path[0] if socket_path else None
    if socket_path:
        return {
            "host": "unix_socket",
            "host_fingerprint": None,
            "port": None,
        }

    host = (url.host or "").strip().casefold()
    return {
        "host": "redacted" if host else "unknown",
        "host_fingerprint": (
            hashlib.sha256(host.encode("utf-8")).hexdigest()[:16] if host else None
        ),
        "port": url.port,
    }


def schema_fingerprint(inventory: dict[str, list[dict[str, Any]]]) -> str:
    """对完整元数据计算稳定 SHA-256；不输出列默认值等潜在敏感内容。"""
    volatile_table_fields = {"TABLE_ROWS", "DATA_LENGTH", "INDEX_LENGTH"}
    canonical = {
        section: [
            {
                key: _json_value(value)
                for key, value in sorted(row.items())
                if not (section == "tables" and key in volatile_table_fields)
            }
            for row in rows
        ]
        for section, rows in sorted(inventory.items())
    }
    payload = json.dumps(
        canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


async def inspect_mysql_schema(database_url: str) -> dict[str, Any]:
    """以只读事务采集 schema 元数据；不创建对象、不读取业务行、不修改账本。"""
    url = make_url(database_url)
    if url.get_backend_name() != "mysql" or not url.database:
        raise MigrationRunnerError("schema inspect 只支持明确指定数据库名的 MySQL DSN")

    engine = create_async_engine(url, echo=False, pool_pre_ping=False)
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql("SET SESSION TRANSACTION READ ONLY")
            await connection.commit()
            async with connection.begin():
                identity = (
                    await connection.execute(
                        text(
                            "SELECT DATABASE() AS database_name, "
                            "@@version AS server_version, "
                            "@@character_set_database AS charset_name, "
                            "@@collation_database AS collation_name, "
                            "CURRENT_USER() AS account_identity"
                        )
                    )
                ).mappings().one()
                inventory: dict[str, list[dict[str, Any]]] = {}
                for section, statement in _QUERIES.items():
                    result = await connection.execute(text(statement))
                    inventory[section] = [
                        dict(row) for row in result.mappings().all()
                    ]
                ledger = await connection.scalar(
                    text(
                        "SELECT COUNT(*) FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA = DATABASE() "
                        "AND TABLE_NAME = 'platform_schema_migrations' "
                        "AND TABLE_TYPE = 'BASE TABLE'"
                    )
                )
                ledger_rows: list[dict[str, Any]] = []
                if ledger:
                    try:
                        result = await connection.execute(
                            text(
                                "SELECT revision, checksum, status, execution_order, "
                                "started_at, applied_at, error_type "
                                "FROM platform_schema_migrations ORDER BY execution_order"
                            )
                        )
                        ledger_rows = [dict(row) for row in result.mappings().all()]
                        ledger_audit = audit_ledger_rows(
                            ledger_rows,
                            ledger_present=True,
                        )
                    except SQLAlchemyError as exc:
                        ledger_audit = {
                            "state": "unreadable",
                            "blocked": True,
                            "applied_revision_count": None,
                            "pending_revision_count": None,
                            "pending_revisions": [],
                            "reason": f"ledger schema or read permission is incompatible ({type(exc).__name__})",
                        }
                else:
                    ledger_audit = audit_ledger_rows([], ledger_present=False)
                fingerprint = schema_fingerprint(inventory)
                table_rows = inventory["tables"]
                view_definitions_complete = _view_definitions_complete(
                    table_rows, inventory["views"]
                )
                extended_definition_hashes_complete = all(
                    _hashed_definitions_complete(inventory[section], hash_field)
                    for section, hash_field in (
                        ("triggers", "ACTION_STATEMENT_SHA256"),
                        ("routines", "ROUTINE_DEFINITION_SHA256"),
                        ("events", "EVENT_DEFINITION_SHA256"),
                    )
                )
                return {
                    "database": identity["database_name"],
                    "server_version": identity["server_version"],
                    "charset": identity["charset_name"],
                    "collation": identity["collation_name"],
                    "account": _redacted_account_identity(identity["account_identity"]),
                    "endpoint": _redacted_endpoint(url),
                    "view_definitions_complete": view_definitions_complete,
                    "table_count": sum(
                        1 for row in table_rows if row["TABLE_TYPE"] == "BASE TABLE"
                    ),
                    "view_count": sum(
                        1 for row in table_rows if row["TABLE_TYPE"] == "VIEW"
                    ),
                    "estimated_rows": sum(
                        int(row["TABLE_ROWS"] or 0)
                        for row in table_rows
                        if row["TABLE_TYPE"] == "BASE TABLE"
                    ),
                    "data_bytes": sum(
                        int(row["DATA_LENGTH"] or 0) for row in table_rows
                    ),
                    "index_bytes": sum(
                        int(row["INDEX_LENGTH"] or 0) for row in table_rows
                    ),
                    "ledger_present": bool(ledger),
                    "ledger_rows": len(ledger_rows),
                    "ledger_audit": ledger_audit,
                    "schema_fingerprint_sha256": fingerprint,
                    "fingerprint_scope": [
                        "tables",
                        "columns",
                        "indexes",
                        "constraints",
                        "checks",
                        "views",
                        "triggers",
                        "routines",
                        "events",
                    ],
                    # information_schema 会按账号权限过滤对象；当前 inspect
                    # 尚未证明触发器/例程/事件的元数据可见性完整，因此绝不授权 adoption。
                    "extended_object_visibility_verified": False,
                    "extended_definition_hashes_complete": extended_definition_hashes_complete,
                    "physical_schema_match_verified": False,
                    "baseline_adoption_eligible": False,
                    "metadata": {
                        "tables": table_rows,
                        "columns": [
                            {
                                key: value
                                for key, value in row.items()
                                if key != "COLUMN_DEFAULT"
                            }
                            for row in inventory["columns"]
                        ],
                        "indexes": inventory["indexes"],
                        "constraints": inventory["constraints"],
                        "checks": inventory["checks"],
                        "views": inventory["views"],
                        "triggers": inventory["triggers"],
                        "routines": inventory["routines"],
                        "events": inventory["events"],
                    },
                    "warnings": [
                        "TABLE_ROWS 是 InnoDB 估算值，不是精确业务记录数。",
                        "指纹覆盖列默认值等完整元数据；输出中不显示列默认值。",
                        "指纹覆盖表/列/索引/约束/CHECK/视图定义摘要，不代表 migration 历史已验证。",
                        "触发器、存储过程/函数和事件的定义摘要已纳入指纹；但 information_schema 可按账号权限过滤对象，当前未证明这些对象元数据可见性完整，仍不得用于 baseline adoption。",
                        *(
                            []
                            if view_definitions_complete
                            else ["视图数量或定义摘要不完整；指纹不完整，必须使用具备 SHOW VIEW 权限的只读诊断账号复查。"]
                        ),
                        *(
                            []
                            if extended_definition_hashes_complete
                            else ["触发器/例程/事件存在 NULL 定义摘要；扩展对象指纹不完整，必须使用具备相应元数据权限的只读诊断账号复查。"]
                        ),
                    ],
                }
    finally:
        await engine.dispose()
