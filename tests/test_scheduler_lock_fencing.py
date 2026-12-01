from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import mysql

import app.scheduler_module.lock as scheduler_lock
import app.scheduler_module.scheduler as scheduler


class _ScalarResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _FakeSession:
    def __init__(self, *, db_now=None, row=None):
        self.db_now = db_now
        self.row = row
        self.executed = []
        self.info = {}
        self.committed = False
        self.rolled_back = False
        self.closed = False

    async def execute(self, statement):
        self.executed.append(statement)
        return _ScalarResult(self.row)

    async def scalar(self, statement):
        self.executed.append(statement)
        return self.db_now

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True

    async def close(self):
        self.closed = True


def _task_record(*, db_now: datetime, elapsed_seconds: int):
    return SimpleNamespace(
        task_name="clock-test",
        is_active=True,
        is_running=True,
        last_run_time=db_now - timedelta(seconds=elapsed_seconds),
        last_run_pid=111,
        last_run_host="previous-host",
        run_count=4,
        success_count=0,
        error_count=0,
        last_error=None,
        updated_at=None,
        last_finish_time=None,
        cron_expression=None,
    )


@pytest.mark.asyncio
async def test_acquire_task_lock_uses_database_time_not_fast_worker_clock(monkeypatch):
    db_now = datetime(2026, 11, 21, 12, 0, 0)
    record = _task_record(db_now=db_now, elapsed_seconds=100)
    db = _FakeSession(db_now=db_now)

    monkeypatch.setattr(scheduler_lock, "AsyncSessionLocal", lambda: db)

    async def load_record(_db, _task_name):
        return record

    monkeypatch.setattr(scheduler_lock, "_load_or_create_task_record", load_record)
    monkeypatch.setattr(
        scheduler_lock,
        "get_app_now_naive",
        lambda: db_now + timedelta(days=1),
    )

    acquired, session = await scheduler_lock.acquire_task_lock(
        "clock-test", timeout_seconds=300
    )

    assert acquired is False
    assert session is None
    assert record.last_run_pid == 111
    assert record.run_count == 4
    assert db.rolled_back is True
    assert db.closed is True
    assert any(
        "UTC_TIMESTAMP" in str(statement.compile(dialect=mysql.dialect())).upper()
        for statement in db.executed
    )


@pytest.mark.asyncio
async def test_acquire_task_lock_fails_closed_for_stale_row_until_worker_exit_is_verified(monkeypatch):
    db_now = datetime(2026, 11, 21, 12, 0, 0)
    record = _task_record(db_now=db_now, elapsed_seconds=400)
    db = _FakeSession(db_now=db_now)

    monkeypatch.setattr(scheduler_lock, "AsyncSessionLocal", lambda: db)

    async def load_record(_db, _task_name):
        return record

    monkeypatch.setattr(scheduler_lock, "_load_or_create_task_record", load_record)
    monkeypatch.setattr(
        scheduler_lock,
        "get_app_now_naive",
        lambda: db_now - timedelta(days=1),
    )

    acquired, session = await scheduler_lock.acquire_task_lock(
        "clock-test", timeout_seconds=300
    )

    assert acquired is False
    assert session is None
    assert record.is_running is True
    assert record.last_run_time == db_now - timedelta(seconds=400)
    assert record.run_count == 4
    assert db.info == {}
    assert db.committed is False
    assert db.rolled_back is True
    assert db.closed is True


@pytest.mark.asyncio
async def test_release_task_lock_relocks_row_before_owner_check(monkeypatch):
    now = datetime(2026, 11, 21, 12, 0, 0)
    record = SimpleNamespace(
        last_run_pid=222,
        last_run_host="scheduler-host",
        is_running=True,
        updated_at=None,
        last_finish_time=None,
        success_count=2,
        error_count=0,
        last_error=None,
        run_count=3,
    )
    db = _FakeSession(db_now=now, row=record)
    monkeypatch.setattr(scheduler_lock, "get_current_pid", lambda: 222)
    monkeypatch.setattr(scheduler_lock, "CURRENT_HOST", "scheduler-host")
    # 模拟 Worker 本机时钟严重超前；释放时间仍必须取 MySQL 时间。
    monkeypatch.setattr(scheduler_lock, "get_app_now_naive", lambda: now + timedelta(days=30))

    await scheduler_lock.release_task_lock(
        db, "clock-test", success=True, result_message="done", expected_run_count=3
    )

    compiled = str(db.executed[0].compile(dialect=mysql.dialect())).upper()
    clock_sql = str(db.executed[1].compile(dialect=mysql.dialect())).upper()
    assert "FOR UPDATE" in compiled
    assert "UTC_TIMESTAMP()" in clock_sql
    assert db.executed[0].get_execution_options()["populate_existing"] is True
    assert record.is_running is False
    assert record.updated_at == now
    assert record.last_finish_time == now
    assert record.success_count == 3
    assert record.last_error == "done"
    assert db.committed is True


