from __future__ import annotations

import json
import logging
import mimetypes
import os
import shutil
import time
import zipfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from .analyze import analyze_workflow
from .lockfile import build_lockfile
from .preflight import detect_comfy_root, get_env_fingerprint
from .pro_nodes import build_nodes_install_manifest
from .utils.crypto import DEFAULT_SECRET, DoctorCryptoError, decrypt_file, encrypt_file
from .utils.hash import sha256_file
from .utils.paths import safe_relative_path
from .utils.runtime_paths import ensure_runtime_dirs, mkdtemp_in_staging
from .utils.workflow_paths import rewrite_workflow_paths

MAX_TOTAL_SIZE = 50 * 1024**3
MAX_SINGLE_FILE = 20 * 1024**3
MAX_FILES = 50000

logger = logging.getLogger(__name__)


@dataclass
class DoctorPackage:
    temp_dir: Path
    zip_path: Path
    doctor_path: Path


@dataclass
class DoctorExportError(RuntimeError):
    message: str
    details: dict[str, Any]

    def __str__(self) -> str:  # noqa: D105
        return self.message


def _safe_relative(path: Path) -> str:
    return str(path).replace("\\", "/")


def _safe_add(zipf: zipfile.ZipFile, path: Path, arcname: Path, *, compress: int) -> None:
    zipf.write(path, arcname=_safe_relative(arcname), compress_type=compress)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _sha256_or_none(path: Path) -> str | None:
    digest, error = sha256_file(path)
    if error:
        return None
    return digest


def _hash_with_progress(
    path: Path,
    *,
    on_file_start: Callable[[str, int, str], None] | None,
    on_file_progress: Callable[[str, int, int], None] | None,
    item_name: str,
    kind: str,
) -> str:
    size = path.stat().st_size
    if on_file_start:
        on_file_start(item_name, size, kind)
    digest = None
    hasher = sha256_file
    if on_file_progress:
        import hashlib

        hasher_obj = hashlib.sha256()
        read = 0
        last_percent = -1
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                hasher_obj.update(chunk)
                read += len(chunk)
                if size:
                    percent = int(read * 100 / size)
                else:
                    percent = 100
                if percent != last_percent:
                    last_percent = percent
                    on_file_progress(item_name, percent, read)
        digest = hasher_obj.hexdigest()
    else:
        digest, error = hasher(path)
        if error:
            raise RuntimeError(f"Failed to hash file: {path}")
    if on_file_progress:
        on_file_progress(item_name, 100, size)
    return digest


def _build_inputs_manifest(
    comfy_root: Path,
    lockfile: dict[str, Any],
    cas_dir: Path,
    *,
    on_file_start: Callable[[str, int, str], None] | None = None,
    on_file_progress: Callable[[str, int, int], None] | None = None,
) -> list[dict[str, Any]]:
    inputs = []
    input_dir = comfy_root / "input"
    for entry in lockfile.get("inputs_required", []):
        filename = entry.get("filename")
        if not filename:
            continue
        safe_name = safe_relative_path(filename)
        file_path = input_dir / safe_name
        if not file_path.exists():
            raise FileNotFoundError(str(file_path))
        digest = _hash_with_progress(
            file_path,
            on_file_start=on_file_start,
            on_file_progress=on_file_progress,
            item_name=f"input/{safe_name}",
            kind="input",
        )
        cas_path = cas_dir / digest
        if not cas_path.exists():
            shutil.copyfile(file_path, cas_path)
        size = file_path.stat().st_size
        mime, _ = mimetypes.guess_type(filename)
        inputs.append(
            {
                "original_name": safe_name,
                "sha256": digest,
                "size": size,
                "kind": "input",
                "relative_path_in_comfyui": f"input/{safe_name}",
                "mime": mime,
            }
        )
    return inputs


def _build_embedded_models(
    comfy_root: Path,
    lockfile: dict[str, Any],
    cas_dir: Path,
    embed_weights: bool,
    *,
    on_file_start: Callable[[str, int, str], None] | None = None,
    on_file_progress: Callable[[str, int, int], None] | None = None,
) -> list[dict[str, Any]]:
    embedded: list[dict[str, Any]] = []
    for artifact in lockfile.get("artifacts", []):
        filename = artifact.get("filename")
        target_dir = artifact.get("target_dir")
        relative_path = artifact.get("relative_path") or filename
        if not filename or not target_dir:
            continue
        source_path = artifact.get("source_path")
        if source_path:
            file_path = Path(source_path)
        else:
            file_path = comfy_root / target_dir / filename
        url = artifact.get("url")
        should_embed = embed_weights or not url
        if not should_embed:
            continue
        if not file_path.exists():
            raise FileNotFoundError(str(file_path))
        digest = _hash_with_progress(
            file_path,
            on_file_start=on_file_start,
            on_file_progress=on_file_progress,
            item_name=f"{target_dir}/{relative_path}",
            kind="model",
        )
        cas_path = cas_dir / digest
        if not cas_path.exists():
            shutil.copyfile(file_path, cas_path)
        embedded.append(
            {
                "filename": filename,
                "relative_path": relative_path,
                "target_dir": target_dir,
                "sha256": digest,
                "size": file_path.stat().st_size,
                "kind": "model",
                "relative_path_in_comfyui": f"{target_dir}/{relative_path}",
            }
        )
    return embedded


