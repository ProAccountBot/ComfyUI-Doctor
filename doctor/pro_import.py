from __future__ import annotations

import asyncio
import base64
import binascii
import gzip
import hashlib
import json
import os
import shutil
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .preflight import detect_comfy_root, get_env_fingerprint, run_preflight
from .cache import ensure_cache_blob, link_or_copy, verify_target_fast
from .pro_doctorfile import DoctorCryptoError, _safe_extract, decrypt_and_extract, load_package
from .pro_doctorfile import load_package_from_zip
from .pro_install import (
    download_models_parallel,
    git_clone_or_update,
    pip_install_requirements,
)
from .lease_dev import ensure_dev_lease, lease_key_bytes, load_dev_lease
from .protected_stub import is_protected_stub, write_protected_stub
from .utils.crypto import MAGIC as DOCTOR_MAGIC, MAGIC_V1 as DOCTOR_MAGIC_V1, decrypt_file, encrypt_file
from .utils.hash import sha256_file
from .utils.paths import safe_relative_path
from .utils.runtime_paths import (
    ensure_runtime_dirs,
    get_doctor_cache_dir,
    get_doctor_protected_dir,
    ensure_staging_subdir,
    mkdtemp_in_staging,
    mkstemp_in_staging,
)
from .utils.workflow_paths import rewrite_workflow_paths

JOB_TTL_SECONDS = 30 * 60
MAX_RECOVERY_SIZE = 200 * 1024 * 1024
MAX_BASE64_SAMPLE = 256 * 1024
MAX_MAGIC_SCAN = 4096


@dataclass
class JobState:
    job_id: str
    created_at: float
    phase: str = "pending"
    percent: int = 0
    logs: list[str] = field(default_factory=list)
    done: bool = False
    error: str | None = None
    result: dict[str, Any] | None = None
    cancel_requested: bool = False
    temp_dir: Path | None = None
    current_item_name: str | None = None
    current_item_percent: int | None = None
    structure_preview: list[str] | None = None
    cleanup_paths: list[Path] | None = None

    def log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        entry = f"[{timestamp}] {message}"
        self.logs.append(entry)
        if len(self.logs) > 200:
            self.logs = self.logs[-200:]


JOBS: dict[str, JobState] = {}
JOBS_LOCK = asyncio.Lock()


def _cleanup_jobs() -> None:
    now = time.time()
    expired = [job_id for job_id, job in JOBS.items() if now - job.created_at > JOB_TTL_SECONDS]
    for job_id in expired:
        job = JOBS.pop(job_id, None)
        if job and job.temp_dir:
            shutil.rmtree(job.temp_dir, ignore_errors=True)
        if job and job.cleanup_paths:
            for path in job.cleanup_paths:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)


def _add_issue(issues: list[dict[str, Any]], code: str, severity: str, detail: str, fixable: bool) -> None:
    issues.append({"code": code, "severity": severity, "detail": detail, "fixable": fixable})


