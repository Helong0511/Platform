"""CPS Postback 认证凭据只读解析器。

凭据明文仅保存在独立权限受限文件中；数据库和加密目标快照只保存引用、版本与内容指纹。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any


_CREDENTIAL_FILE_ENV = "CPS_POSTBACK_CREDENTIALS_FILE"
_MAX_FILE_BYTES = 1024 * 1024
_MAX_HEADERS = 16
_MAX_HEADER_VALUE_LENGTH = 8192
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_BLOCKED_HEADERS = {
    "connection",
    "content-length",
    "host",
    "keep-alive",
    "location",
    "proxy-authorization",
    "proxy-authenticate",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "cookie",
    "set-cookie",
}


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate credential JSON key")
        result[key] = value
    return result


def _credential_file_path() -> Path:
    raw_path = os.getenv(_CREDENTIAL_FILE_ENV, "").strip()
    if not raw_path:
        raise ValueError("CPS postback credential store is not configured")
    path = Path(raw_path).expanduser()
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("CPS postback credential store path is invalid")
    try:
        resolved = path.resolve(strict=True)
        normalized = Path(os.path.abspath(path))
        if resolved != normalized:
            raise ValueError("CPS postback credential store path contains symlinks")
        info = resolved.stat()
    except (OSError, RuntimeError) as exc:
        raise ValueError("CPS postback credential store is unavailable") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_size > _MAX_FILE_BYTES:
        raise ValueError("CPS postback credential store file is invalid")
    if os.name != "nt":
        mode = stat.S_IMODE(info.st_mode)
        if mode & 0o077 or not mode & 0o400:
            raise ValueError("CPS postback credential store permissions must be owner-only")
    return resolved




def _read_credential_document(path: Path) -> dict[str, Any]:
    """以 no-follow 文件描述符读取，避免 stat/read 之间的符号链接替换竞态。"""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(str(path), flags)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_size > _MAX_FILE_BYTES:
                raise ValueError("CPS postback credential store file is invalid")
            if os.name != "nt":
                mode = stat.S_IMODE(info.st_mode)
                if mode & 0o077 or not mode & 0o400:
                    raise ValueError("CPS postback credential store permissions must be owner-only")
            raw = stream.read(_MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise ValueError("CPS postback credential store cannot be opened safely") from exc
    if len(raw) > _MAX_FILE_BYTES:
        raise ValueError("CPS postback credential store file is too large")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("CPS postback credential store cannot be parsed") from exc
    if not isinstance(document, dict):
        raise ValueError("CPS postback credential store schema is invalid")
    return document

def resolve_cps_postback_auth_headers(credential_ref: str, credential_version: str) -> dict[str, str]:
    """按不可变引用/版本解析 HTTP Header；不支持 URL query 或明文回退。"""
    ref = str(credential_ref or "").strip()
    version = str(credential_version or "").strip()
    if not ref or len(ref) > 128 or not version or len(version) > 64:
        raise ValueError("CPS postback credential reference/version is invalid")

    path = _credential_file_path()
    document = _read_credential_document(path)

    ref_entry = document.get(ref)
    if not isinstance(ref_entry, dict):
        raise ValueError("CPS postback credential reference/version is unavailable")
    version_entry = ref_entry.get(version)
    if not isinstance(version_entry, dict):
        raise ValueError("CPS postback credential reference/version is unavailable")
    headers = version_entry.get("headers")
    if not isinstance(headers, dict) or not headers or len(headers) > _MAX_HEADERS:
        raise ValueError("CPS postback credential headers are invalid")

    validated: dict[str, str] = {}
    seen_names: set[str] = set()
    for name, value in headers.items():
        if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
            raise ValueError("CPS postback credential header name is invalid")
        normalized_name = name.lower()
        if normalized_name in _BLOCKED_HEADERS or normalized_name in seen_names:
            raise ValueError("CPS postback credential header is not allowed")
        seen_names.add(normalized_name)
        if not isinstance(value, str) or not value or value != value.strip() or len(value) > _MAX_HEADER_VALUE_LENGTH:
            raise ValueError("CPS postback credential header value is invalid")
        if any(char in value for char in ("\r", "\n", "\x00")):
            raise ValueError("CPS postback credential header value is invalid")
        validated[name] = value
    return validated


def cps_postback_credential_fingerprint(headers: dict[str, str]) -> str:
    """计算认证 Header 内容指纹；只保存摘要，不保存认证值。"""
    canonical = json.dumps(
        {str(name): str(value) for name, value in sorted(headers.items(), key=lambda item: item[0].lower())},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
