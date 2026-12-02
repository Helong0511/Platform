"""CPS 转发日志 URL 脱敏测试。"""
from app.core.postback.forwarder import _cps_target_origin, _redact_cps_target_url_for_log


def test_cps_target_url_redacts_userinfo_and_query_values():
    safe = _redact_cps_target_url_for_log(
        "https://user:password@downstream.example/callback?token=secret&clickid=private#fragment"
    )
    assert safe == "https://downstream.example/[REDACTED]"
    assert "user" not in safe
    assert "password" not in safe
    assert "secret" not in safe
    assert "private" not in safe
    assert "fragment" not in safe


def test_cps_target_url_handles_invalid_values_without_leaking_input():
    safe = _redact_cps_target_url_for_log("https://[invalid")
    assert safe == "[REDACTED_CPS_TARGET_URL]"



def test_cps_target_origin_rejects_userinfo_and_requires_https_for_auth():
    assert _cps_target_origin("https://downstream.example/callback") == (
        "https", "downstream.example", None
    )
    assert _cps_target_origin("http://legacy.example/callback") == (
        "http", "legacy.example", None
    )
    import pytest
    with pytest.raises(ValueError):
        _cps_target_origin("https://user:pass@downstream.example/callback")
    with pytest.raises(ValueError):
        _cps_target_origin("http://downstream.example/callback", require_https=True)
