"""CPS 受控补发 Outbox Worker 开关与参数测试。"""
import pytest

from app.scheduler_module.task_config import TASK_CONFIGS
from app.scheduler_module.task_names import ALL_TASK_NAMES, CPS_CONTROLLED_RETRY_OUTBOX_TASK_NAME
from app.services.cps_retry_outbox_worker import (
    cps_retry_outbox_recovery_only_enabled,
    cps_retry_outbox_worker_enabled,
    process_cps_retry_outbox_batch,
)


def test_controlled_retry_worker_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("CPS_CONTROLLED_RETRY_WORKER_ENABLED", raising=False)
    assert cps_retry_outbox_worker_enabled() is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_controlled_retry_worker_requires_explicit_true_value(monkeypatch, value):
    monkeypatch.setenv("CPS_CONTROLLED_RETRY_WORKER_ENABLED", value)
    assert cps_retry_outbox_worker_enabled() is True


@pytest.mark.asyncio
async def test_disabled_worker_does_not_open_database(monkeypatch):
    monkeypatch.delenv("CPS_CONTROLLED_RETRY_WORKER_ENABLED", raising=False)
    monkeypatch.delenv("CPS_CONTROLLED_RETRY_OUTBOX_RECOVERY_ONLY", raising=False)

    class _UnexpectedDatabaseUse:
        def __call__(self, *args, **kwargs):
            raise AssertionError("disabled CPS retry worker must not access database")

    import app.services.cps_retry_outbox_worker as worker
    monkeypatch.setattr(worker, "AsyncSessionLocal", _UnexpectedDatabaseUse())

    stats = await process_cps_retry_outbox_batch(batch_size=1)
    assert stats["enabled"] == 0
    assert stats["claimed"] == 0
    assert stats["sent"] == 0


@pytest.mark.asyncio
async def test_worker_rejects_unbounded_batch_size():
    with pytest.raises(ValueError):
        await process_cps_retry_outbox_batch(batch_size=0)
    with pytest.raises(ValueError):
        await process_cps_retry_outbox_batch(batch_size=6)



def test_recovery_only_mode_is_separately_opt_in(monkeypatch):
    monkeypatch.delenv("CPS_CONTROLLED_RETRY_OUTBOX_RECOVERY_ONLY", raising=False)
    assert cps_retry_outbox_recovery_only_enabled() is False
    monkeypatch.setenv("CPS_CONTROLLED_RETRY_OUTBOX_RECOVERY_ONLY", "true")
    assert cps_retry_outbox_recovery_only_enabled() is True



def test_cps_retry_outbox_task_is_registered_once_and_runs_every_minute():
    assert ALL_TASK_NAMES.count(CPS_CONTROLLED_RETRY_OUTBOX_TASK_NAME) == 1
    config = TASK_CONFIGS[CPS_CONTROLLED_RETRY_OUTBOX_TASK_NAME]
    assert config["task_module"] == "app.scheduler_module.tasks.cps_retry_outbox_task"
    assert config["task_function"] == "process_cps_retry_outbox_task"
    assert config["cron_expression"] == "*/1 * * * *"



def test_worker_lease_owner_is_ascii_bounded_and_stable(monkeypatch):
    from app.services.cps_retry_outbox_worker import _worker_lease_owner

    monkeypatch.setenv("CPS_CONTROLLED_RETRY_WORKER_ID", "worker-ci-01")
    assert _worker_lease_owner() == "worker-ci-01"
    monkeypatch.setenv("CPS_CONTROLLED_RETRY_WORKER_ID", "工作进程")
    assert _worker_lease_owner().isascii()
    monkeypatch.setenv("CPS_CONTROLLED_RETRY_WORKER_ID", "x" * 129)
    assert _worker_lease_owner().isascii()
