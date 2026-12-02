from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from pytest import MonkeyPatch

from doctor.pro_import import JobState, _apply_install
from doctor.utils.crypto import encrypt_file
from doctor.utils.runtime_paths import get_doctor_cache_dir


def _build_doctor_package(root: Path, zip_path: Path) -> dict[str, str]:
    cas_dir = root / "cas"
    cas_dir.mkdir(parents=True, exist_ok=True)

    model_bytes = b"model-data"
    input_bytes = b"input-data"
    node_bytes = b"node-data"

    model_sha = hashlib.sha256(model_bytes).hexdigest()
    input_sha = hashlib.sha256(input_bytes).hexdigest()
    node_sha = hashlib.sha256(node_bytes).hexdigest()

    _write_blob(cas_dir, model_sha, model_bytes)
    _write_blob(cas_dir, input_sha, input_bytes)
    _write_blob(cas_dir, node_sha, node_bytes)

    models_manifest = [
        {
            "filename": "model.safetensors",
            "relative_path": "model.safetensors",
            "target_dir": "models/checkpoints",
            "sha256": model_sha,
            "size": len(model_bytes),
            "kind": "model",
            "relative_path_in_comfyui": "models/checkpoints/model.safetensors",
        }
    ]
    inputs_manifest = [
        {
            "original_name": "input.png",
            "sha256": input_sha,
            "size": len(input_bytes),
            "kind": "input",
            "relative_path_in_comfyui": "input/input.png",
        }
    ]
    nodes_files_manifest = [
        {
            "folder_name": "embedded_node",
            "relative_path": "node.py",
            "sha256": node_sha,
            "size": len(node_bytes),
            "kind": "custom_node",
            "relative_path_in_comfyui": "custom_nodes/embedded_node/node.py",
        }
    ]

    workflow = {"nodes": [], "links": []}
    lockfile = {
        "artifacts": [
            {
                "filename": "model.safetensors",
                "target_dir": "models/checkpoints",
                "sha256": model_sha,
                "size": len(model_bytes),
            }
        ],
        "inputs_required": [{"filename": "input.png"}],
    }

    content = {
        "workflow/workflow.json": json.dumps(workflow).encode(),
        "lock/comfy.lock.json": json.dumps(lockfile).encode(),
        "env/env.json": json.dumps({}).encode(),
        "nodes/nodes.install.json": json.dumps([{"id": "embedded_node"}]).encode(),
        "nodes/files.manifest.json": json.dumps(nodes_files_manifest).encode(),
        "inputs/manifest.json": json.dumps(inputs_manifest).encode(),
        "models/manifest.json": json.dumps(models_manifest).encode(),
        "meta/meta.json": json.dumps({"schema_version": 1}).encode(),
    }

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zipf:
        for name, payload in content.items():
            zipf.writestr(name, payload)
        for blob_path in cas_dir.iterdir():
            zipf.write(blob_path, arcname=f"cas/{blob_path.name}", compress_type=zipfile.ZIP_STORED)

    return {
        "model_sha": model_sha,
        "input_sha": input_sha,
        "node_sha": node_sha,
    }


def _write_blob(cas_dir: Path, name: str, data: bytes) -> Path:
    path = cas_dir / name
    path.write_bytes(data)
    return path


def test_import_cache_dedup(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    comfy_root = tmp_path / "ComfyUI"
    (comfy_root / "models" / "checkpoints").mkdir(parents=True, exist_ok=True)
    (comfy_root / "input").mkdir(parents=True, exist_ok=True)
    (comfy_root / "custom_nodes").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COMFYUI_ROOT", str(comfy_root))
    plugin_root = tmp_path / "ComfyUI-Doctor"
    (plugin_root / "doctor").mkdir(parents=True, exist_ok=True)
    (plugin_root / "web").mkdir(parents=True, exist_ok=True)
    (plugin_root / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("COMFYUI_DOCTOR_ROOT", str(plugin_root))

    package_dir = tmp_path / "package"
    package_dir.mkdir()
    zip_path = package_dir / "package.zip"
    shas = _build_doctor_package(package_dir, zip_path)
    doctor_path = package_dir / "package.doctor"
    encrypt_file(zip_path, doctor_path)

    job = JobState(job_id="job-1", created_at=0.0)
    _apply_install(job, doctor_path)

    cache_dir = get_doctor_cache_dir()
    cache_model = cache_dir / shas["model_sha"]
    cache_input = cache_dir / shas["input_sha"]
    cache_node = cache_dir / shas["node_sha"]
    assert cache_model.exists()
    assert cache_input.exists()
    assert cache_node.exists()

    target_model = comfy_root / "models" / "checkpoints" / "model.safetensors"
    target_input = comfy_root / "input" / "input.png"
    target_node = comfy_root / "custom_nodes" / "embedded_node" / "node.py"

    model_mtime = target_model.stat().st_mtime
    input_mtime = target_input.stat().st_mtime
    node_mtime = target_node.stat().st_mtime

    job2 = JobState(job_id="job-2", created_at=0.0)
    _apply_install(job2, doctor_path)

    assert target_model.stat().st_mtime == model_mtime
    assert target_input.stat().st_mtime == input_mtime
    assert target_node.stat().st_mtime == node_mtime
