from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict


def _check_ffmpeg() -> dict[str, Any]:
    if os.name == "nt":
        result = subprocess.run(
            ["where", "ffmpeg"], capture_output=True, text=True, check=False
        )
        if result.returncode == 0:
            return {"ok": True, "detail": result.stdout.strip()}
        return {"ok": False, "detail": result.stderr.strip() or "ffmpeg not found"}

    location = shutil.which("ffmpeg")
    if location:
        return {"ok": True, "detail": location}
    return {"ok": False, "detail": "ffmpeg not found"}


def detect_comfy_root() -> dict[str, Any]:
    env_root = os.environ.get("COMFYUI_ROOT")
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        models_dir = candidate / "models"
        custom_nodes_dir = candidate / "custom_nodes"
        if models_dir.exists() and custom_nodes_dir.exists():
            return {
                "detected": True,
                "path": str(candidate),
                "detail": "ComfyUI root detected via COMFYUI_ROOT",
            }

    current_file = Path(__file__).resolve()
    comfy_root = None
    for parent in current_file.parents:
        if parent.name.lower() == "custom_nodes":
            comfy_root = parent.parent
            break

    if comfy_root:
        models_dir = comfy_root / "models"
        custom_nodes_dir = comfy_root / "custom_nodes"
        if models_dir.exists() and custom_nodes_dir.exists():
            return {
                "detected": True,
                "path": str(comfy_root),
                "detail": "ComfyUI root detected via plugin path",
            }

    return {
        "detected": False,
        "path": str(comfy_root or Path.cwd()),
        "detail": "ComfyUI root not detected; set COMFYUI_ROOT if needed",
    }


def get_env_fingerprint() -> dict[str, Any]:
    env: dict[str, Any] = {
        "python": sys.version,
        "platform": {
            "name": platform.platform(),
            "machine": platform.machine(),
        },
    }

    try:
        import torch  # noqa: WPS433

        torch_info: dict[str, Any] = {
            "ok": True,
            "version": getattr(torch, "__version__", None),
            "cuda_available": torch.cuda.is_available(),
            "cuda_version": getattr(torch.version, "cuda", None),
        }
        if torch_info["cuda_available"]:
            try:
                torch_info["gpu_name"] = torch.cuda.get_device_name(0)
                props = torch.cuda.get_device_properties(0)
                torch_info["vram_total_gb"] = round(props.total_memory / 1024**3, 2)
                torch_info["capability"] = f"{props.major}.{props.minor}"
            except Exception as exc:  # noqa: BLE001
                torch_info["gpu_error"] = f"{type(exc).__name__}: {exc}"
        try:
            torch_info["cudnn"] = torch.backends.cudnn.version()
        except Exception:  # noqa: BLE001
            torch_info["cudnn"] = None
        env["torch"] = torch_info
    except Exception as exc:  # noqa: BLE001
        env["torch"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    return env


def run_preflight() -> Dict[str, Any]:
    ffmpeg = _check_ffmpeg()
    root = detect_comfy_root()
    env = get_env_fingerprint()

    models_dir = {
        "ok": False,
        "path": None,
    }
    if root.get("detected"):
        root_path = Path(root["path"])
        models_path = root_path / "models"
        models_dir = {
            "ok": models_path.exists(),
            "path": str(models_path),
        }

    notes = []
    if not root.get("detected"):
        notes.append("Set COMFYUI_ROOT or install ComfyUI-Doctor under ComfyUI/custom_nodes.")

    return {
        "ffmpeg": ffmpeg,
        "comfy_root": root,
        "models_dir": models_dir,
        "env": env,
        "notes": notes,
    }
