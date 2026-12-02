from __future__ import annotations

from doctor.utils.paths import normalize_input_path, normalize_model_path


def test_normalize_input_path_preserves_subfolders() -> None:
    assert normalize_input_path("videos/clip.mp4") == "videos/clip.mp4"
    assert normalize_input_path("input/videos/clip.mp4") == "videos/clip.mp4"
    assert normalize_input_path("input\\videos\\clip.mp4") == "videos/clip.mp4"


def test_normalize_input_path_blocks_traversal() -> None:
    assert normalize_input_path("../secrets.txt") == ""
    assert normalize_input_path("input/../secrets.txt") == ""


def test_normalize_model_path_preserves_subfolders() -> None:
    assert normalize_model_path("loras/style.safetensors") == "loras/style.safetensors"
    assert normalize_model_path("models/loras/style.safetensors") == "loras/style.safetensors"

