from __future__ import annotations

import os
from pathlib import Path
from typing import List


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def safe_basename(value: str) -> str:
    return Path(value).name


def _normalize_filename(value: str) -> str:
    if os.name == "nt":
        return value.lower()
    return value


def find_all_by_filename(root: Path, filename: str, max_results: int = 20) -> List[Path]:
    if not root.exists():
        return []
    normalized = _normalize_filename(filename)
    results: list[Path] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for entry in filenames:
            if _normalize_filename(entry) == normalized:
                results.append(Path(dirpath) / entry)
                if len(results) >= max_results:
                    return results
    return results
