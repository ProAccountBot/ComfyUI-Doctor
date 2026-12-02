from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Iterable


def _looks_like_plugin_root(path: Path) -> bool:
    return (
        (path / "doctor").is_dir()
        and (path / "web").is_dir()
        and (path / "__init__.py").exists()
    )


def get_plugin_root() -> Path:
    override = os.environ.get("COMFYUI_DOCTOR_ROOT")
    if override:
        candidate = Path(override).expanduser().resolve()
        if candidate.exists() and _looks_like_plugin_root(candidate):
            return candidate
    current = Path(__file__).resolve()
    for parent in [current] + list(current.parents):
        if _looks_like_plugin_root(parent):
            return parent
    raise RuntimeError("ComfyUI-Doctor plugin root not found")


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_runtime_dirs() -> None:
    get_doctor_cache_dir()
    get_doctor_leases_dir()
    get_doctor_protected_root()
    get_doctor_staging_root()
    get_doctor_staging_tmp_dir()


def get_doctor_cache_root() -> Path:
    return _ensure_dir(get_plugin_root() / ".doctor_cache")


def get_doctor_cache_dir() -> Path:
    return _ensure_dir(get_doctor_cache_root() / "cas")


def get_doctor_leases_dir() -> Path:
    return _ensure_dir(get_doctor_cache_root() / "leases")


def get_doctor_protected_root() -> Path:
    return _ensure_dir(get_doctor_cache_root() / "protected")


def get_doctor_protected_dir(package_id: str) -> Path:
    return _ensure_dir(get_doctor_protected_root() / package_id)


def get_doctor_staging_root() -> Path:
    return _ensure_dir(get_plugin_root() / ".doctor_staging")


def get_doctor_staging_tmp_dir() -> Path:
    return _ensure_dir(get_doctor_staging_root() / "tmp")


def mkdtemp_in_staging(prefix: str) -> Path:
    staging = get_doctor_staging_root()
    return Path(tempfile.mkdtemp(dir=staging, prefix=prefix))


def mkstemp_in_staging(prefix: str, suffix: str = "") -> Path:
    staging = get_doctor_staging_root()
    fd, name = tempfile.mkstemp(dir=staging, prefix=prefix, suffix=suffix)
    os.close(fd)
    return Path(name)


def ensure_staging_subdir(parts: Iterable[str]) -> Path:
    root = get_doctor_staging_root()
    path = root
    for part in parts:
        path = path / part
    return _ensure_dir(path)