def _compare_env(package_env: dict[str, Any], meta: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    current = get_env_fingerprint()
    env_compare = {
        "python": {
            "package": package_env.get("python"),
            "current": current.get("python"),
        },
        "torch": {
            "package": (package_env.get("torch") or {}).get("version"),
            "current": (current.get("torch") or {}).get("version"),
        },
        "cuda": {
            "package": (package_env.get("torch") or {}).get("cuda_version"),
            "current": (current.get("torch") or {}).get("cuda_version"),
        },
        "gpu_name": {
            "package": (package_env.get("torch") or {}).get("gpu_name"),
            "current": (current.get("torch") or {}).get("gpu_name"),
        },
        "vram": {
            "package": (package_env.get("torch") or {}).get("vram_total_gb"),
            "current": (current.get("torch") or {}).get("vram_total_gb"),
        },
        "os": {
            "package": (package_env.get("platform") or {}).get("name"),
            "current": (current.get("platform") or {}).get("name"),
        },
        "doctor_version": {
            "package": meta.get("doctor_version"),
            "current": None,
        },
    }

    issues: list[dict[str, Any]] = []
    if env_compare["torch"]["package"] and env_compare["torch"]["current"]:
        if env_compare["torch"]["package"] != env_compare["torch"]["current"]:
            _add_issue(issues, "ENV_MISMATCH_WARN", "warn", "Torch version differs", False)
    if env_compare["cuda"]["package"] and env_compare["cuda"]["current"]:
        if env_compare["cuda"]["package"] != env_compare["cuda"]["current"]:
            _add_issue(issues, "ENV_MISMATCH_WARN", "warn", "CUDA version differs", False)
    return env_compare, issues


def _find_comfy_root() -> Path | None:
    info = detect_comfy_root()
    if info.get("detected"):
        return Path(info["path"])
    return None


def build_plan(package: dict[str, Any], *, verify_hashes: bool = False) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    lockfile = package["lockfile"]
    inputs_manifest = package["inputs_manifest"]
    models_manifest = {
        (entry.get("filename"), entry.get("target_dir")): entry
        for entry in package["models_manifest"]
    }
    nodes_manifest = package["nodes"]
    nodes_files_manifest = package.get("nodes_files_manifest", [])

    env_compare, env_issues = _compare_env(package["env"], package.get("meta", {}))
    issues.extend(env_issues)

    preflight = run_preflight()
    system_deps = []
    for dep in lockfile.get("system_deps", []):
        if dep.get("name") == "ffmpeg" and not preflight.get("ffmpeg", {}).get("ok"):
            _add_issue(issues, "FFMPEG_MISSING", "warn", "ffmpeg not found", False)
        system_deps.append(dep)

    comfy_root = _find_comfy_root()
    structure_preview = _structure_preview_from_package(package)
    models_plan = []
    if comfy_root:
        for artifact in lockfile.get("artifacts", []):
            filename = artifact.get("filename")
            target_dir = artifact.get("target_dir")
            if not filename or not target_dir:
                continue
            target_path = comfy_root / target_dir / filename
            status = "OK" if target_path.exists() else "MISSING"
            sha256 = artifact.get("sha256")
            if verify_hashes and target_path.exists() and sha256:
                digest, error = sha256_file(target_path)
                if error:
                    status = "HASH_ERROR"
                elif digest != sha256:
                    status = "SHA_MISMATCH"
                    _add_issue(
                        issues,
                        "MODEL_SHA_MISMATCH",
                        "warn",
                        f"Model mismatch: {filename}",
                        True,
                    )
            if not target_path.exists():
                if artifact.get("url") or models_manifest.get((filename, target_dir)):
                    _add_issue(
                        issues,
                        "MODEL_MISSING",
                        "warn",
                        f"Model missing: {filename}",
                        True,
                    )
                else:
                    _add_issue(
                        issues,
                        "MODEL_MISSING_NO_URL",
                        "error",
                        f"Model missing without URL: {filename}",
                        False,
                    )
            models_plan.append(
                {
                    "filename": filename,
                    "target_dir": target_dir,
                    "status": status,
                    "url": artifact.get("url"),
                    "sha256": sha256,
                }
            )
    else:
        _add_issue(issues, "COMFY_ROOT_UNKNOWN", "warn", "ComfyUI root not detected", False)

    inputs_plan = []
    if comfy_root:
        input_dir = comfy_root / "input"
        for entry in inputs_manifest:
            name = entry.get("original_name")
            if not name:
                continue
            name = safe_relative_path(name)
            target_path = input_dir / name
            status = "OK" if target_path.exists() else "MISSING"
            if verify_hashes and target_path.exists():
                digest, error = sha256_file(target_path)
                if error:
                    status = "HASH_ERROR"
                elif digest != entry.get("sha256"):
                    status = "CONFLICT"
                    _add_issue(
                        issues,
                        "INPUT_CONFLICT",
                        "warn",
                        f"Input conflict: {name}",
                        True,
                    )
            else:
                _add_issue(issues, "INPUT_MISSING", "warn", f"Input missing: {name}", True)
            inputs_plan.append(
                {
                    "filename": name,
                    "status": status,
                    "sha256": entry.get("sha256"),
                }
            )

    custom_nodes_plan = []
    if comfy_root:
        custom_nodes_dir = comfy_root / "custom_nodes"
        embedded_folders = {entry.get("folder_name") for entry in nodes_files_manifest}
        for entry in nodes_manifest:
            install = entry.get("install") or {}
            folder_name = install.get("folder_name")
            identifier = entry.get("id")
            folder_name = folder_name or identifier
            status = "OK"
            if folder_name:
                path = custom_nodes_dir / folder_name
                if not path.exists():
                    status = "MISSING"
                    if folder_name in embedded_folders:
                        _add_issue(
                            issues,
                            "NODE_MISSING",
                            "warn",
                            f"Node missing: {folder_name}",
                            True,
                        )
                    elif install.get("git", {}).get("origin_url"):
                        _add_issue(
                            issues,
                            "NODE_MISSING",
                            "warn",
                            f"Node missing: {folder_name}",
                            True,
                        )
                    else:
                        _add_issue(
                            issues,
                            "NODE_MISSING",
                            "error",
                            f"Node missing: {folder_name}",
                            False,
                        )
            custom_nodes_plan.append(
                {
                    "id": entry.get("id"),
                    "folder_name": folder_name,
                    "status": status,
                }
            )

    can_fix = not any(issue for issue in issues if issue["severity"] == "error" and not issue["fixable"])
    summary = {
        "models": len(models_plan),
        "inputs": len(inputs_plan),
        "custom_nodes": len(custom_nodes_plan),
        "issues": len(issues),
    }

    return {
        "ok": True,
        "summary": summary,
        "plan": {
            "models": models_plan,
            "inputs": inputs_plan,
            "custom_nodes": custom_nodes_plan,
            "system_deps": system_deps,
            "env_compare": env_compare,
        },
        "issues": issues,
        "can_fix": can_fix,
        "structure_preview": structure_preview,
    }


def _job_update(job: JobState, phase: str, percent: int, message: str | None = None) -> None:
    job.phase = phase
    job.percent = percent
    if message:
        job.log(message)


def _ensure_not_cancelled(job: JobState) -> None:
    if job.cancel_requested:
        raise RuntimeError("CANCELLED")


def _cleanup_legacy_sidecars(root: Path, *, skip_dirs: set[str] | None = None) -> int:
    if not root.exists():
        return 0
    removed = 0
    suffix = ".doctor.sha256"
    for dirpath, dirnames, filenames in os.walk(root):
        if skip_dirs:
            dirnames[:] = [name for name in dirnames if name not in skip_dirs]
        for name in filenames:
            if not name.endswith(suffix):
                continue
            sidecar_path = Path(dirpath) / name
            base_name = name[: -len(suffix)]
            target_path = sidecar_path.with_name(base_name)
            if target_path.exists():
                sidecar_path.unlink(missing_ok=True)
                removed += 1
    return removed


def _backup_file(original: Path, backup_root: Path, relative_to: Path | None = None) -> Path:
    backup_root.mkdir(parents=True, exist_ok=True)
    if relative_to:
        try:
            relative_path = original.relative_to(relative_to)
        except ValueError:
            relative_path = Path(original.name)
    else:
        relative_path = Path(original.name)
    backup_path = backup_root / relative_path
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(original, backup_path)
    return backup_path


def _restore_backup(backup_root: Path, restored_paths: list[tuple[Path, Path]]) -> None:
    for original, backup in restored_paths:
        if backup.exists():
            shutil.copy2(backup, original)


def _remove_created(paths: list[Path]) -> None:
    for path in paths:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def _calculate_workers(task_count: int) -> int:
    if task_count <= 0:
        return 0
    cpu_count = os.cpu_count() or 4
    return max(2, min(8, min(task_count, cpu_count)))


def _manifest_relative_path(entry: dict[str, Any], *, kind: str) -> str | None:
    explicit = entry.get("relative_path_in_comfyui")
    if explicit:
        return explicit
    if kind == "model":
        target_dir = entry.get("target_dir") or ""
        relative_path = entry.get("relative_path") or entry.get("filename") or ""
        if not target_dir or not relative_path:
            return None
        return f"{target_dir}/{relative_path}"
    if kind == "input":
        name = entry.get("original_name") or entry.get("filename")
        if not name:
            return None
        return f"input/{name}"
    if kind == "custom_node":
        folder = entry.get("folder_name")
        relative_path = entry.get("relative_path")
        if not folder or not relative_path:
            return None
        return f"custom_nodes/{folder}/{relative_path}"
    return None


def _summarize_names(names: list[str], limit: int = 3) -> str:
    cleaned = [name for name in names if name]
    if not cleaned:
        return "(none)"
    shown = cleaned[:limit]
    remainder = len(cleaned) - len(shown)
    summary = ", ".join(shown)
    if remainder > 0:
        summary = f"{summary}, +{remainder} more"
    return summary


def _resolve_package_id(
    package: dict[str, Any],
    *,
    source_path: Path,
    log: Callable[[str], None] | None = None,
) -> str:
    meta = package.get("meta") or {}
    package_id = meta.get("package_id")
    if package_id:
        return str(package_id)
    digest, error = sha256_file(source_path)
    if error:
        payload = json.dumps(
            {"meta": meta, "workflow": package.get("workflow")},
            sort_keys=True,
        ).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
    if log:
        log("Legacy package without package_id; generated deterministic id.")
    return digest


def _structure_preview_from_package(package: dict[str, Any]) -> list[str]:
    contents = package.get("contents") or {}
    items = contents.get("items") or []
    if items:
        model_names = [item.get("display_name") for item in items if item.get("kind") == "model"]
        input_names = [item.get("display_name") for item in items if item.get("kind") == "input"]
        node_names = []
        nodes_manifest = package.get("nodes") or []
        for entry in nodes_manifest:
            install = entry.get("install") or {}
            node_names.append(install.get("folder_name") or entry.get("id"))
        node_files = len([item for item in items if item.get("kind") == "custom_node"])
        return [
            f"Models ({len(model_names)}): {_summarize_names(model_names)}",
            f"Inputs ({len(input_names)}): {_summarize_names(input_names)}",
            f"Custom nodes ({len(node_names)} nodes / {node_files} files): {_summarize_names(node_names)}",
        ]
    inputs_manifest = package.get("inputs_manifest") or []
    models_manifest = package.get("models_manifest") or []
    nodes_manifest = package.get("nodes") or []
    nodes_files_manifest = package.get("nodes_files_manifest") or []
    model_names = [entry.get("filename") for entry in models_manifest]
    input_names = [entry.get("original_name") or entry.get("filename") for entry in inputs_manifest]
    node_names = [
        (entry.get("install") or {}).get("folder_name") or entry.get("id")
        for entry in nodes_manifest
    ]
    return [
        f"Models ({len(models_manifest)}): {_summarize_names(model_names)}",
        f"Inputs ({len(inputs_manifest)}): {_summarize_names(input_names)}",
        f"Custom nodes ({len(node_names)} nodes / {len(nodes_files_manifest)} files): {_summarize_names(node_names)}",
    ]


class ImportProgressTracker:
    def __init__(self, job: JobState, total_bytes: int) -> None:
        self.job = job
        self.total_bytes = max(0, total_bytes)
        self.bytes_done = 0
        self.current_name = None
        self.current_size = 0
        self.current_done = 0
        self.current_percent = -1
        self.lock = Lock()

    def set_phase(self, phase: str, percent: int, message: str | None = None) -> None:
        self.job.phase = phase
        self.job.percent = percent
        if message:
            self.job.log(message)

    def start_item(self, name: str, size: int) -> None:
        with self.lock:
            self.current_name = name
            self.current_size = size
            self.current_done = 0
            self.current_percent = -1
            self.job.current_item_name = name
            self.job.current_item_percent = 0

    def update_item(self, bytes_read: int) -> None:
        with self.lock:
            if not self.current_name:
                return
            delta = bytes_read - self.current_done
            if delta > 0:
                self.bytes_done = min(self.total_bytes, self.bytes_done + delta)
                self.current_done = bytes_read
            percent = 100 if self.current_size == 0 else int(bytes_read * 100 / self.current_size)
            percent = max(0, min(100, percent))
            if percent != self.current_percent:
                self.current_percent = percent
                self.job.current_item_percent = percent
            if self.total_bytes > 0:
                overall = 15 + int((self.bytes_done / self.total_bytes) * 70)
                self.job.percent = max(15, min(85, overall))

    def finish_item(self) -> None:
        with self.lock:
            self.job.current_item_percent = 100


def _apply_install(
    job: JobState,
    doctor_path: Path,
    *,
    restore_inputs: bool = True,
    restore_models: bool = True,
    install_nodes: bool = True,
    download_models: bool = True,
    protect_models: bool = False,
) -> None:
    comfy_root = _find_comfy_root()
    if not comfy_root:
        raise RuntimeError("ComfyUI root not detected")

    ensure_runtime_dirs()
    job.temp_dir = mkdtemp_in_staging(prefix=f"import-{job.job_id}-")
    zip_path = job.temp_dir / "package.zip"

    backup_root = job.temp_dir / "backup"
    backups: list[tuple[Path, Path]] = []
    created: list[Path] = []
    created_lock = Lock()

    cache_dir = get_doctor_cache_dir()
    lock_map: dict[str, Lock] = {}
    lock_guard = Lock()

    installed_nodes = []
    inputs_written = []
    download_items: list[dict[str, Any]] = []
    restart_required = False

    try:
        def _decrypt_progress(stage: str, done: int, total: int) -> None:
            percent = 0 if total <= 0 else int(done * 100 / total)
            percent = max(0, min(100, percent))
            job.current_item_name = f"{stage}: {doctor_path.name}"
            job.current_item_percent = percent
            if stage == "verify":
                job.phase = "verify"
                job.percent = max(0, min(5, int(percent * 5 / 100)))
            elif stage == "decrypt":
                job.phase = "decrypt"
                job.percent = max(5, min(10, 5 + int(percent * 5 / 100)))

        decrypt_file(doctor_path, zip_path, progress_cb=_decrypt_progress)
        _job_update(job, "decrypt", 10, "Package decrypted")
        _ensure_not_cancelled(job)

        package = load_package_from_zip(zip_path)
        package_id = _resolve_package_id(package, source_path=doctor_path, log=job.log)
        _job_update(job, "read_manifests", 15, "Loaded package manifests")
        _ensure_not_cancelled(job)
        structure_preview = _structure_preview_from_package(package)
        job.structure_preview = structure_preview
        job.log("Package contents:")
        for line in structure_preview:
            job.log(f"- {line}")

        inputs_manifest = package["inputs_manifest"]
        models_manifest = {
            (entry.get("filename"), entry.get("target_dir")): entry
            for entry in package["models_manifest"]
        }
        nodes_files_manifest = package.get("nodes_files_manifest", [])
        lockfile = package["lockfile"]

        embedded_model_entries = package["models_manifest"] if restore_models else []
        embedded_node_entries = nodes_files_manifest if install_nodes else []
        embedded_input_entries = inputs_manifest if restore_inputs else []

        cache_tasks: dict[str, dict[str, Any]] = {}
        for entry in embedded_model_entries + embedded_node_entries + embedded_input_entries:
            if protect_models and entry.get("kind") == "model":
                continue
            sha = entry.get("sha256")
            if not sha:
                continue
            cache_tasks.setdefault(sha, entry)

        cache_count = len(cache_tasks)
        total_bytes = sum(
            (entry.get("size") or 0) for entry in cache_tasks.values()
        )
        tracker = ImportProgressTracker(job, total_bytes)
        if cache_count:
            _job_update(
                job,
                "materialize_cache",
                20,
                f"Materializing {cache_count} cached blobs",
            )

            def ensure_one(sha: str, entry: dict[str, Any]) -> None:
                _ensure_not_cancelled(job)
                item_name = _manifest_relative_path(entry, kind=entry.get("kind") or "file") or sha
                tracker.start_item(item_name, entry.get("size") or 0)
                ensure_cache_blob(
                    zip_path,
                    sha,
                    cache_dir,
                    expected_size=entry.get("size"),
                    progress_callback=tracker.update_item,
                    cancel_check=lambda: _ensure_not_cancelled(job),
                    lock_map=lock_map,
                    lock_guard=lock_guard,
                )
                tracker.finish_item()

            workers = _calculate_workers(cache_count)
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [
                    executor.submit(ensure_one, sha, entry)
                    for sha, entry in cache_tasks.items()
                ]
                for future in as_completed(futures):
                    future.result()
        if total_bytes == 0:
            job.percent = max(job.percent, 85)

        _ensure_not_cancelled(job)

        def install_entries(entries: list[dict[str, Any]], *, kind: str, phase: str) -> bool:
            if not entries:
                return False
            targets = []
            for entry in entries:
                sha = entry.get("sha256")
                if not sha:
                    continue
                relative = _manifest_relative_path(entry, kind=kind)
                if not relative:
                    continue
                targets.append((entry, relative))
            if not targets:
                return False

            job.phase = phase
            job.log(f"Installing {len(targets)} {kind} files")
            workers = _calculate_workers(len(targets))
            installed_any = False
            installed_lock = Lock()

            def install_one(entry: dict[str, Any], relative: str) -> None:
                nonlocal installed_any
                _ensure_not_cancelled(job)
                sha = entry.get("sha256")
                size = entry.get("size")
                if not sha:
                    return
                tracker.start_item(relative, size or 0)
                relative = safe_relative_path(relative)
                target_path = comfy_root / relative
                cache_blob = cache_dir / sha
                if verify_target_fast(target_path, sha, size, cache_blob=cache_blob):
                    tracker.finish_item()
                    return
                if target_path.exists():
                    backup_path = _backup_file(target_path, backup_root, relative_to=comfy_root)
                    with created_lock:
                        backups.append((target_path, backup_path))
                target_path.parent.mkdir(parents=True, exist_ok=True)
                result = link_or_copy(cache_blob, target_path)
                with created_lock:
                    created.append(result.target_path)
                with installed_lock:
                    installed_any = True
                tracker.finish_item()

            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [executor.submit(install_one, entry, rel) for entry, rel in targets]
                for future in as_completed(futures):
                    future.result()
            return installed_any

        def install_protected_models(entries: list[dict[str, Any]]) -> bool:
            if not entries:
                return False
            targets = []
            for entry in entries:
                sha = entry.get("sha256")
                if not sha:
                    continue
                relative = _manifest_relative_path(entry, kind="model")
                if not relative:
                    continue
                targets.append((entry, relative))
            if not targets:
                return False
            job.phase = "install_models"
            job.log(f"Installing {len(targets)} protected model files")
            workers = _calculate_workers(len(targets))
            installed_any = False
            installed_lock = Lock()
            existing_lease = load_dev_lease(package_id)
            lease = existing_lease or ensure_dev_lease(package_id)
            if not existing_lease:
                job.log(
                    f"Created dev lease for package_id={package_id} (expired by default)."
                )
                job.log(f"Lease key (hex): {lease.key}")
            key_bytes = lease_key_bytes(lease)
            protected_dir = get_doctor_protected_dir(package_id)
            tmp_extract_dir = ensure_staging_subdir(["tmp_extract"])

            def extract_to_temp(sha: str, temp_path: Path) -> None:
                with zipfile.ZipFile(zip_path, "r") as zipf:
                    member = f"cas/{sha}"
                    with zipf.open(member, "r") as source, temp_path.open("wb") as dest:
                        shutil.copyfileobj(source, dest, length=1024 * 1024)

            def install_one(entry: dict[str, Any], relative: str) -> None:
                nonlocal installed_any
                _ensure_not_cancelled(job)
                sha = entry.get("sha256")
                size = entry.get("size")
                if not sha:
                    return
                tracker.start_item(relative, size or 0)
                relative = safe_relative_path(relative)
                target_path = comfy_root / relative
                enc_path = protected_dir / f"{sha}.enc"
                created_enc = False
                if not enc_path.exists():
                    temp_plain = tmp_extract_dir / f"{sha}.bin"
                    temp_plain.unlink(missing_ok=True)
                    extract_to_temp(sha, temp_plain)
                    encrypt_target = enc_path.with_suffix(".tmp")
                    encrypt_target.unlink(missing_ok=True)
                    try:
                        encrypt_file(temp_plain, encrypt_target, secret=key_bytes)
                        os.replace(encrypt_target, enc_path)
                        created_enc = True
                    finally:
                        encrypt_target.unlink(missing_ok=True)
                        temp_plain.unlink(missing_ok=True)
                meta = {
                    "schema": 1,
                    "package_id": package_id,
                    "sha256": sha,
                    "original_relative_path": relative,
                }
                if target_path.exists() and not is_protected_stub(target_path):
                    backup_path = _backup_file(target_path, backup_root, relative_to=comfy_root)
                    with created_lock:
                        backups.append((target_path, backup_path))
                write_protected_stub(target_path, meta)
                with created_lock:
                    created.append(target_path)
                    if created_enc:
                        created.append(enc_path)
                with installed_lock:
                    installed_any = True
                tracker.finish_item()

            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [executor.submit(install_one, entry, rel) for entry, rel in targets]
                for future in as_completed(futures):
                    future.result()
            return installed_any

        if restore_models:
            if protect_models:
                install_protected_models(embedded_model_entries)
            else:
                install_entries(
                    embedded_model_entries,
                    kind="model",
                    phase="install_models",
                )

            for artifact in lockfile.get("artifacts", []):
                filename = artifact.get("filename")
                target_dir = artifact.get("target_dir")
                url = artifact.get("url")
                if not filename or not target_dir:
                    continue
                target_path = comfy_root / target_dir / filename
                expected_sha = artifact.get("sha256")
                embedded = models_manifest.get((filename, target_dir))
                if embedded:
                    continue
                if target_path.exists() and expected_sha:
                    if verify_target_fast(target_path, expected_sha, artifact.get("size"), None):
                        continue
                if url and download_models:
                    if target_path.exists():
                        backup_path = _backup_file(target_path, backup_root, relative_to=comfy_root)
                        backups.append((target_path, backup_path))
                    download_items.append(
                        {
                            "url": url,
                            "target_path": str(target_path),
                            "sha256": expected_sha,
                        }
                    )
                elif url:
                    job.log(f"Skipping download for model: {filename}")
                else:
                    raise RuntimeError(f"MODEL_MISSING_NO_URL:{filename}")

            if download_items:
                _job_update(
                    job, "download_models", 65, f"Downloading {len(download_items)} models"
                )
                results = download_models_parallel(download_items, concurrency=4, log=job.log)
                for item in results:
                    target = Path(item["target_path"])
                    created.append(target)

        _ensure_not_cancelled(job)

        if install_nodes:
            custom_nodes_dir = comfy_root / "custom_nodes"
            embedded_folders = {entry.get("folder_name") for entry in nodes_files_manifest}
            embedded_installed = install_entries(
                embedded_node_entries,
                kind="custom_node",
                phase="install_nodes_embedded",
            )
            if embedded_folders and embedded_installed:
                restart_required = True

            _job_update(job, "install_nodes", 78, "Installing custom nodes")
            for node in package["nodes"]:
                install = node.get("install") or {}
                folder_name = install.get("folder_name") or node.get("id")
                if not folder_name:
                    continue
                if folder_name in embedded_folders:
                    installed_nodes.append(folder_name)
                    continue
                folder = custom_nodes_dir / folder_name
                git_info = install.get("git") or {}
                origin_url = git_info.get("origin_url")
                if origin_url:
                    if not folder.exists():
                        created.append(folder)
                    restart_required = True
                    git_clone_or_update(
                        origin_url,
                        folder,
                        commit=git_info.get("commit"),
                        ref=node.get("ref"),
                        log=job.log,
                    )
                    installed_nodes.append(folder_name)
                    if install.get("pip"):
                        pip_install_requirements(folder, job.log)
                        restart_required = True
                else:
                    raise RuntimeError(f"NODE_MISSING:{folder_name}")
                _ensure_not_cancelled(job)

        if restore_inputs:
            install_entries(
                embedded_input_entries,
                kind="input",
                phase="install_inputs",
            )
            for entry in embedded_input_entries:
                name = entry.get("original_name")
                if name:
                    inputs_written.append(name)

        _job_update(job, "finalize", 95, "Finalizing")
        sidecar_removed = 0
        sidecar_removed += _cleanup_legacy_sidecars(
            comfy_root / "models",
            skip_dirs={".doctor_cache", ".doctor_staging"},
        )
        sidecar_removed += _cleanup_legacy_sidecars(
            comfy_root / "custom_nodes",
            skip_dirs={".doctor_cache", ".doctor_staging", ".git", "__pycache__"},
        )
        sidecar_removed += _cleanup_legacy_sidecars(
            comfy_root / "input",
            skip_dirs={".doctor_cache", ".doctor_staging"},
        )
        if sidecar_removed:
            job.log(f"Removed {sidecar_removed} legacy .doctor.sha256 file(s)")

        job.result = {
            "workflow_json": rewrite_workflow_paths(
                package["workflow"],
                comfy_root=comfy_root,
            ),
            "warnings": [],
            "installed_nodes": installed_nodes,
            "downloaded_models": [item.get("target_path") for item in download_items],
            "inputs_written": inputs_written,
            "restart_required": restart_required,
            "package_id": package_id,
        }
        job.percent = 100
        job.phase = "done"
        job.done = True
    except Exception:
        _restore_backup(backup_root, backups)
        _remove_created(created)
        raise


async def start_apply_job(
    doctor_path: Path,
    *,
    mode: str = "full",
    cleanup_paths: list[Path] | None = None,
    protect_models: bool = False,
) -> JobState:
    async with JOBS_LOCK:
        job_id = f"job-{int(time.time() * 1000)}"
        job = JobState(job_id=job_id, created_at=time.time())
        job.cleanup_paths = cleanup_paths
        JOBS[job_id] = job

    def runner() -> None:
        try:
            if mode == "inputs_only":
                _apply_install(
                    job,
                    doctor_path,
                    restore_inputs=True,
                    restore_models=False,
                    install_nodes=False,
                    download_models=False,
                    protect_models=protect_models,
                )
            else:
                _apply_install(job, doctor_path, protect_models=protect_models)
        except Exception as exc:  # noqa: BLE001
            if str(exc) == "CANCELLED":
                job.log("Cancelled by user")
            else:
                job.log(f"Error: {exc}")
            job.error = str(exc)
            job.done = True
            job.phase = "error"
            if job.temp_dir:
                shutil.rmtree(job.temp_dir, ignore_errors=True)
        finally:
            if job.temp_dir and job.done:
                shutil.rmtree(job.temp_dir, ignore_errors=True)
            doctor_path.unlink(missing_ok=True)
            if job.cleanup_paths:
                for path in job.cleanup_paths:
                    if path.is_dir():
                        shutil.rmtree(path, ignore_errors=True)
                    else:
                        path.unlink(missing_ok=True)

    asyncio.create_task(asyncio.to_thread(runner))
    return job


async def cancel_job(job_id: str) -> bool:
    async with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return False
        job.cancel_requested = True
        return True


def get_job(job_id: str) -> JobState | None:
    _cleanup_jobs()
    return JOBS.get(job_id)


def job_logs(job_id: str) -> str | None:
    job = JOBS.get(job_id)
    if not job:
        return None
    return "\n".join(job.logs)


def plan_from_file(file_path: Path) -> dict[str, Any]:
    return _plan_from_file(file_path, depth=0)


def _plan_from_file(file_path: Path, depth: int) -> dict[str, Any]:
    ensure_runtime_dirs()
    temp_dir = mkdtemp_in_staging(prefix="doctor-plan-")
    debug = _build_debug(file_path)
    try:
        extract_dir = decrypt_and_extract(file_path, temp_dir)
        package = load_package(extract_dir)
        package_id = _resolve_package_id(package, source_path=file_path)
        result = build_plan(package)
        if result.get("ok"):
            result["workflow_json"] = package.get("workflow")
            result["package_id"] = package_id
        result["debug"] = debug
        return result
    except DoctorCryptoError as exc:
        if "Invalid doctor magic" in str(exc) and depth <= 2:
            recovery_result = _recover_from_invalid_magic(file_path, debug, depth)
            if recovery_result:
                return recovery_result
        return {"ok": False, "error": str(exc), "debug": debug}
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _normalize_workflow(parsed: Any) -> dict[str, Any] | None:
    if not isinstance(parsed, dict):
        return None
    workflow = parsed.get("workflow_json") or parsed.get("workflow") or parsed
    if not isinstance(workflow, dict):
        return None
    if "nodes" not in workflow and "links" not in workflow:
        return None
    return workflow


def _load_json_workflow(file_path: Path) -> dict[str, Any] | None:
    try:
        text = file_path.read_text(encoding="utf-8")
        parsed = json.loads(text)
    except Exception:  # noqa: BLE001
        return None
    return _normalize_workflow(parsed)


def _load_zip_workflow(file_path: Path) -> dict[str, Any] | None:
    if not zipfile.is_zipfile(file_path):
        return None
    ensure_runtime_dirs()
    temp_dir = mkdtemp_in_staging(prefix="doctor-zip-")
    try:
        _safe_extract(file_path, temp_dir)
        candidates = [
            temp_dir / "workflow.json",
            temp_dir / "workflow" / "workflow.json",
            temp_dir / "workflow" / "workflow_api.json",
        ]
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                parsed = json.loads(candidate.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            workflow = _normalize_workflow(parsed)
            if workflow:
                return workflow
        return None
    except Exception:  # noqa: BLE001
        return None
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _build_debug(file_path: Path) -> dict[str, Any]:
    size = file_path.stat().st_size
    head = _read_first_bytes(file_path, MAX_MAGIC_SCAN)
    first64 = head[:64]
    first_hex = first64.hex()
    first_ascii = "".join(chr(b) if 32 <= b <= 126 else "." for b in first64)
    starts_with_magic_v2 = head.startswith(DOCTOR_MAGIC)
    starts_with_magic_v1 = head.startswith(DOCTOR_MAGIC_V1)
    starts_with_zip = head.startswith(b"PK\x03\x04")
    starts_with_gzip = head.startswith(b"\x1f\x8b\x08")
    starts_with_json = _starts_with_json(head)
    looks_like_base64 = _looks_like_base64(file_path)
    offset_v2 = head.find(DOCTOR_MAGIC)
    offset_v1 = head.find(DOCTOR_MAGIC_V1)
    magic_offset = offset_v2 if offset_v2 >= 0 else offset_v1 if offset_v1 >= 0 else None
    if starts_with_magic_v2:
        doctor_magic_detected = "v2"
    elif starts_with_magic_v1:
        doctor_magic_detected = "v1"
    else:
        doctor_magic_detected = None
    return {
        "size_bytes": size,
        "first_bytes_hex": first_hex,
        "first_bytes_ascii_safe": first_ascii,
        "detected": {
            "starts_with_magic_v2": starts_with_magic_v2,
            "starts_with_magic_v1": starts_with_magic_v1,
            "starts_with_zip": starts_with_zip,
            "starts_with_json": starts_with_json,
            "starts_with_gzip": starts_with_gzip,
            "looks_like_base64": looks_like_base64,
            "magic_offset_in_first4k": magic_offset,
            "magic_offset_v2_in_first4k": offset_v2 if offset_v2 >= 0 else None,
            "magic_offset_v1_in_first4k": offset_v1 if offset_v1 >= 0 else None,
            "doctor_magic_detected": doctor_magic_detected,
        },
    }


def _read_first_bytes(file_path: Path, size: int) -> bytes:
    with file_path.open("rb") as handle:
        return handle.read(size)


def _starts_with_json(data: bytes) -> bool:
    for byte in data:
        if byte in (9, 10, 13, 32):
            continue
        return byte in (123, 91)
    return False


def _looks_like_base64(file_path: Path) -> bool:
    size = file_path.stat().st_size
    if size == 0:
        return False
    max_encoded = int(MAX_RECOVERY_SIZE * 4 / 3) + 8
    if size > max_encoded:
        return False
    sample_size = min(size, MAX_BASE64_SAMPLE)
    sample = _read_first_bytes(file_path, sample_size)
    allowed = set(
        b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=\r\n\t "
    )
    return all(byte in allowed for byte in sample)


def _recover_from_invalid_magic(
    file_path: Path, debug: dict[str, Any], depth: int
) -> dict[str, Any] | None:
    workflow = None
    if debug["detected"]["starts_with_zip"]:
        workflow = _load_zip_workflow(file_path)
        if workflow:
            debug["recovery"] = {"type": "zip"}
            return {
                "ok": True,
                "workflow_json": workflow,
                "can_fix": False,
                "issues": [
                    {
                        "severity": "info",
                        "fixable": False,
                        "message": "Loaded workflow from zip archive.",
                    }
                ],
                "debug": debug,
            }

    if debug["detected"]["starts_with_gzip"]:
        gzip_result = _recover_from_gzip(file_path, debug, depth)
        if gzip_result:
            return gzip_result

    if debug["detected"]["looks_like_base64"]:
        base64_result = _recover_from_base64(file_path, debug, depth)
        if base64_result:
            return base64_result

    offset = debug["detected"].get("magic_offset_in_first4k")
    if offset and offset > 0:
        offset_result = _recover_from_magic_offset(file_path, offset, debug, depth)
        if offset_result:
            return offset_result

    workflow = _load_json_workflow(file_path)
    if workflow:
        debug["recovery"] = {"type": "json"}
        return {
            "ok": True,
            "workflow_json": workflow,
            "can_fix": False,
            "issues": [
                {
                    "severity": "info",
                    "fixable": False,
                    "message": "Loaded legacy workflow-only .doctor (raw JSON).",
                }
            ],
            "debug": debug,
        }
    return None


def _recover_from_gzip(
    file_path: Path, debug: dict[str, Any], depth: int
) -> dict[str, Any] | None:
    temp_file = None
    try:
        temp_file = mkstemp_in_staging(prefix="doctor-gzip-")
        with gzip.open(file_path, "rb") as source, temp_file.open("wb") as target:
            total = 0
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_RECOVERY_SIZE:
                    debug["recovery_error"] = "GZIP_TOO_LARGE"
                    return {
                        "ok": False,
                        "error": "GZIP_TOO_LARGE",
                        "debug": debug,
                    }
                target.write(chunk)
        debug["recovery"] = {"type": "gzip"}
        result = _plan_from_file(temp_file, depth + 1)
        if result.get("ok"):
            debug["recovery_plan_debug"] = result.get("debug")
            result["debug"] = debug
            return result
        return None
    except Exception:  # noqa: BLE001
        return None
    finally:
        if temp_file:
            temp_file.unlink(missing_ok=True)


def _recover_from_base64(
    file_path: Path, debug: dict[str, Any], depth: int
) -> dict[str, Any] | None:
    try:
        raw = file_path.read_bytes()
        decoded = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(decoded) > MAX_RECOVERY_SIZE:
        debug["recovery_error"] = "BASE64_TOO_LARGE"
        return {"ok": False, "error": "BASE64_TOO_LARGE", "debug": debug}
    temp_file = None
    try:
        temp_file = mkstemp_in_staging(prefix="doctor-b64-")
        temp_file.write_bytes(decoded)
        head = decoded[:16]
        if head.startswith(DOCTOR_MAGIC):
            debug["recovery"] = {"type": "base64", "decoded": "doctor", "magic": "v2"}
        elif head.startswith(DOCTOR_MAGIC_V1):
            debug["recovery"] = {"type": "base64", "decoded": "doctor", "magic": "v1"}
        elif head.startswith(b"PK\x03\x04"):
            debug["recovery"] = {"type": "base64", "decoded": "zip"}
        elif _starts_with_json(decoded[:64]):
            debug["recovery"] = {"type": "base64", "decoded": "json"}
        result = _plan_from_file(temp_file, depth + 1)
        if result.get("ok"):
            debug["recovery_plan_debug"] = result.get("debug")
            result["debug"] = debug
            return result
        return None
    finally:
        if temp_file:
            temp_file.unlink(missing_ok=True)


def _recover_from_magic_offset(
    file_path: Path, offset: int, debug: dict[str, Any], depth: int
) -> dict[str, Any] | None:
    temp_file = None
    try:
        temp_file = mkstemp_in_staging(prefix="doctor-offset-")
        with file_path.open("rb") as source, temp_file.open("wb") as target:
            source.seek(offset)
            shutil.copyfileobj(source, target)
        debug["recovery"] = {"type": "magic_offset", "offset": offset}
        result = _plan_from_file(temp_file, depth + 1)
        if result.get("ok"):
            debug["recovery_plan_debug"] = result.get("debug")
            result["debug"] = debug
            return result
        return None
    finally:
        if temp_file:
            temp_file.unlink(missing_ok=True)
