from __future__ import annotations

import importlib
import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Iterable

from .lease_dev import load_dev_lease, lease_key_bytes
from .protected_stub import is_protected_stub, read_protected_stub
from .utils.crypto import DEFAULT_SECRET, MAGIC, MAGIC_V1, decrypt_file
from .utils.runtime_paths import (
    get_doctor_leases_dir,
    get_doctor_protected_dir,
    get_doctor_protected_root,
    get_doctor_staging_tmp_dir,
)

logger = logging.getLogger(__name__)

TMP_TTL_SECONDS = 30 * 60
_LOCKS: dict[tuple[str, str], Lock] = {}
_LOCKS_GUARD = Lock()
_PATCHED = False
_MAX_SAFETENSORS_HEADER = 100 * 1024 * 1024
_ENC_CACHE: dict[Path, tuple[bytes, str]] = {}
_ENC_CACHE_GUARD = Lock()


class RuntimePatchError(RuntimeError):
    pass


def _load_module(name: str) -> Any | None:
    try:
        existing = sys.modules.get(name)
        if existing is not None:
            return existing
        return importlib.import_module(name)
    except Exception:
        logger.exception("Failed to import module %s for protected runtime patches", name)
        return None


def looks_like_doctor_encrypted(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            header = handle.read(32)
    except OSError:
        return False
    if header.startswith(MAGIC) or header.startswith(MAGIC_V1):
        return True
    return header.startswith(b"COMFYUI_DOCTOR")


def _cache_enc_meta(enc_path: Path, key_bytes: bytes, original_name: str) -> None:
    with _ENC_CACHE_GUARD:
        _ENC_CACHE[enc_path] = (key_bytes, original_name)


def _get_cached_enc_meta(enc_path: Path) -> tuple[bytes, str] | None:
    with _ENC_CACHE_GUARD:
        return _ENC_CACHE.get(enc_path)


def _get_lock(key: tuple[str, str]) -> Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = Lock()
            _LOCKS[key] = lock
        return lock


def _cleanup_tmp_dir(tmp_dir: Path) -> None:
    if not tmp_dir.exists():
        return
    now = time.time()
    for path in tmp_dir.iterdir():
        if path.is_dir():
            continue
        age = now - path.stat().st_mtime
        if age < TMP_TTL_SECONDS:
            continue
        try:
            path.unlink()
        except OSError:
            try:
                deferred = path.with_suffix(path.suffix + ".delete_later")
                os.replace(path, deferred)
            except OSError:
                continue


def _fsync_file(path: Path) -> None:
    try:
        with path.open("r+b") as handle:
            try:
                handle.flush()
            except OSError as exc:
                logger.warning("[DoctorProtected] fsync flush failed for %s: %s", path, exc)
                return
            try:
                os.fsync(handle.fileno())
            except OSError as exc:
                logger.warning("[DoctorProtected] fsync failed for %s: %s", path, exc)
    except OSError as exc:
        logger.warning("[DoctorProtected] fsync open failed for %s: %s", path, exc)


def _safe_original_name(meta: dict[str, Any], fallback: Path) -> str:
    original_name = Path(str(meta.get("original_relative_path") or fallback.name)).name
    original_path = Path(original_name)
    suffix = original_path.suffix or fallback.suffix
    stem = original_path.stem if suffix else original_path.name
    return f"{stem}{suffix}"


def _validate_safetensors(path: Path) -> None:
    size = path.stat().st_size
    if size < 1024 * 1024:
        raise RuntimeError("Decrypted file is not valid safetensors (key mismatch or corrupt cache)")
    with path.open("rb") as handle:
        header = handle.read(8)
        if len(header) != 8:
            raise RuntimeError("Decrypted file is not valid safetensors (key mismatch or corrupt cache)")
        header_len = int.from_bytes(header, "little")
    if header_len <= 0 or header_len > size - 8 or header_len > _MAX_SAFETENSORS_HEADER:
        raise RuntimeError("Decrypted file is not valid safetensors (key mismatch or corrupt cache)")


def _decrypt_to_tmp(
    enc_path: Path,
    key_bytes: bytes,
    *,
    name_hint: str,
    suffix: str,
) -> Path:
    tmp_dir = get_doctor_staging_tmp_dir()
    _cleanup_tmp_dir(tmp_dir)
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=tmp_dir,
        prefix="doctor_",
        suffix=suffix,
    )
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    tmp_partial = tmp_path.with_suffix(tmp_path.suffix + ".partial")
    logger.debug(
        "[DoctorProtected] decrypting %s to %s (partial %s, hint %s)",
        enc_path,
        tmp_path,
        tmp_partial,
        name_hint,
    )
    success = False
    try:
        try:
            decrypt_file(enc_path, tmp_partial, secret=key_bytes)
        except Exception as exc:  # noqa: BLE001
            raise RuntimePatchError(f"Failed to decrypt protected model (decrypt): {exc}") from exc
        _fsync_file(tmp_partial)
        try:
            if tmp_path.suffix == ".safetensors":
                _validate_safetensors(tmp_partial)
        except Exception as exc:  # noqa: BLE001
            raise RuntimePatchError(f"Failed to decrypt protected model (validate): {exc}") from exc
        try:
            os.replace(tmp_partial, tmp_path)
        except Exception as exc:  # noqa: BLE001
            raise RuntimePatchError(f"Failed to decrypt protected model (rename): {exc}") from exc
        success = True
        return tmp_path
    finally:
        tmp_partial.unlink(missing_ok=True)
        if not success:
            tmp_path.unlink(missing_ok=True)


