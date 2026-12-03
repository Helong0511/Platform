"""CPS 下游目标配置的独立加密快照。"""
from __future__ import annotations

import base64
import json
import os
import secrets
from urllib.parse import urlsplit
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.services.cps_postback_credentials import (
    cps_postback_credential_fingerprint,
    resolve_cps_postback_auth_headers,
)


_KEY_ENV = "CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY"
_KEY_VERSION_ENV = "CPS_TARGET_SNAPSHOT_ENCRYPTION_KEY_VERSION"
_AAD_PREFIX = b"cps-target-snapshot:v1:"


def _key_material(requested_version: str | None = None) -> tuple[bytes, str] | None:
    """支持保留历史密钥版本；活动版本只用于新快照，旧版本仅用于解密。"""
    active_version = os.getenv(_KEY_VERSION_ENV, "v1").strip()
    ring_raw = os.getenv("CPS_TARGET_SNAPSHOT_ENCRYPTION_KEYS", "").strip()
    keys: dict[str, str] = {}
    if ring_raw:
        try:
            parsed = json.loads(ring_raw)
            if not isinstance(parsed, dict):
                return None
            keys = {str(k): str(v) for k, v in parsed.items()}
        except (TypeError, ValueError):
            return None
    else:
        single = os.getenv(_KEY_ENV, "").strip()
        if single:
            keys[active_version] = single
    version = requested_version or active_version
    encoded_key = keys.get(version)
    if not encoded_key or not version or len(version) > 32:
        return None
    try:
        key = base64.b64decode(encoded_key.encode("ascii"), altchars=b"-_", validate=True)
    except (ValueError, UnicodeEncodeError):
        return None
    if len(key) != 32:
        return None
    return key, version


def encrypt_target_snapshot(publisher: Any, target_fingerprint: str, idempotency_key: str) -> tuple[str, str] | None:
    """加密保存首次决策时的 URL、方法和模板版本；缺少独立密钥时 fail-closed。"""
    material = _key_material()
    if material is None or not idempotency_key:
        return None
    key, version = material
    auth_ref = str(getattr(publisher, "postback_auth_credential_ref", None) or "")
    auth_version = str(getattr(publisher, "postback_auth_credential_version", None) or "")
    if bool(auth_ref) != bool(auth_version):
        return None
    auth_fingerprint = ""
    if auth_ref:
        try:
            auth_headers = resolve_cps_postback_auth_headers(auth_ref, auth_version)
            auth_fingerprint = cps_postback_credential_fingerprint(auth_headers)
        except ValueError:
            return None
    snapshot = {
        "schema_version": 1,
        "target_config_version": str(target_fingerprint),
        "publisher_config_version": int(getattr(publisher, "cps_target_config_version", 1) or 1),
        "url": str(getattr(publisher, "postback_url", None) or ""),
        "method": str(getattr(publisher, "postback_method", None) or "GET").upper(),
        "success_check": str(getattr(publisher, "postback_success_check", None) or ""),
        "auth_credential_ref": auth_ref,
        "auth_credential_version": auth_version,
        "auth_credential_fingerprint": auth_fingerprint,
        "parameter_template_version": str(getattr(publisher, "postback_parameter_template_version", None) or "publisher-postback-v1"),
    }
    if not snapshot["url"] or snapshot["method"] not in {"GET", "POST"}:
        return None
    if auth_ref:
        parsed_target = urlsplit(snapshot["url"])
        if parsed_target.scheme.lower() != "https" or parsed_target.username or parsed_target.password:
            return None
    plaintext = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    nonce = secrets.token_bytes(12)
    aad = _AAD_PREFIX + idempotency_key.encode("ascii")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii"), version


def decrypt_target_snapshot(ciphertext: str, key_version: str, idempotency_key: str) -> dict[str, Any]:
    """解密并校验快照；密钥缺失、轮换错误或数据损坏均抛错，调用方必须停车。"""
    material = _key_material(key_version)
    if material is None:
        raise ValueError("CPS target snapshot encryption key version is unavailable")
    key, _resolved_version = material
    if not ciphertext or not idempotency_key:
        raise ValueError("CPS target snapshot is incomplete")
    try:
        packed = base64.b64decode(ciphertext.encode("ascii"), altchars=b"-_", validate=True)
        if len(packed) < 29:
            raise ValueError("CPS target snapshot ciphertext is truncated")
        plaintext = AESGCM(key).decrypt(
            packed[:12], packed[12:], _AAD_PREFIX + idempotency_key.encode("ascii")
        )
        snapshot = json.loads(plaintext.decode("utf-8"))
    except Exception as exc:
        raise ValueError("CPS target snapshot authentication failed") from exc
    if snapshot.get("schema_version") != 1:
        raise ValueError("unsupported CPS target snapshot schema")
    if not snapshot.get("url") or snapshot.get("method") not in {"GET", "POST"}:
        raise ValueError("CPS target snapshot has invalid delivery configuration")
    return snapshot
