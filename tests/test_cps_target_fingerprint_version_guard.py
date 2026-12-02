"""CPS 目标指纹版本字段必须 fail-closed。"""

import json
from types import SimpleNamespace

import app.core.postback.forwarder as forwarder


def test_missing_target_fingerprint_version_keeps_read_only_legacy_v1(monkeypatch):
    calls = []
    monkeypatch.setattr(
        forwarder,
        "cps_publisher_target_fingerprint",
        lambda publisher, version: calls.append(version) or "legacy-digest",
    )
    decision = SimpleNamespace(
        rule_snapshot=json.dumps({"publisher_target_fingerprint": "legacy-digest"})
    )

    assert forwarder._cps_target_fingerprint_matches(decision, object())
    assert calls == [1]


def test_explicit_unsupported_target_fingerprint_versions_fail_closed(monkeypatch):
    calls = []
    monkeypatch.setattr(
        forwarder,
        "cps_publisher_target_fingerprint",
        lambda publisher, version: calls.append(version) or "digest",
    )

    for version in (None, 0, "", 3, "not-a-version"):
        decision = SimpleNamespace(
            rule_snapshot=json.dumps(
                {
                    "publisher_target_fingerprint": "digest",
                    "publisher_target_fingerprint_version": version,
                }
            )
        )
        assert not forwarder._cps_target_fingerprint_matches(decision, object())

    # 不支持的版本不能被送入任何指纹算法，也不能意外匹配。
    assert calls == []


def test_versioned_v2_target_fingerprint_is_verified(monkeypatch):
    calls = []
    monkeypatch.setattr(
        forwarder,
        "cps_publisher_target_fingerprint",
        lambda publisher, version: calls.append(version) or "v2-digest",
    )
    decision = SimpleNamespace(
        rule_snapshot=json.dumps(
            {
                "publisher_target_fingerprint": "v2-digest",
                "publisher_target_fingerprint_version": 2,
            }
        )
    )

    assert forwarder._cps_target_fingerprint_matches(decision, object())
    assert calls == [2]
