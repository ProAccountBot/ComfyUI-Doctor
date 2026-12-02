from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from pytest import MonkeyPatch

from doctor.pro_import import JobState, _apply_install, _calculate_workers
from doctor.utils.crypto import encrypt_file


def test_calculate_workers(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr("doctor.pro_import.os.cpu_count", lambda: 4)
    assert _calculate_workers(1) == 2
    assert _calculate_workers(3) == 3
    assert _calculate_workers(10) == 4


def test_parallel_install_inputs(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    comfy_root = tmp_path / "ComfyUI"
    (comfy_root / "models").mkdir(parents=True, exist_ok=True)
    (comfy_root / "input").mkdir(parents=True, exist_ok=True)
    (comfy_root / "custom_nodes").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COMFYUI_ROOT", str(comfy_root))

    package_dir = tmp_path / "package"
    package_dir.mkdir()
    cas_dir = package_dir / "cas"
    cas_dir.mkdir()

    inputs_manifest = []
    for idx in range(12):
        payload = f"input-{idx}".encode()
        sha = hashlib.sha256(payload).hexdigest()
        blob_path = cas_dir / sha
        blob_path.write_bytes(payload)
        inputs_manifest.append(
            {
                "original_name": f"input-{idx}.txt",
                "sha256": sha,
                "size": len(payload),
                "kind": "input",
                "relative_path_in_comfyui": f"input/input-{idx}.txt",
            }
        )

    lockfile = {"artifacts": [], "inputs_required": []}
    content = {
        "workflow/workflow.json": json.dumps({"nodes": [], "links": []}).encode(),
        "lock/comfy.lock.json": json.dumps(lockfile).encode(),
        "env/env.json": json.dumps({}).encode(),
        "nodes/nodes.install.json": json.dumps([]).encode(),
        "nodes/files.manifest.json": json.dumps([]).encode(),
        "inputs/manifest.json": json.dumps(inputs_manifest).encode(),
        "models/manifest.json": json.dumps([]).encode(),
        "meta/meta.json": json.dumps({"schema_version": 1}).encode(),
    }

    zip_path = package_dir / "package.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zipf:
        for name, payload in content.items():
            zipf.writestr(name, payload)
        for blob_path in cas_dir.iterdir():
            zipf.write(blob_path, arcname=f"cas/{blob_path.name}", compress_type=zipfile.ZIP_STORED)

    doctor_path = package_dir / "package.doctor"
    encrypt_file(zip_path, doctor_path)

    job = JobState(job_id="job-parallel", created_at=0.0)
    _apply_install(job, doctor_path, restore_models=False, install_nodes=False)

    for idx in range(12):
        assert (comfy_root / "input" / f"input-{idx}.txt").exists()