@pytest.mark.asyncio
async def test_scheduler_stale_precheck_uses_database_clock(monkeypatch):
    db_now = datetime(2026, 11, 21, 12, 0, 0)
    record = _task_record(db_now=db_now, elapsed_seconds=400)
    db = _FakeSession(db_now=db_now, row=record)
    queued = {}

    monkeypatch.setattr(scheduler, "AsyncSessionLocal", lambda: db)
    monkeypatch.setattr(scheduler, "is_scheduler_shutting_down", lambda: False)
    monkeypatch.setattr(scheduler, "_task_lock_timeout_seconds", lambda _name: 300)
    monkeypatch.setattr(
        scheduler,
        "get_app_now_naive",
        lambda: db_now - timedelta(days=1),
    )

    async def submit_task_to_queue(**kwargs):
        queued.update(kwargs)

    monkeypatch.setattr(scheduler, "submit_task_to_queue", submit_task_to_queue)

    skipped = []
    monkeypatch.setattr(
        scheduler,
        "log_scheduled_task_skip",
        lambda task_name, reason, **kwargs: skipped.append((task_name, reason, kwargs)),
    )

    await scheduler.execute_task_with_lock("clock-test", lambda: None)

    assert queued == {}
    assert db.closed is True
    assert any(
        "UTC_TIMESTAMP" in str(statement.compile(dialect=mysql.dialect())).upper()
        for statement in db.executed
    )
    assert skipped
    assert skipped[0][1] == "任务超过执行阈值，拒绝自动抢占，需运维核实后恢复"



@pytest.mark.asyncio
async def test_release_task_lock_does_not_release_new_run_from_same_pid(monkeypatch):
    now = datetime(2026, 11, 21, 12, 0, 0)
    record = SimpleNamespace(
        last_run_pid=222,
        last_run_host="scheduler-host",
        is_running=True,
        updated_at=None,
        last_finish_time=None,
        success_count=2,
        error_count=0,
        last_error=None,
        run_count=8,
    )
    db = _FakeSession(row=record)
    monkeypatch.setattr(scheduler_lock, "get_current_pid", lambda: 222)
    monkeypatch.setattr(scheduler_lock, "CURRENT_HOST", "scheduler-host")
    monkeypatch.setattr(scheduler_lock, "get_app_now_naive", lambda: now)

    # 同一个 PID/Host 已经在超时后重新抢锁；旧运行的 run_count 不能释放新一代锁。
    await scheduler_lock.release_task_lock(
        db,
        "clock-test",
        success=True,
        result_message="old run finished",
        expected_run_count=7,
    )

    assert record.is_running is True
    assert record.run_count == 8
    assert db.committed is False
    assert db.rolled_back is True



@pytest.mark.asyncio
async def test_scheduler_skips_execution_when_task_config_query_fails(monkeypatch):
    """任务配置查询异常时必须失败关闭，不得绕过配置检查进入执行队列。"""
    class _BrokenSession:
        closed = False

        async def execute(self, statement):
            raise RuntimeError("database query failed")

        async def close(self):
            self.closed = True

    db = _BrokenSession()
    queued = []
    skipped = []

    monkeypatch.setattr(scheduler, "AsyncSessionLocal", lambda: db)
    monkeypatch.setattr(scheduler, "is_scheduler_shutting_down", lambda: False)

    async def submit_task_to_queue(**kwargs):
        queued.append(kwargs)

    monkeypatch.setattr(scheduler, "submit_task_to_queue", submit_task_to_queue)
    monkeypatch.setattr(
        scheduler,
        "log_scheduled_task_skip",
        lambda task_name, reason, **kwargs: skipped.append((task_name, reason, kwargs)),
    )

    await scheduler.execute_task_with_lock("config-query-failure", lambda: None)

    assert db.closed is True
    assert queued == []
    assert len(skipped) == 1
    assert skipped[0][0] == "config-query-failure"
    assert skipped[0][1] == "任务配置查询失败，安全拒绝本次调度"
    assert skipped[0][2]["detail"] == "error_type=RuntimeError"
