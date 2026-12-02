from __future__ import annotations

import os
from pathlib import Path

from doctor.pro_doctorfile import _build_nodes_files_manifest


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("data", encoding="utf-8")


def test_nodes_files_manifest_skips_git_and_symlink(tmp_path: Path) -> None:
    comfy_root = tmp_path / "ComfyUI"
    node_root = comfy_root / "custom_nodes" / "MyNode"
    good_file = node_root / "modules" / "node.py"
    _touch(good_file)
    _touch(node_root / ".git" / "config")
    _touch(node_root / "__pycache__" / "cache.pyc")
    if hasattr(os, "symlink"):
        symlink_target = node_root / "symlink.py"
        os.symlink(good_file, symlink_target)

    cas_dir = tmp_path / "cas"
    cas_dir.mkdir(parents=True, exist_ok=True)
    nodes_manifest = [
        {
            "id": "MyNode",
            "install": {"folder_name": "MyNode"},
        }
    ]

    manifest = _build_nodes_files_manifest(comfy_root, nodes_manifest, cas_dir)
    relative_paths = {entry["relative_path"] for entry in manifest}

    assert "modules/node.py" in relative_paths
    assert ".git/config" not in relative_paths
    assert "__pycache__/cache.pyc" not in relative_paths
