from datetime import datetime
from types import SimpleNamespace

from app.scheduler_module.lock import _resolve_stale_running_lock


def test_running_lock_without_timestamp_fails_closed():
    record = SimpleNamespace(
        is_running=True,
        last_run_time=None,
        last_run_pid=1234,
        last_run_host="previous-worker",
        last_error=None,
    )

    can_claim = _resolve_stale_running_lock(
        record,
        "malformed-running-lock",
        timeout_seconds=300,
        now=datetime(2026, 11, 30, 12, 0, 0),
    )

    assert can_claim is False
    assert record.is_running is True
    assert record.last_run_time is None
    assert record.last_error is None
