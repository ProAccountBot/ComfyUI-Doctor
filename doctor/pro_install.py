from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .cache import link_or_copy
from .utils.hash import sha256_file
from .utils.runtime_paths import ensure_runtime_dirs, ensure_staging_subdir, get_doctor_cache_dir


def _safe_mkdir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _atomic_write(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = destination.with_suffix(destination.suffix + ".tmp")
    if temp_path.exists():
        temp_path.unlink()
    shutil.move(str(source), str(temp_path))
    os.replace(temp_path, destination)


def _download_with_resume(url: str, temp_path: Path, log: Callable[[str], None]) -> None:
    temp_path.parent.mkdir(parents=True, exist_ok=True)
    existing = temp_path.stat().st_size if temp_path.exists() else 0
    headers = {}
    if existing:
        headers["Range"] = f"bytes={existing}-"

    request = Request(url, headers=headers)
    with urlopen(request, timeout=60) as response:  # noqa: S310
        mode = "ab" if existing else "wb"
        with temp_path.open(mode) as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)


def _download_to_staging(url: str, log: Callable[[str], None]) -> Path:
    ensure_runtime_dirs()
    downloads_dir = ensure_staging_subdir(["downloads"])
    url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
    temp_path = downloads_dir / f"{url_hash}.part"
    final_path = downloads_dir / f"{url_hash}.download"
    if final_path.exists():
        return final_path
    _download_with_resume(url, temp_path, log)
    _atomic_write(temp_path, final_path)
    return final_path


def _store_in_cache(download_path: Path, digest: str) -> Path:
    cache_dir = get_doctor_cache_dir()
    cache_path = cache_dir / digest
    if cache_path.exists():
        download_path.unlink(missing_ok=True)
        return cache_path
    cache_dir.mkdir(parents=True, exist_ok=True)
    temp_path = cache_dir / f".{digest}.tmp"
    if temp_path.exists():
        temp_path.unlink()
    shutil.move(str(download_path), str(temp_path))
    os.replace(temp_path, cache_path)
    return cache_path


def download_file(
    url: str,
    dest: Path,
    *,
    expected_sha256: str | None = None,
    log: Callable[[str], None],
    retries: int = 3,
) -> None:
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            log(f"Downloading {url} (attempt {attempt})")
            download_path = _download_to_staging(url, log)
            digest, error = sha256_file(download_path)
            if error:
                download_path.unlink(missing_ok=True)
                raise RuntimeError(error)
            if expected_sha256 and digest != expected_sha256:
                download_path.unlink(missing_ok=True)
                raise RuntimeError("MODEL_SHA_MISMATCH")
            cache_path = _store_in_cache(download_path, expected_sha256 or digest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest.unlink()
            link_or_copy(cache_path, dest)
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            log(f"Download failed ({attempt}/{retries}): {exc}")
            time.sleep(min(2**attempt, 10))
    raise RuntimeError(str(last_error))


def download_models_parallel(
    items: Iterable[dict[str, Any]],
    *,
    concurrency: int,
    log: Callable[[str], None],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    lock = threading.Lock()

    def worker(item: dict[str, Any]) -> None:
        url = item["url"]
        target = Path(item["target_path"])
        expected_sha = item.get("sha256")
        download_file(url, target, expected_sha256=expected_sha, log=log)
        with lock:
            results.append(item)

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [executor.submit(worker, item) for item in items]
        for future in futures:
            future.result()
    return results


def pip_freeze() -> list[str]:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "freeze"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return []
        return result.stdout.strip().splitlines()
    except Exception:
        return []


def pip_install_requirements(folder: Path, log: Callable[[str], None]) -> list[str]:
    requirements = folder / "requirements.txt"
    if not requirements.exists():
        return []
    before = set(pip_freeze())
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", str(requirements)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        log(result.stdout)
        log(result.stderr)
        raise RuntimeError("PIP_INSTALL_FAILED")
    after = set(pip_freeze())
    diff = sorted(after - before)
    return diff


def git_clone_or_update(
    origin_url: str,
    folder: Path,
    *,
    commit: str | None,
    ref: str | None,
    log: Callable[[str], None],
) -> None:
    if not folder.exists():
        log(f"Cloning {origin_url} -> {folder}")
        result = subprocess.run(
            ["git", "clone", origin_url, str(folder)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("GIT_CLONE_FAILED")
    else:
        log(f"Updating {folder}")
        result = subprocess.run(
            ["git", "fetch", "--all"],
            cwd=str(folder),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("GIT_FETCH_FAILED")

    target = commit or ref
    if target:
        log(f"Checking out {target}")
        result = subprocess.run(
            ["git", "checkout", target],
            cwd=str(folder),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("GIT_CHECKOUT_FAILED")


def guess_folder_name(identifier: str | None) -> str | None:
    if not identifier:
        return None
    if "/" in identifier:
        return identifier.split("/")[-1]
    return identifier


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def is_same_repo(current: Path, origin_url: str) -> bool:
    config_path = current / ".git" / "config"
    if not config_path.exists():
        return False
    text = config_path.read_text(encoding="utf-8", errors="ignore")
    return origin_url in text


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme:
        return url
    return f"https://{url}"
