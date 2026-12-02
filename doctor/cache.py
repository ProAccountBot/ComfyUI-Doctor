from __future__ import annotations

import os
import shutil
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .utils.hash import sha256_file


@dataclass(frozen=True)
class InstallResult:
    mode: str
    target_path: Path


def verify_target_fast(
    target_path: Path,
    expected_sha: str,
    expected_size: int | None,
    cache_blob: Path | None = None,
) -> bool:
    if not target_path.exists():
        return False
    if cache_blob and cache_blob.exists():
        try:
            if os.path.samefile(cache_blob, target_path):
                return True
        except OSError:
            pass
    if expected_size is not None and target_path.stat().st_size != expected_size:
        return False
    digest, error = sha256_file(target_path)
    if error:
        return False
    return digest == expected_sha


def link_or_copy(cache_blob: Path, target_path: Path) -> InstallResult:
    try:
        os.link(cache_blob, target_path)
        return InstallResult(mode="hardlink", target_path=target_path)
    except OSError:
        pass
    try:
        os.symlink(cache_blob, target_path)
        return InstallResult(mode="symlink", target_path=target_path)
    except OSError:
        shutil.copy2(cache_blob, target_path)
        return InstallResult(mode="copy", target_path=target_path)


def ensure_cache_blob(
    zip_path: Path,
    sha: str,
    cache_dir: Path,
    *,
    member_name: str | None = None,
    expected_size: int | None = None,
    progress_callback: Callable[[int], None] | None = None,
    cancel_check: Callable[[], None] | None = None,
    lock_map: dict[str, threading.Lock] | None = None,
    lock_guard: threading.Lock | None = None,
) -> Path:
    cache_path = cache_dir / sha
    if cache_path.exists():
        return cache_path
    lock = None
    if lock_map is not None:
        guard = lock_guard or threading.Lock()
        with guard:
            lock = lock_map.setdefault(sha, threading.Lock())
    if lock:
        lock.acquire()
    try:
        if cache_path.exists():
            return cache_path
        cache_dir.mkdir(parents=True, exist_ok=True)
        member_name = member_name or f"cas/{sha}"
        temp_path = cache_dir / f".{sha}.tmp"
        if temp_path.exists():
            temp_path.unlink()
        with zipfile.ZipFile(zip_path, "r") as zipf:
            if cancel_check:
                cancel_check()
            info = zipf.getinfo(member_name)
            if expected_size is not None and info.file_size != expected_size:
                raise RuntimeError(f"CAS_SIZE_MISMATCH:{sha}")
            with zipf.open(info, "r") as source, temp_path.open("wb") as dest:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    dest.write(chunk)
                    if progress_callback:
                        progress_callback(dest.tell())
        if cancel_check:
            cancel_check()
        os.replace(temp_path, cache_path)
        return cache_path
    finally:
        if lock:
            lock.release()
