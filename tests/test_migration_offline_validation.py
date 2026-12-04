from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.db.migrations.backfill_contract import (
    MigrationBackfillContractError,
    is_event_key_backfill_statement,
    is_event_key_duplicate_check_statement,
    is_event_key_missing_check_statement,
    validate_event_key_backfill_contract,
)
from app.db.migrations.manifest import Migration


ROOT = Path(__file__).resolve().parents[1]

VALID_STATEMENTS = (
    "UPDATE third_party_report_logs SET event_key = SHA2(CONCAT(source), 256) WHERE event_key IS NULL",
    "SELECT COUNT(*) AS missing_event_keys FROM third_party_report_logs WHERE event_key IS NULL OR event_key = ''",
    "SELECT event_key, COUNT(*) AS duplicate_count FROM third_party_report_logs GROUP BY event_key HAVING COUNT(*) > 1",
)

MIGRATION = Migration(
    revision="20261110_third_party_report_event_idempotency",
    path="sql/migrations/20261110_third_party_report_event_idempotency.sql",
    sha256="0" * 64,
    backfill_handler="third_party_report_event_key",
)


def test_event_key_backfill_contract_accepts_exact_required_statements() -> None:
    assert is_event_key_backfill_statement(VALID_STATEMENTS[0])
    assert is_event_key_missing_check_statement(VALID_STATEMENTS[1])
    assert is_event_key_duplicate_check_statement(VALID_STATEMENTS[2])
    validate_event_key_backfill_contract(MIGRATION, VALID_STATEMENTS)


@pytest.mark.parametrize(
    "statements",
    [
        VALID_STATEMENTS[:-1],
        VALID_STATEMENTS + (VALID_STATEMENTS[0],),
        (VALID_STATEMENTS[0], VALID_STATEMENTS[1], VALID_STATEMENTS[1]),
    ],
)
def test_event_key_backfill_contract_rejects_missing_or_duplicate_sql(statements) -> None:
    with pytest.raises(MigrationBackfillContractError):
        validate_event_key_backfill_contract(MIGRATION, statements)


def test_event_key_backfill_contract_rejects_unknown_handler() -> None:
    migration = Migration(
        revision=MIGRATION.revision,
        path=MIGRATION.path,
        sha256=MIGRATION.sha256,
        backfill_handler="unknown_handler",
    )
    with pytest.raises(MigrationBackfillContractError):
        validate_event_key_backfill_contract(migration, VALID_STATEMENTS)


def test_offline_validate_does_not_import_sqlalchemy() -> None:
    blocker = (
        "import importlib.abc, runpy, sys\n"
        "class BlockSQLAlchemy(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'sqlalchemy' or fullname.startswith('sqlalchemy.'):\n"
        "            raise ModuleNotFoundError('blocked for offline validation test')\n"
        "sys.meta_path.insert(0, BlockSQLAlchemy())\n"
        "sys.argv = ['app.db.migrations', 'validate']\n"
        "runpy.run_module('app.db.migrations', run_name='__main__')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", blocker],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "No database connection was opened; no SQL was executed." in result.stdout
