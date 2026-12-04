"""迁移回填 SQL 契约的纯静态校验。

本模块只依赖标准库和轻量 manifest 类型；不得导入数据库驱动或 SQLAlchemy。
"""
from __future__ import annotations

import re

from app.db.migrations.manifest import Migration

_EVENT_KEY_BACKFILL_HANDLER = "third_party_report_event_key"


class MigrationBackfillContractError(ValueError):
    """迁移声明的分批回填处理器与 SQL 契约不一致。"""


def _normalized_event_key_statement(statement: str) -> str:
    return re.sub(r"\\s+", " ", statement).strip().casefold().rstrip(";")


def is_event_key_backfill_statement(statement: str) -> bool:
    """只匹配 checksum 固定的历史迁移中的 event_key 全表 UPDATE。"""
    normalized = _normalized_event_key_statement(statement)
    return (
        normalized.startswith("update third_party_report_logs set event_key = sha2(")
        and re.search(r"\\bwhere event_key is null$", normalized) is not None
    )


def is_event_key_missing_check_statement(statement: str) -> bool:
    normalized = _normalized_event_key_statement(statement)
    return normalized.startswith(
        "select count(*) as missing_event_keys from third_party_report_logs"
    ) and "where event_key is null or event_key = ''" in normalized


def is_event_key_duplicate_check_statement(statement: str) -> bool:
    normalized = _normalized_event_key_statement(statement)
    return (
        normalized.startswith(
            "select event_key, count(*) as duplicate_count from third_party_report_logs"
        )
        and "group by event_key having count(*) > 1" in normalized
    )


def validate_event_key_backfill_contract(
    migration: Migration, statements: tuple[str, ...]
) -> None:
    """在任何 DDL 执行前，确认专用 handler 的三条 SQL 契约各出现一次。"""
    if migration.backfill_handler != _EVENT_KEY_BACKFILL_HANDLER:
        raise MigrationBackfillContractError(
            f"不支持的 migration backfill handler：{migration.backfill_handler}"
        )
    counts = {
        "update": sum(is_event_key_backfill_statement(item) for item in statements),
        "missing_check": sum(
            is_event_key_missing_check_statement(item) for item in statements
        ),
        "duplicate_check": sum(
            is_event_key_duplicate_check_statement(item) for item in statements
        ),
    }
    if any(count != 1 for count in counts.values()):
        raise MigrationBackfillContractError(
            f"event_key backfill SQL 契约不完整或重复：{counts}"
        )
