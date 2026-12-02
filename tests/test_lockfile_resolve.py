from __future__ import annotations

from pathlib import Path

from doctor.lockfile import _resolve_model_path


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("data", encoding="utf-8")


def test_resolve_model_path_with_subfolder(tmp_path: Path) -> None:
    comfy_root = tmp_path / "ComfyUI"
    model_path = comfy_root / "models" / "loras" / "style.safetensors"
    _touch(model_path)

    result = _resolve_model_path(comfy_root, "loras/style.safetensors")
    assert result["status"] == "OK"
    assert result["target_dir"] == "models/loras"
    assert result["basename"] == "style.safetensors"


def test_resolve_model_path_basename_search(tmp_path: Path) -> None:
    comfy_root = tmp_path / "ComfyUI"
    model_path = comfy_root / "models" / "checkpoints" / "base.safetensors"
    _touch(model_path)

    result = _resolve_model_path(comfy_root, "base.safetensors")
    assert result["status"] == "OK"
    assert result["target_dir"] == "models/checkpoints"


def test_resolve_model_path_duplicate(tmp_path: Path) -> None:
    comfy_root = tmp_path / "ComfyUI"
    _touch(comfy_root / "models" / "a" / "dup.safetensors")
    _touch(comfy_root / "models" / "b" / "dup.safetensors")

    result = _resolve_model_path(comfy_root, "dup.safetensors")
    assert result["status"] == "DUPLICATE"
