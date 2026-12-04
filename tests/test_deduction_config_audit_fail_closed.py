"""扣量配置审计失败必须阻止对应业务变更。"""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core import audit_log


REPO_ROOT = Path(__file__).resolve().parents[1]
RESOURCE_TYPE = "CONVERSION_DEDUCTION_CONFIG"


def _audit_calls(path: str):
    source = (REPO_ROOT / path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        keywords = {item.arg: item.value for item in node.keywords if item.arg}
        resource = keywords.get("resource_type")
        if isinstance(resource, ast.Constant) and resource.value == RESOURCE_TYPE:
            yield keywords


def test_every_deduction_config_audit_call_is_fail_closed():
    paths = (
        "app/api_v1/cpl/conversions/deductions.py",
        "app/services/cpl/conversion_deduction_service.py",
    )
    calls = [call for path in paths for call in _audit_calls(path)]
    assert len(calls) == 10
    assert all(
        isinstance(call.get("strict"), ast.Constant)
        and call["strict"].value is True
        for call in calls
    )


@pytest.mark.asyncio
async def test_activation_helpers_forward_strict_mode(monkeypatch):
    recorder = AsyncMock()
    monkeypatch.setattr(audit_log, "log_user_action", recorder)
    db = object()
    user = SimpleNamespace(id=7, username="admin")

    await audit_log.log_activate(
        db=db,
        user=user,
        resource_type=RESOURCE_TYPE,
        resource_id=101,
        strict=True,
    )
    await audit_log.log_deactivate(
        db=db,
        user=user,
        resource_type=RESOURCE_TYPE,
        resource_id=101,
        strict=True,
    )

    assert recorder.await_count == 2
    assert all(call.kwargs["strict"] is True for call in recorder.await_args_list)


@pytest.mark.asyncio
async def test_strict_audit_write_failure_is_propagated():
    db = SimpleNamespace(add=Mock(side_effect=RuntimeError("audit storage unavailable")))
    user = SimpleNamespace(id=7, username="admin")

    with pytest.raises(RuntimeError, match="audit storage unavailable"):
        await audit_log.log_user_action(
            db=db,
            action_type="DELETE",
            user=user,
            resource_type=RESOURCE_TYPE,
            resource_id=101,
            strict=True,
        )
