from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Tuple


def sha256_file(path: Path, chunk_size: int = 8 * 1024 * 1024) -> Tuple[str | None, str | None]:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest(), None
    except (OSError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # noqa: BLE001
        detail = f"{type(exc).__name__}: {exc}" if exc else "Unknown error"
        return None, detail
