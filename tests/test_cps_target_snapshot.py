import base64
from types import SimpleNamespace

import pytest

from app.services.cps_target_snapshot import decrypt_target_snapshot, encrypt_target_snapshot


@pytest.fixture
def snapshot_key(monkeypatch):
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY", base64.urlsafe_b64encode(b"k" * 32).decode("ascii"))
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION", "key-2026-01")


def test_target_snapshot_round_trip_freezes_target_and_template(snapshot_key):
    publisher = SimpleNamespace(
        postback_url="https://old.example/callback?token=private",
        postback_method="POST",
        postback_success_check="200",
        postback_auth_credential_ref="",
        postback_auth_credential_version="",
        postback_parameter_template_version="publisher-postback-v1",
    )
    encrypted, version = encrypt_target_snapshot(publisher, "a" * 64, "b" * 64)
    assert encrypted
    assert version == "key-2026-01"
    restored = decrypt_target_snapshot(encrypted, version, "b" * 64)
    assert restored["url"] == publisher.postback_url
    assert restored["method"] == "POST"
    assert restored["target_config_version"] == "a" * 64
    assert restored["parameter_template_version"] == "publisher-postback-v1"


def test_target_snapshot_is_bound_to_decision_identity(snapshot_key):
    publisher = SimpleNamespace(postback_url="https://old.example/callback", postback_method="GET")
    encrypted, version = encrypt_target_snapshot(publisher, "a" * 64, "decision-a")
    with pytest.raises(ValueError):
        decrypt_target_snapshot(encrypted, version, "decision-b")


def test_target_snapshot_tampering_fails_authentication(snapshot_key):
    publisher = SimpleNamespace(postback_url="https://old.example/callback", postback_method="GET")
    encrypted, version = encrypt_target_snapshot(publisher, "a" * 64, "decision-a")
    raw = bytearray(base64.urlsafe_b64decode(encrypted.encode("ascii")))
    raw[-1] ^= 1
    tampered = base64.urlsafe_b64encode(raw).decode("ascii")
    with pytest.raises(ValueError):
        decrypt_target_snapshot(tampered, version, "decision-a")


def test_target_snapshot_missing_or_invalid_key_fails_closed(monkeypatch):
    publisher = SimpleNamespace(postback_url="https://old.example/callback", postback_method="GET")
    monkeypatch.delenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY", raising=False)
    assert encrypt_target_snapshot(publisher, "a" * 64, "decision-a") is None
    with pytest.raises(ValueError):
        decrypt_target_snapshot("ciphertext", "v1", "decision-a")


def test_target_snapshot_rejects_invalid_method(snapshot_key):
    publisher = SimpleNamespace(postback_url="https://old.example/callback", postback_method="TRACE")
    assert encrypt_target_snapshot(publisher, "a" * 64, "decision-a") is None