def _iter_node_files(root: Path) -> Iterable[Path]:
    skip_dirs = {
        ".git",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".doctor_cache",
        ".doctor_staging",
        ".venv",
        "venv",
        "node_modules",
        "dist",
        "build",
    }
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            if name.endswith(".pyc"):
                continue
            if name.endswith(".doctor.sha256"):
                continue
            yield path


def _build_nodes_files_manifest(
    comfy_root: Path,
    nodes_manifest: list[dict[str, Any]],
    cas_dir: Path,
    *,
    on_file_start: Callable[[str, int, str], None] | None = None,
    on_file_progress: Callable[[str, int, int], None] | None = None,
) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    custom_nodes_root = comfy_root / "custom_nodes"
    for entry in nodes_manifest:
        install = entry.get("install") or {}
        folder_name = install.get("folder_name") or entry.get("id")
        if not folder_name:
            continue
        node_root = custom_nodes_root / folder_name
        if not node_root.exists():
            raise FileNotFoundError(str(node_root))
        for file_path in _iter_node_files(node_root):
            relative_path = safe_relative_path(str(file_path.relative_to(node_root)))
            relative_in_comfy = f"custom_nodes/{folder_name}/{relative_path}"
            digest = _hash_with_progress(
                file_path,
                on_file_start=on_file_start,
                on_file_progress=on_file_progress,
                item_name=relative_in_comfy,
                kind="custom_node",
            )
            cas_path = cas_dir / digest
            if not cas_path.exists():
                shutil.copyfile(file_path, cas_path)
            files.append(
                {
                    "folder_name": folder_name,
                    "relative_path": relative_path,
                    "sha256": digest,
                    "size": file_path.stat().st_size,
                    "kind": "custom_node",
                    "relative_path_in_comfyui": relative_in_comfy,
                }
            )
    return files


