from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

WINDOWS_ABS_RE = re.compile(r"^[a-zA-Z]:[\\/]")


def normalize_relative_path(value: str) -> str:
    if not value:
        return ""
    normalized = value.replace("\\", "/")
    normalized = re.sub(r"/+$", "", normalized)
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith("/"):
        normalized = normalized[1:]
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        return ""
    return "/".join(parts)


def normalize_input_path(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    path = urlparse(cleaned).path if "://" in cleaned else cleaned
    path = path.replace("\\", "/")
    marker = _strip_after_marker(path, "input")
    if marker is not None:
        return normalize_relative_path(marker)
    if WINDOWS_ABS_RE.match(cleaned) or path.startswith("/"):
        return Path(path).name
    return normalize_relative_path(path)


def normalize_model_path(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    path = urlparse(cleaned).path if "://" in cleaned else cleaned
    path = path.replace("\\", "/")
    marker = _strip_after_marker(path, "models")
    if marker is not None:
        return normalize_relative_path(marker)
    if WINDOWS_ABS_RE.match(cleaned) or path.startswith("/"):
        return Path(path).name
    return normalize_relative_path(path)


def safe_relative_path(value: str) -> str:
    normalized = normalize_relative_path(value)
    if not normalized:
        raise ValueError("Invalid relative path")
    return normalized


def _strip_after_marker(path: str, marker: str) -> str | None:
    token = f"{marker}/"
    index = path.lower().rfind(token)
    if index == -1:
        return None
    return path[index + len(token) :]
