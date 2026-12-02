from __future__ import annotations

import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .utils.runtime_paths import get_doctor_leases_dir

LEASE_DATE_FORMAT = "%d.%m.%Y,%H:%M"


@dataclass
class DevLease:
    provider: str
    package_id: str
    expires_at: str
    expires_at_unix: int
    key: str

    @property
    def active(self) -> bool:
        return self.expires_at_unix > int(time.time())

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "package_id": self.package_id,
            "expires_at": self.expires_at,
            "expires_at_unix": self.expires_at_unix,
            "key": self.key,
        }


def _parse_expires_at(value: str) -> int | None:
    try:
        parsed = datetime.strptime(value, LEASE_DATE_FORMAT)
    except ValueError:
        return None
    try:
        return int(parsed.timestamp())
    except OSError:
        return None


def _normalize_key(value: str) -> str:
    cleaned = value.strip().lower().replace(" ", "")
    if len(cleaned) % 2 != 0:
        raise ValueError("Invalid key length")
    try:
        bytes.fromhex(cleaned)
    except ValueError as exc:
        raise ValueError("Invalid key format") from exc
    return cleaned


def _lease_path(package_id: str) -> Path:
    safe_id = package_id.strip()
    return get_doctor_leases_dir() / f"{safe_id}.json"


def load_dev_lease(package_id: str) -> DevLease | None:
    path = _lease_path(package_id)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(payload, dict):
        return None
    expires_at = str(payload.get("expires_at") or "")
    expires_at_unix = payload.get("expires_at_unix")
    if not isinstance(expires_at_unix, int):
        expires_at_unix = _parse_expires_at(expires_at) or 0
    key = str(payload.get("key") or "")
    if not key:
        return None
    return DevLease(
        provider=str(payload.get("provider") or "dev"),
        package_id=str(payload.get("package_id") or package_id),
        expires_at=expires_at,
        expires_at_unix=int(expires_at_unix),
        key=key,
    )


def save_dev_lease(package_id: str, *, expires_at: str, key: str) -> DevLease:
    expires_at_unix = _parse_expires_at(expires_at)
    if expires_at_unix is None:
        raise ValueError("Invalid expires_at format")
    normalized_key = _normalize_key(key)
    lease = DevLease(
        provider="dev",
        package_id=package_id,
        expires_at=expires_at,
        expires_at_unix=expires_at_unix,
        key=normalized_key,
    )
    path = _lease_path(package_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(".tmp")
    temp_path.write_text(json.dumps(lease.to_dict(), indent=2), encoding="utf-8")
    os.replace(temp_path, path)
    return lease


def ensure_dev_lease(package_id: str) -> DevLease:
    lease = load_dev_lease(package_id)
    if lease:
        return lease
    now = int(time.time())
    expired_at = datetime.fromtimestamp(now - 3600).strftime(LEASE_DATE_FORMAT)
    key = secrets.token_hex(32)
    return save_dev_lease(package_id, expires_at=expired_at, key=key)


def lease_key_bytes(lease: DevLease) -> bytes:
    return bytes.fromhex(lease.key)
