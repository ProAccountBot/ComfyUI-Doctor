from __future__ import annotations

import re
from pathlib import Path
from typing import Any

WINDOWS_ABS_RE = re.compile(r"^[a-zA-Z]:[\\/]")


def rewrite_workflow_paths(workflow: dict[str, Any], *, comfy_root: Path | None) -> dict[str, Any]:
    def rewrite_value(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: rewrite_value(val) for key, val in value.items()}
        if isinstance(value, list):
            return [rewrite_value(item) for item in value]
        if isinstance(value, str):
            return _rewrite_string(value, comfy_root)
        return value

    return rewrite_value(workflow)


def _rewrite_string(value: str, comfy_root: Path | None) -> str:
    cleaned = value.strip()
    if not cleaned:
        return value
    if "://" in cleaned:
        return value
    normalized = cleaned.replace("\\", "/")
    if comfy_root:
        root_norm = str(comfy_root).replace("\\", "/").rstrip("/")
        models_prefix = f"{root_norm}/models/"
        input_prefix = f"{root_norm}/input/"
        if normalized.startswith(models_prefix):
            return f"models/{normalized[len(models_prefix):]}"
        if normalized.startswith(input_prefix):
            return f"input/{normalized[len(input_prefix):]}"
    lowered = normalized.lower()
    models_marker = lowered.rfind("/models/")
    if models_marker != -1:
        return f"models/{normalized[models_marker + len('/models/'):]}"
    input_marker = lowered.rfind("/input/")
    if input_marker != -1:
        return f"input/{normalized[input_marker + len('/input/'):]}"
    if normalized.startswith(("models/", "input/")):
        return normalized
    if WINDOWS_ABS_RE.match(cleaned) or normalized.startswith("/"):
        return value
    return value
