"""广告数据归档必须先确认写入/删除数量一致，避免 INSERT IGNORE 导致源数据丢失。"""
from datetime import datetime

import pytest

from app.scheduler_module.tasks import archive_old_data as task_module


class _Result:
    def __init__(self, *, scalar_value=None, rows=None, rowcount=0):
        self._scalar_value = scalar_value
        self._rows = list(rows or [])
        self.rowcount = rowcount

    def scalar(self):
        return self._scalar_value

    def all(self):
        return self._rows


class _FakeSession:
    def __init__(self, *, source_count=2, inserted_count=2, deleted_count=2):
        self.source_count = source_count
        self.inserted_count = inserted_count
        self.deleted_count = deleted_count
        self.statements = []
        self.commit_count = 0
        self.rollback_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append(sql)
        if "information_schema.tables" in sql:
            return _Result(scalar_value=1)
        if "information_schema.TABLE_CONSTRAINTS" in sql:
            return _Result(rows=[])
        if "SELECT COUNT(*) as count" in sql and "FROM `ad_data`" in sql:
            return _Result(scalar_value=self.source_count)
        if "INSERT IGNORE INTO `ad_data_archive`" in sql:
            return _Result(rowcount=self.inserted_count)
        if "DELETE" in sql and "FROM `ad_data`" in sql:
            return _Result(rowcount=self.deleted_count)
        raise AssertionError(f"Unexpected SQL: {sql}")

    async def commit(self):
        self.commit_count += 1

    async def rollback(self):
        self.rollback_count += 1


def _prepare(monkeypatch, session):
    monkeypatch.setattr(task_module, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        task_module,
        "get_app_now_naive",
        lambda: datetime(2026, 11, 29, 12, 0, 0),
    )
    monkeypatch.setattr(task_module, "log_task_start", lambda *args, **kwargs: None)
    monkeypatch.setattr(task_module, "log_task_result", lambda *args, **kwargs: None)
    monkeypatch.setattr(task_module, "log_task_error", lambda *args, **kwargs: None)
    monkeypatch.setattr(task_module, "format_result_summary", lambda **kwargs: "ok")
    monkeypatch.setattr(task_module, "set_task_result", lambda *args, **kwargs: None)


@pytest.mark.asyncio
async def test_archive_commits_only_when_archive_and_delete_counts_match(monkeypatch):
    session = _FakeSession(source_count=2, inserted_count=2, deleted_count=2)
    _prepare(monkeypatch, session)

    result = await task_module.archive_old_ad_data(months=6)

    assert result["archived_count"] == 2
    assert result["deleted_count"] == 2
    assert session.commit_count == 1
    assert session.rollback_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("inserted_count", [0, 1])
async def test_archive_insert_ignore_count_mismatch_never_deletes_source(monkeypatch, inserted_count):
    session = _FakeSession(source_count=2, inserted_count=inserted_count)
    _prepare(monkeypatch, session)

    with pytest.raises(RuntimeError, match="归档写入数量不匹配"):
        await task_module.archive_old_ad_data(months=6)

    assert not any("DELETE" in sql and "FROM `ad_data`" in sql for sql in session.statements)
    assert session.commit_count == 0
    assert session.rollback_count == 1


@pytest.mark.asyncio
async def test_archive_delete_count_mismatch_rolls_back(monkeypatch):
    session = _FakeSession(source_count=2, inserted_count=2, deleted_count=1)
    _prepare(monkeypatch, session)

    with pytest.raises(RuntimeError, match="源表删除数量与归档数量不匹配"):
        await task_module.archive_old_ad_data(months=6)

    assert any("DELETE" in sql and "FROM `ad_data`" in sql for sql in session.statements)
    assert session.commit_count == 0
    assert session.rollback_count == 1
