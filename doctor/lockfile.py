from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from .analyze import MODEL_EXTS, analyze_workflow
from .preflight import detect_comfy_root
from .utils.fs import find_all_by_filename
from .utils.hash import sha256_file
from .utils.paths import normalize_model_path, normalize_relative_path


def _target_dir_for_filename(filename: str) -> str:
    lowered = filename.lower()
    if "vae" in lowered:
        return "models/vae"
    if "umt5" in lowered or "text_encoder" in lowered or "clip" in lowered:
        return "models/text_encoders"
    if "control" in lowered:
        return "models/controlnet"
    if Path(lowered).suffix in MODEL_EXTS:
        return "models/diffusion_models"
    return "models/unknown"


def _target_dir_for_directory(directory: str) -> str:
    normalized = directory.strip().lower()
    if normalized == "vae":
        return "models/vae"
    if normalized == "text_encoders":
        return "models/text_encoders"
    if normalized == "diffusion_models":
        return "models/diffusion_models"
    if normalized == "controlnet":
        return "models/controlnet"
    normalized_dir = normalize_relative_path(normalized)
    if normalized_dir:
        return f"models/{normalized_dir}"
    return ""


def _input_kind(filename: str) -> str:
    lowered = filename.lower()
    if lowered.endswith((".mp4", ".mov", ".mkv", ".webm", ".avi")):
        return "video"
    if lowered.endswith((".png", ".jpg", ".jpeg", ".webp")):
        return "image"
    return "file"


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def _env_float(name: str) -> float | None:
    raw = os.environ.get(name)
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _resolve_model_path(
    comfy_root: Path,
    relative_path: str,
    *,
    directory_hint: str | None = None,
) -> dict[str, Any]:
    models_dir = comfy_root / "models"
    normalized = normalize_model_path(relative_path)
    if not normalized:
        return {"status": "INVALID", "relative_path": relative_path, "matches": []}
    basename = Path(normalized).name
    expected_dir: Path | None = None
    if "/" in normalized:
        expected_dir = models_dir / Path(normalized).parent
    elif directory_hint:
        normalized_dir = normalize_relative_path(directory_hint)
        if normalized_dir:
            expected_dir = models_dir / normalized_dir
    matches: list[Path] = []
    if "/" in normalized:
        candidate = models_dir / normalized
        if candidate.exists():
            matches = [candidate]
    if not matches and expected_dir:
        candidate = expected_dir / basename
        if candidate.exists():
            matches = [candidate]
    if not matches and models_dir.exists():
        matches = find_all_by_filename(models_dir, basename)

    status = "MISSING"
    selected: Path | None = None
    if len(matches) == 1:
        status = "OK"
        selected = matches[0]
    elif len(matches) > 1:
        status = "DUPLICATE"
        if expected_dir:
            for match in matches:
                if match.parent == expected_dir:
                    selected = match
                    status = "OK_DUPLICATE_PREFERRED"
                    break

    target_dir = ""
    if selected:
        try:
            target_dir = str(selected.parent.relative_to(comfy_root)).replace("\\", "/")
        except ValueError:
            target_dir = ""
    return {
        "status": status,
        "relative_path": normalized,
        "basename": basename,
        "selected": selected,
        "matches": matches,
        "target_dir": target_dir,
        "expected_dir": str(expected_dir) if expected_dir else None,
    }


