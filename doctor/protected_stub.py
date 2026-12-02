from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

MAGIC = b"DOCTOR_PROTECTED_MODEL\n"
MAGIC_LEN = len(MAGIC)


def is_protected_stub(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            head = handle.read(MAGIC_LEN)
        return head == MAGIC
    except FileNotFoundError:
        return False
    except OSError:
        return False


def read_protected_stub(path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        head = handle.read(MAGIC_LEN)
        if head != MAGIC:
            raise ValueError("Not a protected model stub")
        payload = handle.read()
    try:
        decoded = payload.decode("utf-8")
        data = json.loads(decoded)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("Invalid protected model stub metadata") from exc
    if not isinstance(data, dict):
        raise ValueError("Invalid protected model stub metadata")
    return data


def write_protected_stub(path: Path, meta: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(meta, indent=2)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("wb") as handle:
        handle.write(MAGIC)
        handle.write(payload.encode("utf-8"))
    os.replace(temp_path, path)