def _build_contents(
    *,
    inputs_manifest: list[dict[str, Any]],
    models_manifest: list[dict[str, Any]],
    nodes_files_manifest: list[dict[str, Any]],
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for entry in models_manifest:
        items.append(
            {
                "kind": "model",
                "display_name": entry.get("filename"),
                "relative_path_in_comfyui": entry.get("relative_path_in_comfyui"),
                "sha256": entry.get("sha256"),
                "size": entry.get("size"),
            }
        )
    for entry in inputs_manifest:
        items.append(
            {
                "kind": "input",
                "display_name": entry.get("original_name") or entry.get("filename"),
                "relative_path_in_comfyui": entry.get("relative_path_in_comfyui"),
                "sha256": entry.get("sha256"),
                "size": entry.get("size"),
            }
        )
    for entry in nodes_files_manifest:
        display = f"{entry.get('folder_name')}/{entry.get('relative_path')}"
        items.append(
            {
                "kind": "custom_node",
                "display_name": display,
                "relative_path_in_comfyui": entry.get("relative_path_in_comfyui"),
                "sha256": entry.get("sha256"),
                "size": entry.get("size"),
            }
        )
    totals = {
        "models": len(models_manifest),
        "inputs": len(inputs_manifest),
        "custom_node_files": len(nodes_files_manifest),
    }
    return {
        "created_at": time.time(),
        "totals": totals,
        "items": items,
    }


def _build_structure_preview(
    *,
    model_names: list[str],
    input_names: list[str],
    node_names: list[str],
    nodes_files_count: int,
) -> list[str]:
    def summarize(names: list[str], limit: int = 3) -> str:
        cleaned = [name for name in names if name]
        if not cleaned:
            return "(none)"
        shown = cleaned[:limit]
        remainder = len(cleaned) - len(shown)
        summary = ", ".join(shown)
        if remainder > 0:
            summary = f"{summary}, +{remainder} more"
        return summary

    return [
        f"Models ({len(model_names)}): {summarize(model_names)}",
        f"Inputs ({len(input_names)}): {summarize(input_names)}",
        f"Custom nodes ({len(node_names)} nodes / {nodes_files_count} files): {summarize(node_names)}",
    ]


def build_doctor_file(
    workflow: dict[str, Any],
    *,
    embed_weights: bool = True,
    embed_nodes: bool = True,
    on_structure_preview: Callable[[list[str], int], None] | None = None,
    on_file_start: Callable[[str, int, str], None] | None = None,
    on_file_progress: Callable[[str, int, int], None] | None = None,
    on_phase: Callable[[str, int, str | None], None] | None = None,
) -> DoctorPackage:
    report = analyze_workflow(workflow)
    nodes = workflow.get("nodes", []) or []
    links = workflow.get("links", []) or []
    logger.info(
        "Doctor export workflow stats: nodes=%s links=%s",
        len(nodes),
        len(links),
    )
    artifacts = report.get("artifacts", [])
    artifact_lines = "\n".join(
        f"- {artifact} (basename={Path(artifact).name})" for artifact in artifacts
    )
    logger.info(
        "Doctor export artifacts (normalized):\n%s",
        artifact_lines or "(none)",
    )
    inputs = report.get("inputs", [])
    input_lines = "\n".join(f"- {item}" for item in inputs)
    logger.info(
        "Doctor export inputs:\n%s",
        input_lines or "(none)",
    )
    artifact_sources = report.get("artifact_sources", {})
    trace_lines: list[str] = []
    for artifact in sorted(artifact_sources.keys()):
        for source in sorted(artifact_sources[artifact]):
            trace_lines.append(
                f'artifact="{artifact}" source_path="{source}"'
            )
    logger.info(
        "Doctor export artifact sources trace:\n%s",
        "\n".join(trace_lines) or "(none)",
    )
    lockfile = build_lockfile(workflow, report)
    comfy_info = detect_comfy_root()
    if not comfy_info.get("detected"):
        raise RuntimeError("ComfyUI root not detected")

    comfy_root = Path(comfy_info["path"])
    env = get_env_fingerprint()
    nodes_manifest = build_nodes_install_manifest(lockfile)

    ensure_runtime_dirs()
    temp_dir = mkdtemp_in_staging(prefix="doctor-package-")
    cas_dir = temp_dir / "cas"
    cas_dir.mkdir(parents=True, exist_ok=True)
    if on_phase:
        on_phase("prepare", 5, "Preparing export")

    missing_models: list[str] = []
    missing_inputs: list[str] = []
    missing_nodes: list[str] = []
    for artifact in lockfile.get("artifacts", []):
        filename = artifact.get("filename")
        target_dir = artifact.get("target_dir")
        source_path = artifact.get("source_path")
        url = artifact.get("url")
        if not filename or not target_dir:
            continue
        if source_path:
            file_path = Path(source_path)
        else:
            file_path = comfy_root / target_dir / filename
        if not embed_weights and url:
            continue
        if not file_path.exists():
            missing_models.append(str(file_path))
    for entry in lockfile.get("inputs_required", []):
        filename = entry.get("filename")
        if not filename:
            continue
        safe_name = safe_relative_path(filename)
        file_path = comfy_root / "input" / safe_name
        if not file_path.exists():
            missing_inputs.append(str(file_path))
    for entry in nodes_manifest:
        install = entry.get("install") or {}
        folder_name = install.get("folder_name") or entry.get("id")
        if not folder_name:
            continue
        folder_path = comfy_root / "custom_nodes" / folder_name
        if not folder_path.exists() and embed_nodes:
            missing_nodes.append(str(folder_path))
    if missing_models or missing_inputs or missing_nodes:
        raise DoctorExportError(
            "Missing required files for export",
            {
                "missing_models": missing_models,
                "missing_inputs": missing_inputs,
                "missing_nodes": missing_nodes,
            },
        )

    model_names: list[str] = []
    input_names: list[str] = []
    node_names: list[str] = []
    nodes_files_count = 0
    total_bytes = 0
    for artifact in lockfile.get("artifacts", []):
        filename = artifact.get("filename")
        target_dir = artifact.get("target_dir")
        url = artifact.get("url")
        if not filename or not target_dir:
            continue
        if not embed_weights and url:
            continue
        model_names.append(filename)
        file_path = Path(artifact.get("source_path") or (comfy_root / target_dir / filename))
        if file_path.exists():
            total_bytes += file_path.stat().st_size
    for entry in lockfile.get("inputs_required", []):
        filename = entry.get("filename")
        if not filename:
            continue
        safe_name = safe_relative_path(filename)
        input_names.append(safe_name)
        file_path = comfy_root / "input" / safe_name
        if file_path.exists():
            total_bytes += file_path.stat().st_size
    if embed_nodes:
        for entry in nodes_manifest:
            install = entry.get("install") or {}
            folder_name = install.get("folder_name") or entry.get("id")
            if not folder_name:
                continue
            node_names.append(folder_name)
            node_root = comfy_root / "custom_nodes" / folder_name
            if not node_root.exists():
                continue
            for file_path in _iter_node_files(node_root):
                nodes_files_count += 1
                total_bytes += file_path.stat().st_size

    if on_structure_preview:
        structure_preview = _build_structure_preview(
            model_names=model_names,
            input_names=input_names,
            node_names=node_names,
            nodes_files_count=nodes_files_count,
        )
        on_structure_preview(structure_preview, total_bytes)

    inputs_manifest = _build_inputs_manifest(
        comfy_root,
        lockfile,
        cas_dir,
        on_file_start=on_file_start,
        on_file_progress=on_file_progress,
    )
    embedded_models = _build_embedded_models(
        comfy_root,
        lockfile,
        cas_dir,
        embed_weights,
        on_file_start=on_file_start,
        on_file_progress=on_file_progress,
    )
    nodes_files_manifest = (
        _build_nodes_files_manifest(
            comfy_root,
            nodes_manifest,
            cas_dir,
            on_file_start=on_file_start,
            on_file_progress=on_file_progress,
        )
        if embed_nodes
        else []
    )

    workflow_path = temp_dir / "workflow" / "workflow.json"
    lock_path = temp_dir / "lock" / "comfy.lock.json"
    env_path = temp_dir / "env" / "env.json"
    nodes_path = temp_dir / "nodes" / "nodes.install.json"
    nodes_files_manifest_path = temp_dir / "nodes" / "files.manifest.json"
    inputs_manifest_path = temp_dir / "inputs" / "manifest.json"
    models_manifest_path = temp_dir / "models" / "manifest.json"
    meta_path = temp_dir / "meta" / "meta.json"
    contents_path = temp_dir / "meta" / "contents.json"

    rewritten_workflow = rewrite_workflow_paths(workflow, comfy_root=comfy_root)
    _write_json(workflow_path, rewritten_workflow)
    _write_json(lock_path, lockfile)
    _write_json(env_path, env)
    _write_json(nodes_path, nodes_manifest)
    _write_json(nodes_files_manifest_path, nodes_files_manifest)
    _write_json(inputs_manifest_path, inputs_manifest)
    _write_json(models_manifest_path, embedded_models)
    _write_json(
        contents_path,
        _build_contents(
            inputs_manifest=inputs_manifest,
            models_manifest=embedded_models,
            nodes_files_manifest=nodes_files_manifest,
        ),
    )
    _write_json(
        meta_path,
        {
            "schema_version": 1,
            "doctor_version": "0.1",
            "created_at": time.time(),
            "package_id": uuid.uuid4().hex,
        },
    )

    if on_phase:
        on_phase("package", 80, "Packaging archive")
    zip_path = temp_dir / "package.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zipf:
        _safe_add(zipf, workflow_path, Path("workflow/workflow.json"), compress=zipfile.ZIP_DEFLATED)
        _safe_add(zipf, lock_path, Path("lock/comfy.lock.json"), compress=zipfile.ZIP_DEFLATED)
        _safe_add(zipf, env_path, Path("env/env.json"), compress=zipfile.ZIP_DEFLATED)
        _safe_add(zipf, nodes_path, Path("nodes/nodes.install.json"), compress=zipfile.ZIP_DEFLATED)
        _safe_add(
            zipf,
            nodes_files_manifest_path,
            Path("nodes/files.manifest.json"),
            compress=zipfile.ZIP_DEFLATED,
        )
        _safe_add(zipf, inputs_manifest_path, Path("inputs/manifest.json"), compress=zipfile.ZIP_DEFLATED)
        _safe_add(zipf, models_manifest_path, Path("models/manifest.json"), compress=zipfile.ZIP_DEFLATED)
        _safe_add(zipf, meta_path, Path("meta/meta.json"), compress=zipfile.ZIP_DEFLATED)
        _safe_add(zipf, contents_path, Path("meta/contents.json"), compress=zipfile.ZIP_DEFLATED)
        for cas_file in cas_dir.iterdir():
            if cas_file.is_file():
                _safe_add(zipf, cas_file, Path("cas") / cas_file.name, compress=zipfile.ZIP_STORED)

    doctor_path = temp_dir / "package.doctor"
    if on_phase:
        on_phase("encrypt", 95, "Encrypting package")
    encrypt_file(zip_path, doctor_path, secret=DEFAULT_SECRET)
    return DoctorPackage(temp_dir=temp_dir, zip_path=zip_path, doctor_path=doctor_path)


def _safe_extract(zip_path: Path, dest_dir: Path) -> None:
    total_size = 0
    file_count = 0
    with zipfile.ZipFile(zip_path, "r") as zipf:
        for info in zipf.infolist():
            name = info.filename
            if name.startswith("/") or ".." in Path(name).parts:
                raise DoctorCryptoError("DOCTOR_PATH_TRAVERSAL")
            is_symlink = (info.external_attr >> 16) & 0o170000 == 0o120000
            if is_symlink:
                raise DoctorCryptoError("DOCTOR_SYMLINK_FORBIDDEN")
            if info.file_size > MAX_SINGLE_FILE:
                raise DoctorCryptoError("DOCTOR_LIMIT_EXCEEDED")
            total_size += info.file_size
            file_count += 1
            if total_size > MAX_TOTAL_SIZE or file_count > MAX_FILES:
                raise DoctorCryptoError("DOCTOR_LIMIT_EXCEEDED")

        for info in zipf.infolist():
            target = dest_dir / info.filename
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipf.open(info, "r") as source, target.open("wb") as dest:
                shutil.copyfileobj(source, dest, length=1024 * 1024)


def decrypt_and_extract(doctor_path: Path, output_dir: Path) -> Path:
    zip_path = output_dir / "package.zip"
    decrypt_file(doctor_path, zip_path, secret=DEFAULT_SECRET)
    extract_dir = output_dir / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)
    _safe_extract(zip_path, extract_dir)
    return extract_dir


