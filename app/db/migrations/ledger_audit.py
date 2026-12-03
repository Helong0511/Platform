"""只读 migration ledger 审计；不创建或修改账本。"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.db.migrations.ledger import validate_ledger_rows
from app.db.migrations.manifest import Migration, MigrationManifestError, validate_manifest
from app.db.migrations.planner import plan_migrations


def audit_ledger_rows(
    rows: list[dict[str, Any]],
    *,
    ledger_present: bool,
    repository_root: Path | None = None,
    migrations: tuple[Migration, ...] | None = None,
) -> dict[str, Any]:
    """分类账本历史；任何异常状态均阻断，不推断物理 schema 是否匹配。"""
    root = repository_root or Path(__file__).resolve().parents[3]
    manifest = validate_manifest(root, migrations)
    if not ledger_present:
        return {
            "state": "missing",
            "blocked": True,
            "applied_revision_count": 0,
            "pending_revision_count": len(manifest),
            "pending_revisions": [item.revision for item in manifest],
            "reason": "migration ledger table is absent",
        }
    if not rows:
        return {
            "state": "empty",
            "blocked": True,
            "applied_revision_count": 0,
            "pending_revision_count": len(manifest),
            "pending_revisions": [item.revision for item in manifest],
            "reason": "migration ledger exists but contains no applied history",
        }

    # 先按真实状态字段分类，避免依赖 SQLAlchemy 异常文本推断 running/failed。
    # 两种状态均必须阻断 adoption；分别输出便于运维采取不同人工恢复流程。
    running_rows = [
        row for row in rows
        if isinstance(row, Mapping) and row.get("status") == "running"
    ]
    if running_rows:
        revisions = [row.get("revision") for row in running_rows]
        return {
            "state": "running_revision",
            "blocked": True,
            "applied_revision_count": None,
            "pending_revision_count": None,
            "pending_revisions": [],
            "reason": f"migration ledger contains running revision(s): {revisions}",
        }

    failed_rows = [
        row for row in rows
        if isinstance(row, Mapping) and row.get("status") == "failed"
    ]
    if failed_rows:
        revisions = [row.get("revision") for row in failed_rows]
        return {
            "state": "failed_revision",
            "blocked": True,
            "applied_revision_count": None,
            "pending_revision_count": None,
            "pending_revisions": [],
            "reason": f"migration ledger contains failed revision(s): {revisions}",
        }

    unknown_status_rows = [
        row for row in rows
        if isinstance(row, Mapping) and row.get("status") != "applied"
    ]
    if unknown_status_rows:
        return {
            "state": "invalid",
            "blocked": True,
            "applied_revision_count": None,
            "pending_revision_count": None,
            "pending_revisions": [],
            "reason": "migration ledger contains an unsupported status value",
        }

    try:
        applied = validate_ledger_rows(
            rows,
            repository_root=root,
            migrations=manifest,
        )
        pending = plan_migrations(
            applied,
            repository_root=root,
            migrations=manifest,
        )
    except MigrationManifestError as exc:
        message = str(exc)
        if "checksum drift" in message:
            state = "checksum_drift"
        elif "contiguous manifest prefix" in message or "execution_order" in message:
            state = "non_contiguous_history"
        else:
            state = "invalid"
        return {
            "state": state,
            "blocked": True,
            "applied_revision_count": 0,
            "pending_revision_count": None,
            "pending_revisions": [],
            "reason": message,
        }

    state = "current" if not pending else "valid_prefix_pending"
    return {
        "state": state,
        "blocked": bool(pending),
        "applied_revision_count": len(applied),
        "pending_revision_count": len(pending),
        "pending_revisions": [item.revision for item in pending],
        "reason": None if not pending else "valid manifest prefix; migrations remain pending",
    }