def build_local_checks(lockfile: Dict[str, Any], comfy_root: Path | None) -> Dict[str, Any]:
    models_checks: list[dict[str, Any]] = []
    inputs_checks: list[dict[str, Any]] = []
    if not comfy_root:
        return {"models": models_checks, "inputs": inputs_checks}

    models_dir = comfy_root / "models"
    input_dir = comfy_root / "input"

    for artifact in lockfile.get("artifacts", []):
        filename = artifact.get("filename")
        target_dir = artifact.get("target_dir", "")
        if not filename or not target_dir:
            continue
        expected_path = comfy_root / target_dir / filename
        found_paths = (
            find_all_by_filename(models_dir, filename) if models_dir.exists() else []
        )
        status = "MISSING"
        if expected_path.exists():
            status = "OK"
            if len(found_paths) > 1:
                status = "DUPLICATE"
        elif found_paths:
            status = "DUPLICATE" if len(found_paths) > 1 else "WRONG_PLACE"
        models_checks.append(
            {
                "filename": filename,
                "expected_path": str(expected_path),
                "status": status,
                "found_paths": [str(path) for path in found_paths],
                "sha256": artifact.get("sha256"),
            }
        )

    for entry in lockfile.get("inputs_required", []):
        filename = entry.get("filename")
        if not filename:
            continue
        basename = Path(filename).name
        expected_path = input_dir / filename
        search_root = input_dir if input_dir.exists() else comfy_root
        found_paths = find_all_by_filename(search_root, basename) if search_root else []
        if expected_path.exists():
            status = "OK"
        elif found_paths:
            status = "FOUND_ELSEWHERE"
        else:
            status = "MISSING"
        inputs_checks.append(
            {
                "filename": filename,
                "expected_path": str(expected_path),
                "status": status,
                "found_paths": [str(path) for path in found_paths],
            }
        )

    return {"models": models_checks, "inputs": inputs_checks}