def load_package(extract_dir: Path) -> dict[str, Any]:
    workflow = json.loads((extract_dir / "workflow" / "workflow.json").read_text(encoding="utf-8"))
    lockfile = json.loads((extract_dir / "lock" / "comfy.lock.json").read_text(encoding="utf-8"))
    env = json.loads((extract_dir / "env" / "env.json").read_text(encoding="utf-8"))
    nodes = json.loads((extract_dir / "nodes" / "nodes.install.json").read_text(encoding="utf-8"))
    nodes_files_manifest_path = extract_dir / "nodes" / "files.manifest.json"
    nodes_files_manifest = []
    if nodes_files_manifest_path.exists():
        nodes_files_manifest = json.loads(nodes_files_manifest_path.read_text(encoding="utf-8"))
    inputs_manifest = json.loads((extract_dir / "inputs" / "manifest.json").read_text(encoding="utf-8"))
    models_manifest = json.loads((extract_dir / "models" / "manifest.json").read_text(encoding="utf-8"))
    meta = json.loads((extract_dir / "meta" / "meta.json").read_text(encoding="utf-8"))
    contents_path = extract_dir / "meta" / "contents.json"
    contents = None
    if contents_path.exists():
        contents = json.loads(contents_path.read_text(encoding="utf-8"))
    cas_dir = extract_dir / "cas"
    return {
        "workflow": workflow,
        "lockfile": lockfile,
        "env": env,
        "nodes": nodes,
        "nodes_files_manifest": nodes_files_manifest,
        "inputs_manifest": inputs_manifest,
        "models_manifest": models_manifest,
        "meta": meta,
        "contents": contents,
        "cas_dir": cas_dir,
    }


def load_package_from_zip(zip_path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(zip_path, "r") as zipf:
        workflow = json.loads(zipf.read("workflow/workflow.json"))
        lockfile = json.loads(zipf.read("lock/comfy.lock.json"))
        env = json.loads(zipf.read("env/env.json"))
        nodes = json.loads(zipf.read("nodes/nodes.install.json"))
        nodes_files_manifest = []
        try:
            nodes_files_manifest = json.loads(zipf.read("nodes/files.manifest.json"))
        except KeyError:
            nodes_files_manifest = []
        inputs_manifest = json.loads(zipf.read("inputs/manifest.json"))
        models_manifest = json.loads(zipf.read("models/manifest.json"))
        meta = json.loads(zipf.read("meta/meta.json"))
        contents = None
        try:
            contents = json.loads(zipf.read("meta/contents.json"))
        except KeyError:
            contents = None
    return {
        "workflow": workflow,
        "lockfile": lockfile,
        "env": env,
        "nodes": nodes,
        "nodes_files_manifest": nodes_files_manifest,
        "inputs_manifest": inputs_manifest,
        "models_manifest": models_manifest,
        "meta": meta,
        "contents": contents,
    }
