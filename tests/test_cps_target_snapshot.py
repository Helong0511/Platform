import base64
from types import SimpleNamespace

import pytest

from app.services.cps_target_snapshot import (
    _key_material,
    decrypt_target_snapshot,
    encrypt_target_snapshot,
)


@pytest.fixture
def snapshot_key(monkeypatch, tmp_path):
    import json

    credential_file = tmp_path / "cps-credentials.json"
    credential_file.write_text(json.dumps({
        "vault://cps/publisher-45": {
            "credential-v3": {
                "headers": {
                    "Authorization": "Bearer test-secret-value",
                    "X-Api-Key": "test-api-key",
                }
            }
        }
    }), encoding="utf-8")
    credential_file.chmod(0o600)
    monkeypatch.setenv("CPS_POSTBACK_CREDENTIALS_FILE", str(credential_file))
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY", base64.urlsafe_b64encode(b"k" * 32).decode("ascii"))
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION", "key-2026-01")


def test_target_snapshot_round_trip_freezes_target_and_template(snapshot_key):
    publisher = SimpleNamespace(
        postback_url="https://old.example/callback?token=private",
        postback_method="POST",
        postback_success_check="200",
        postback_auth_credential_ref="vault://cps/publisher-45",
        postback_auth_credential_version="credential-v3",
        postback_parameter_template_version="publisher-postback-v1",
        cps_target_config_version=7,
    )
    encrypted, version = encrypt_target_snapshot(publisher, "a" * 64, "b" * 64)
    assert encrypted
    assert version == "key-2026-01"
    restored = decrypt_target_snapshot(encrypted, version, "b" * 64)
    assert restored["url"] == publisher.postback_url
    assert restored["method"] == "POST"
    assert restored["target_config_version"] == "a" * 64
    assert restored["publisher_config_version"] == 7
    assert restored["parameter_template_version"] == "publisher-postback-v1"
    assert restored["auth_credential_ref"] == "vault://cps/publisher-45"
    assert restored["auth_credential_version"] == "credential-v3"
    assert len(restored["auth_credential_fingerprint"]) == 64
    assert "test-secret-value" not in str(restored)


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

def test_key_rotation_keeps_old_snapshot_decryptable(monkeypatch):
    old_key = base64.urlsafe_b64encode(b"o" * 32).decode("ascii")
    new_key = base64.urlsafe_b64encode(b"n" * 32).decode("ascii")
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEYS", __import__("json").dumps({"old-v1": old_key}))
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION", "old-v1")
    publisher = SimpleNamespace(postback_url="https://old.example/callback", postback_method="GET")
    encrypted, old_version = encrypt_target_snapshot(publisher, "a" * 64, "decision-a")
    assert old_version == "old-v1"

    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEYS", __import__("json").dumps({"old-v1": old_key, "new-v2": new_key}))
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION", "new-v2")
    assert decrypt_target_snapshot(encrypted, old_version, "decision-a")["url"] == publisher.postback_url
    _, new_version = encrypt_target_snapshot(publisher, "b" * 64, "decision-b")
    assert new_version == "new-v2"



def test_target_snapshot_fails_closed_when_auth_credential_store_missing(monkeypatch, snapshot_key):
    publisher = SimpleNamespace(
        postback_url="https://old.example/callback",
        postback_method="POST",
        postback_auth_credential_ref="vault://cps/publisher-45",
        postback_auth_credential_version="credential-v3",
    )
    monkeypatch.delenv("CPS_POSTBACK_CREDENTIALS_FILE", raising=False)
    assert encrypt_target_snapshot(publisher, "a" * 64, "decision-auth-missing") is None



def test_target_snapshot_rejects_http_when_auth_is_configured(snapshot_key):
    publisher = SimpleNamespace(
        postback_url="http://old.example/callback",
        postback_method="POST",
        postback_auth_credential_ref="vault://cps/publisher-45",
        postback_auth_credential_version="credential-v3",
    )
    assert encrypt_target_snapshot(publisher, "a" * 64, "decision-http-auth") is None


def test_snapshot_key_parser_rejects_non_base64_characters(monkeypatch):
    valid_key = base64.urlsafe_b64encode(b"s" * 32).decode("ascii")
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION", "strict-v1")
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY", valid_key + "!!!")
    monkeypatch.delenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEYS", raising=False)
    assert _key_material() is None


def test_snapshot_keyring_parser_rejects_non_base64_characters(monkeypatch):
    import json

    valid_key = base64.urlsafe_b64encode(b"r" * 32).decode("ascii")
    monkeypatch.setenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION", "strict-v1")
    monkeypatch.setenv(
        "CPS_TARGET_SNAPSHOT_ENCRYPTION_KEYS",
        json.dumps({"strict-v1": valid_key + "!!!"}),
    )
    assert _key_material() is None


@pytest.mark.parametrize("suffix", ["!!!", "not-base64"])
def test_target_snapshot_rejects_non_base64_ciphertext(snapshot_key, suffix):
    publisher = SimpleNamespace(postback_url="https://old.example/callback", postback_method="GET")
    encrypted, version = encrypt_target_snapshot(publisher, "a" * 64, "decision-a")
    with pytest.raises(ValueError):
        decrypt_target_snapshot(encrypted + suffix, version, "decision-a")