def _resolve_stub_meta(path: Path) -> tuple[Path, bytes, str]:
    meta = read_protected_stub(path)
    package_id = str(meta.get("package_id") or "")
    sha = str(meta.get("sha256") or "")
    if not package_id or not sha:
        raise RuntimeError("Protected weights missing")
    lease = load_dev_lease(package_id)
    if not lease or not lease.active:
        logger.warning("[DoctorProtected] lease expired for %s", package_id)
        raise RuntimeError("Истек срок действия подписки")
    try:
        key_bytes = lease_key_bytes(lease)
    except ValueError as exc:
        logger.warning("[DoctorProtected] invalid lease key for %s: %s", package_id, exc)
        raise RuntimeError("Invalid lease key format") from exc
    enc_path = get_doctor_protected_dir(package_id) / f"{sha}.enc"
    if not enc_path.exists():
        raise RuntimeError(f"Protected weights missing: {sha}")
    original_name = _safe_original_name(meta, path)
    _cache_enc_meta(enc_path, key_bytes, original_name)
    return enc_path, key_bytes, original_name


def resolve_protected_path(path: str | Path) -> str:
    if not path:
        return str(path)
    candidate = Path(path)
    if not candidate.exists():
        return str(path)
    if not is_protected_stub(candidate):
        return str(path)
    enc_path, _key_bytes, _original_name = _resolve_stub_meta(candidate)
    return str(enc_path)


def _patch_full_path_helpers(folder_paths: Any) -> list[tuple[str, int, int]]:
    patched: list[tuple[str, int, int]] = []

    def wrap(func: Callable[..., Any]) -> Callable[..., Any]:
        if getattr(func, "__doctor_patched__", False):
            return func

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            resolved = func(*args, **kwargs)
            if not resolved:
                return resolved
            return resolve_protected_path(resolved)

        wrapper.__doctor_patched__ = True  # type: ignore[attr-defined]
        return wrapper

    candidates: Iterable[str] = [
        name for name in dir(folder_paths) if name.startswith("get_full_path")
    ]
    for name in candidates:
        attr = getattr(folder_paths, name, None)
        if callable(attr):
            wrapped = wrap(attr)
            if wrapped is not attr:
                patched.append((name, id(attr), id(wrapped)))
            setattr(folder_paths, name, wrapped)
    return patched


