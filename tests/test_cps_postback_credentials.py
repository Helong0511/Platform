"""CPS Postback 认证凭据文件权限、版本与 Header 校验测试。"""
import json
import os

import pytest

from app.services.cps_postback_credentials import (
    cps_postback_credential_fingerprint,
    resolve_cps_postback_auth_headers,
)


def _write_store(tmp_path, document):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_resolves_exact_credential_version_without_logging_secret(tmp_path, monkeypatch):
    path = _write_store(tmp_path, {
        "vault://publisher/7": {
            "v2": {"headers": {"Authorization": "Bearer secret-v2"}}
        }
    })
    monkeypatch.setenv("CPS_POSTBACK_CREDENTIALS_FILE", str(path))
    headers = resolve_cps_postback_auth_headers("vault://publisher/7", "v2")
    assert headers == {"Authorization": "Bearer secret-v2"}
    assert len(cps_postback_credential_fingerprint(headers)) == 64
    with pytest.raises(ValueError):
        resolve_cps_postback_auth_headers("vault://publisher/7", "v1")


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permission semantics")
def test_rejects_group_or_world_readable_credential_file(tmp_path, monkeypatch):
    path = _write_store(tmp_path, {"ref": {"v1": {"headers": {"X-Api-Key": "secret"}}}})
    path.chmod(0o644)
    monkeypatch.setenv("CPS_POSTBACK_CREDENTIALS_FILE", str(path))
    with pytest.raises(ValueError, match="permissions"):
        resolve_cps_postback_auth_headers("ref", "v1")


def test_rejects_unsafe_header_names_and_duplicate_case_variants(tmp_path, monkeypatch):
    path = _write_store(tmp_path, {
        "ref": {"v1": {"headers": {"Host": "evil.example"}}}
    })
    monkeypatch.setenv("CPS_POSTBACK_CREDENTIALS_FILE", str(path))
    with pytest.raises(ValueError):
        resolve_cps_postback_auth_headers("ref", "v1")

    path = _write_store(tmp_path, {
        "ref": {"v1": {"headers": {"Authorization": "Bearer a", "authorization": "Bearer b"}}}
    })
    monkeypatch.setenv("CPS_POSTBACK_CREDENTIALS_FILE", str(path))
    with pytest.raises(ValueError):
        resolve_cps_postback_auth_headers("ref", "v1")


def test_rejects_header_injection_control_characters(tmp_path, monkeypatch):
    path = _write_store(tmp_path, {
        "ref": {"v1": {"headers": {"X-Api-Key": "secret\\r\\nInjected: yes"}}}
    })
    monkeypatch.setenv("CPS_POSTBACK_CREDENTIALS_FILE", str(path))
    with pytest.raises(ValueError):
        resolve_cps_postback_auth_headers("ref", "v1")



def test_same_reference_version_content_change_changes_fingerprint(tmp_path, monkeypatch):
    path = _write_store(tmp_path, {
        "ref": {"v1": {"headers": {"Authorization": "Bearer original"}}}
    })
    monkeypatch.setenv("CPS_POSTBACK_CREDENTIALS_FILE", str(path))
    original = cps_postback_credential_fingerprint(
        resolve_cps_postback_auth_headers("ref", "v1")
    )
    path.write_text(json.dumps({
        "ref": {"v1": {"headers": {"Authorization": "Bearer replaced"}}}
    }), encoding="utf-8")
    path.chmod(0o600)
    replaced = cps_postback_credential_fingerprint(
        resolve_cps_postback_auth_headers("ref", "v1")
    )
    assert original != replaced