def build_lockfile(workflow: Dict[str, Any], report: Dict[str, Any] | None = None) -> Dict[str, Any]:
    if report is None:
        report = analyze_workflow(workflow)

    custom_group: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in report.get("custom_nodes", []):
        source_kind = entry.get("source_kind")
        node_type = entry.get("node_type")
        ref = entry.get("ref")
        if source_kind == "cnr":
            key = ("cnr", entry.get("cnr_id"))
            label = "cnr_id"
        else:
            key = ("aux", entry.get("aux_id"))
            label = "aux_id"

        if key not in custom_group:
            custom_group[key] = {
                "source_kind": source_kind,
                label: key[1],
                "ref": ref,
                "node_types": [],
            }
        if node_type:
            custom_group[key]["node_types"].append(node_type)

    for entry in custom_group.values():
        entry["node_types"] = sorted(set(entry.get("node_types", [])))

    artifact_url_map = report.get("artifact_url_map", {})
    artifact_directory_map = report.get("artifact_directory_map", {})
    comfy_root_info = detect_comfy_root()
    comfy_root_path = None
    if comfy_root_info.get("detected"):
        comfy_root_path = Path(comfy_root_info["path"])

    hash_enabled = _env_flag("DOCTOR_HASH", True)
    hash_skip_missing = _env_flag("DOCTOR_HASH_SKIP_MISSING", True)
    hash_max_gb = _env_float("DOCTOR_HASH_MAX_GB")

    hash_issues: list[dict[str, Any]] = []
    issues = list(report.get("issues", []))
    artifacts = []
    for relative_path in report.get("artifacts", []):
        normalized = normalize_model_path(relative_path)
        if not normalized:
            continue
        filename = Path(normalized).name
        target_dir = ""
        directory = artifact_directory_map.get(relative_path) or artifact_directory_map.get(filename)
        if isinstance(directory, str):
            target_dir = _target_dir_for_directory(directory)
        resolution = None
        if comfy_root_path:
            resolution = _resolve_model_path(
                comfy_root_path,
                normalized,
                directory_hint=directory if isinstance(directory, str) else None,
            )
            resolved_target = resolution.get("target_dir")
            if resolved_target:
                target_dir = resolved_target
        if not target_dir:
            target_dir = _target_dir_for_filename(filename)
        sha256 = None
        source_path = None
        if resolution and resolution.get("selected") is not None:
            source_path = resolution["selected"]
        if comfy_root_path and target_dir:
            expected_path = comfy_root_path / target_dir / filename
            if expected_path.exists():
                if hash_enabled:
                    size_gb = expected_path.stat().st_size / 1024**3
                    if hash_max_gb is not None and size_gb > hash_max_gb:
                        sha256 = None
                        hash_issues.append(
                            {
                                "code": "HASH_SKIPPED_LARGE",
                                "severity": "info",
                                "detail": (
                                    f"Skipped hashing {filename} ({size_gb:.2f} GB > {hash_max_gb} GB)"
                                ),
                            }
                        )
                    else:
                        sha256, error = sha256_file(expected_path)
                        if error:
                            hash_issues.append(
                                {
                                    "code": "HASH_ERROR",
                                    "severity": "warn",
                                    "detail": f"Failed to hash {filename}: {error}",
                                }
                            )
            elif not hash_skip_missing:
                sha256 = None
        if resolution:
            status = resolution.get("status")
            if status == "DUPLICATE":
                issues.append(
                    {
                        "code": "MODEL_DUPLICATE",
                        "severity": "warn",
                        "detail": f"Duplicate model files found for {filename}",
                    }
                )
            elif status == "INVALID":
                issues.append(
                    {
                        "code": "MODEL_PATH_INVALID",
                        "severity": "warn",
                        "detail": f"Invalid model path: {relative_path}",
                    }
                )
            elif status == "MISSING":
                issues.append(
                    {
                        "code": "MODEL_MISSING",
                        "severity": "warn",
                        "detail": f"Model missing: {filename}",
                    }
                )
        url = artifact_url_map.get(normalized) or artifact_url_map.get(filename)
        artifacts.append(
            {
                "filename": filename,
                "relative_path": normalized,
                "kind": "model",
                "target_dir": target_dir,
                "url": url,
                "sha256": sha256,
                "source_path": str(source_path) if source_path else None,
            }
        )

    inputs_required = []
    for filename in report.get("inputs", []):
        inputs_required.append({"filename": filename, "kind": _input_kind(filename)})

    system_deps = []
    if report.get("system_deps_detail"):
        system_deps = list(report.get("system_deps_detail", []))
    else:
        for dep in report.get("system_deps", []):
            system_deps.append({"name": dep, "reason": "video pipeline detected"})

    issues.extend(hash_issues)
    if not comfy_root_path:
        issues.append(
            {
                "code": "COMFY_ROOT_UNKNOWN",
                "severity": "info",
                "detail": "ComfyUI root not detected; local model checks and hashing skipped.",
            }
        )

    lockfile = {
        "lock_version": "0.1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "workflow_format": "ui_workflow",
        "custom_nodes": list(custom_group.values()),
        "artifacts": artifacts,
        "inputs_required": inputs_required,
        "system_deps": system_deps,
        "issues": issues,
    }

    local_checks = build_local_checks(lockfile, comfy_root_path)
    lockfile["local_checks"] = local_checks

    for model in local_checks.get("models", []):
        status = model.get("status")
        if status == "MISSING":
            issues.append(
                {
                    "code": "MODEL_MISSING",
                    "severity": "warn",
                    "detail": f"Model missing: {model.get('filename')}",
                }
            )
        elif status == "WRONG_PLACE":
            issues.append(
                {
                    "code": "MODEL_WRONG_PLACE",
                    "severity": "warn",
                    "detail": (
                        f"Model in wrong place: {model.get('filename')}"
                    ),
                }
            )
        elif status == "DUPLICATE":
            issues.append(
                {
                    "code": "MODEL_DUPLICATE",
                    "severity": "warn",
                    "detail": (
                        f"Duplicate model files found for {model.get('filename')}"
                    ),
                }
            )

    for entry in local_checks.get("inputs", []):
        if entry.get("status") == "MISSING":
            issues.append(
                {
                    "code": "INPUT_MISSING",
                    "severity": "warn",
                    "detail": f"Input missing: {entry.get('filename')}",
                }
            )

    lockfile["issues"] = issues
    return lockfile