def install_runtime_patches() -> bool:
    global _PATCHED
    if _PATCHED:
        return True
    if os.environ.get("COMFYUI_DOCTOR_SKIP_RUNTIME_PATCH"):
        return False
    patched_any = False
    folder_paths = _load_module("folder_paths")
    if folder_paths is None:
        logger.debug("[DoctorProtected] folder_paths module not found; skipping runtime patches")
        return False

    logger.info(
        "[DoctorProtected] patching folder_paths (%s, id=%s)",
        getattr(folder_paths, "__file__", "unknown"),
        id(folder_paths),
    )
    patched_helpers = _patch_full_path_helpers(folder_paths)
    for name, before_id, after_id in patched_helpers:
        logger.info(
            "[DoctorProtected] patched folder_paths.%s (%s, id=%s) %s -> %s",
            name,
            getattr(folder_paths, "__file__", "unknown"),
            id(folder_paths),
            before_id,
            after_id,
        )
    patched_any = True

    comfy_utils = _load_module("comfy.utils")
    if comfy_utils is None:
        logger.debug("[DoctorProtected] comfy.utils module not found; skipping load_torch_file patch")
    elif hasattr(comfy_utils, "load_torch_file"):
        original_load_torch_file: Callable[..., Any] = comfy_utils.load_torch_file

        def patched_load_torch_file(path: str, *args: Any, **kwargs: Any) -> Any:
            if not path:
                return original_load_torch_file(path, *args, **kwargs)
            source_path = Path(path)
            if not source_path.exists():
                return original_load_torch_file(path, *args, **kwargs)

            decrypt_source = source_path
            decrypt_key: bytes | None = None
            original_name: str | None = None
            if is_protected_stub(source_path):
                decrypt_source, decrypt_key, original_name = _resolve_stub_meta(source_path)
            elif source_path.suffix == ".enc" or looks_like_doctor_encrypted(source_path):
                cached = _get_cached_enc_meta(source_path)
                if cached:
                    decrypt_key, original_name = cached

                protected_root = get_doctor_protected_root()
                try:
                    relative = source_path.relative_to(protected_root)
                except ValueError:
                    relative = None
                if decrypt_key is None and relative and relative.parts:
                    package_id = relative.parts[0]
                    lease = load_dev_lease(package_id)
                    if lease and lease.active:
                        try:
                            decrypt_key = lease_key_bytes(lease)
                        except ValueError as exc:
                            logger.warning(
                                "[DoctorProtected] invalid lease key for %s: %s", package_id, exc
                            )
                if original_name is None:
                    original_name = source_path.name
            else:
                return original_load_torch_file(path, *args, **kwargs)

            suffix = Path(original_name or source_path.name).suffix
            tmp_path: Path | None = None
            try:
                if decrypt_key is not None:
                    tmp_path = _decrypt_to_tmp(
                        decrypt_source,
                        decrypt_key,
                        name_hint=original_name or source_path.name,
                        suffix=suffix,
                    )
                else:
                    candidates: list[bytes] = []
                    leases_dir = get_doctor_leases_dir()
                    if leases_dir.exists():
                        for lease_path in leases_dir.glob("*.json"):
                            lease = load_dev_lease(lease_path.stem)
                            if lease and lease.active:
                                try:
                                    candidates.append(lease_key_bytes(lease))
                                except ValueError:
                                    continue
                    candidates.append(DEFAULT_SECRET)
                    last_error: Exception | None = None
                    for candidate_key in candidates:
                        try:
                            tmp_path = _decrypt_to_tmp(
                                decrypt_source,
                                candidate_key,
                                name_hint=original_name or source_path.name,
                                suffix=suffix,
                            )
                            last_error = None
                            break
                        except RuntimePatchError as exc:
                            last_error = exc
                    if last_error is not None:
                        raise last_error

                return original_load_torch_file(str(tmp_path), *args, **kwargs)
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except PermissionError:
                        logger.warning(
                            "[DoctorProtected] failed to remove temporary decrypted file %s",
                            tmp_path,
                        )

        if not getattr(original_load_torch_file, "__doctor_patched__", False):
            patched_load_torch_file.__doctor_patched__ = True  # type: ignore[attr-defined]
            comfy_utils.load_torch_file = patched_load_torch_file
            patched_any = True
            logger.info(
                "[DoctorProtected] patched comfy.utils.load_torch_file (%s, id=%s) %s -> %s",
                getattr(comfy_utils, "__file__", "unknown"),
                id(comfy_utils),
                id(original_load_torch_file),
                id(comfy_utils.load_torch_file),
            )

    safetensors_torch = _load_module("safetensors.torch")
    if safetensors_torch is None:
        logger.debug(
            "[DoctorProtected] safetensors.torch module not found; skipping load_file patch"
        )
    elif hasattr(safetensors_torch, "load_file"):
        original_load_file: Callable[..., Any] = safetensors_torch.load_file

        def patched_load_file(path: str, *args: Any, **kwargs: Any) -> Any:
            if path and is_protected_stub(Path(path)):
                raise RuntimeError(
                    "Protected model stub passed to safetensors loader; runtime patch not installed."
                )
            return original_load_file(path, *args, **kwargs)

        if not getattr(original_load_file, "__doctor_patched__", False):
            patched_load_file.__doctor_patched__ = True  # type: ignore[attr-defined]
            safetensors_torch.load_file = patched_load_file
            patched_any = True
            logger.info(
                "[DoctorProtected] patched safetensors.torch.load_file (%s, id=%s) %s -> %s",
                getattr(safetensors_torch, "__file__", "unknown"),
                id(safetensors_torch),
                id(original_load_file),
                id(safetensors_torch.load_file),
            )

    safetensors_module = _load_module("safetensors")
    if safetensors_module is None:
        logger.debug(
            "[DoctorProtected] safetensors module not found; skipping safe_open patch"
        )
    elif hasattr(safetensors_module, "safe_open"):
        original_safe_open: Callable[..., Any] = safetensors_module.safe_open

        def patched_safe_open(path: str, *args: Any, **kwargs: Any) -> Any:
            if path and is_protected_stub(Path(path)):
                raise RuntimeError(
                    "Protected model stub passed to safetensors loader; runtime patch not installed."
                )
            return original_safe_open(path, *args, **kwargs)

        if not getattr(original_safe_open, "__doctor_patched__", False):
            patched_safe_open.__doctor_patched__ = True  # type: ignore[attr-defined]
            safetensors_module.safe_open = patched_safe_open
            patched_any = True
            logger.info(
                "[DoctorProtected] patched safetensors.safe_open (%s, id=%s) %s -> %s",
                getattr(safetensors_module, "__file__", "unknown"),
                id(safetensors_module),
                id(original_safe_open),
                id(safetensors_module.safe_open),
            )

    if patched_any:
        _PATCHED = True
        logger.info("ComfyUI-Doctor protected runtime patches installed")
    return patched_any
