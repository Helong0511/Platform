"""CPS 转发日志 URL 脱敏测试。"""
from app.core.postback.forwarder import _redact_cps_target_url_for_log


def test_cps_target_url_redacts_userinfo_and_query_values():
    safe = _redact_cps_target_url_for_log(
        "https://user:password@downstream.example/callback?token=secret&clickid=private#fragment"
    )
    assert safe.startswith("https://downstream.example/callback?")
    assert "user" not in safe
    assert "password" not in safe
    assert "secret" not in safe
    assert "private" not in safe
    assert "fragment" not in safe
    assert "token=" in safe
    assert "clickid=" in safe


def test_cps_target_url_handles_invalid_values_without_leaking_input():
    safe = _redact_cps_target_url_for_log("https://[invalid")
    assert safe == "[REDACTED_CPS_TARGET_URL]"
