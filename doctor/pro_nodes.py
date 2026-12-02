from __future__ import annotations

import configparser
import inspect
import subprocess
from pathlib import Path
from typing import Any

from .preflight import detect_comfy_root


def _git_info(repo_path: Path) -> dict[str, str] | None:
    if not (repo_path / ".git").exists():
        return None
    origin_url = None
    config_path = repo_path / ".git" / "config"
    if config_path.exists():
        parser = configparser.ConfigParser()
        parser.read(config_path)
        if parser.has_section('remote "origin"'):
            origin_url = parser.get('remote "origin"', 'url', fallback=None)

    commit = None
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            commit = result.stdout.strip()
    except Exception:
        commit = None

    if not origin_url and not commit:
        return None
    return {"origin_url": origin_url, "commit": commit}


def _requirements_content(folder: Path) -> str | None:
    req_path = folder / "requirements.txt"
    if req_path.exists():
        return req_path.read_text(encoding="utf-8", errors="ignore")
    return None


def _find_custom_node_folder(node_types: list[str]) -> Path | None:
    try:
        import nodes  # noqa: WPS433

        mappings = getattr(nodes, "NODE_CLASS_MAPPINGS", {})
        for node_type in node_types:
            cls = mappings.get(node_type)
            if not cls:
                continue
            module = inspect.getmodule(cls)
            if not module:
                continue
            file_path = inspect.getfile(module)
            path = Path(file_path).resolve()
            for parent in path.parents:
                if parent.name == "custom_nodes":
                    relative = path.relative_to(parent)
                    if relative.parts:
                        return parent / relative.parts[0]
    except Exception:
        return None
    return None


def _fallback_folder(comfy_root: Path, identifier: str | None) -> Path | None:
    if not identifier:
        return None
    if "/" in identifier:
        folder_name = identifier.split("/")[-1]
    else:
        folder_name = identifier
    candidate = comfy_root / "custom_nodes" / folder_name
    if candidate.exists():
        return candidate
    # case-insensitive search
    for child in (comfy_root / "custom_nodes").iterdir():
        if child.is_dir() and child.name.lower() == folder_name.lower():
            return child
    return None


def build_nodes_install_manifest(lockfile: dict[str, Any]) -> list[dict[str, Any]]:
    root_info = detect_comfy_root()
    comfy_root = Path(root_info["path"]) if root_info.get("detected") else None

    manifest: list[dict[str, Any]] = []
    for entry in lockfile.get("custom_nodes", []):
        node_types = entry.get("node_types") or []
        folder_path = _find_custom_node_folder(node_types)
        if not folder_path and comfy_root:
            identifier = entry.get("cnr_id") or entry.get("aux_id")
            folder_path = _fallback_folder(comfy_root, identifier)

        install: dict[str, Any] = {"folder_name": None, "git": None, "pip": None}
        if folder_path:
            install["folder_name"] = folder_path.name
            git_info = _git_info(folder_path)
            if git_info:
                install["git"] = git_info
            requirements = _requirements_content(folder_path)
            if requirements:
                install["pip"] = {"requirements_txt": requirements}
        manifest.append(
            {
                "id_kind": entry.get("source_kind"),
                "id": entry.get("cnr_id") or entry.get("aux_id"),
                "ref": entry.get("ref"),
                "node_types": node_types,
                "install": install,
            }
        )
    return manifest
