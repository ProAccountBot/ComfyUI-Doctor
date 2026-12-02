from __future__ import annotations

import sys
from pathlib import Path

from doctor.utils.crypto import encrypt_file
from doctor.utils.runtime_paths import get_doctor_staging_tmp_dir


def _write_module(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _clear_runtime_modules() -> None:
    for name in list(sys.modules):
        if name == "folder_paths" or name.startswith("comfy") or name.startswith("safetensors"):
            sys.modules.pop(name, None)


def test_install_runtime_patches_reuses_existing_modules(tmp_path, monkeypatch):
    _clear_runtime_modules()
    _write_module(tmp_path / "comfy" / "__init__.py", "")
    _write_module(
        tmp_path / "comfy" / "utils.py",
        "def load_torch_file(path, *args, **kwargs):\n"
        "    return f'loaded:{path}'\n",
    )
    _write_module(
        tmp_path / "folder_paths.py",
        "def get_full_path(path):\n"
        "    return path\n",
    )
    _write_module(
        tmp_path / "safetensors" / "__init__.py",
        "def safe_open(path, *args, **kwargs):\n"
        "    return f'safe_open:{path}'\n",
    )
    _write_module(
        tmp_path / "safetensors" / "torch.py",
        "def load_file(path, *args, **kwargs):\n"
        "    return f'safe:{path}'\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    import comfy.utils  # noqa: PLC0415
    import folder_paths  # noqa: PLC0415
    import safetensors  # noqa: PLC0415
    import safetensors.torch  # noqa: PLC0415

    comfy_utils_module_id = id(sys.modules["comfy.utils"])

    from doctor import protected_runtime  # noqa: PLC0415

    monkeypatch.setattr(protected_runtime, "_PATCHED", False)

    assert protected_runtime.install_runtime_patches() is True
    assert id(sys.modules["comfy.utils"]) == comfy_utils_module_id
    assert getattr(comfy.utils.load_torch_file, "__doctor_patched__", False) is True
    assert getattr(safetensors.safe_open, "__doctor_patched__", False) is True
    assert comfy.utils.load_torch_file("missing") == "loaded:missing"


def test_install_runtime_patches_without_safetensors(tmp_path, monkeypatch):
    _clear_runtime_modules()
    _write_module(tmp_path / "comfy" / "__init__.py", "")
    _write_module(
        tmp_path / "comfy" / "utils.py",
        "def load_torch_file(path, *args, **kwargs):\n"
        "    return f'loaded:{path}'\n",
    )
    _write_module(
        tmp_path / "folder_paths.py",
        "def get_full_path(path):\n"
        "    return path\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    import comfy.utils  # noqa: PLC0415
    import folder_paths  # noqa: PLC0415

    from doctor import protected_runtime  # noqa: PLC0415

    monkeypatch.setattr(protected_runtime, "_PATCHED", False)
    sys.modules.pop("safetensors", None)
    sys.modules.pop("safetensors.torch", None)

    assert protected_runtime.install_runtime_patches() is True
    assert getattr(comfy.utils.load_torch_file, "__doctor_patched__", False) is True


def test_decrypt_to_tmp_ignores_fsync_error(tmp_path, monkeypatch):
    plugin_root = tmp_path / "plugin"
    (plugin_root / "doctor").mkdir(parents=True)
    (plugin_root / "web").mkdir(parents=True)
    (plugin_root / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("COMFYUI_DOCTOR_ROOT", str(plugin_root))

    plaintext = b"protected-bytes"
    plain_path = tmp_path / "payload.bin"
    plain_path.write_bytes(plaintext)

    enc_path = tmp_path / "payload.bin.enc"
    key_bytes = b"test-secret"
    encrypt_file(plain_path, enc_path, secret=key_bytes)

    from doctor import protected_runtime  # noqa: PLC0415

    def failing_fsync(_fd: int) -> None:
        raise OSError(9, "Bad file descriptor")

    monkeypatch.setattr(protected_runtime.os, "fsync", failing_fsync)

    tmp_file = protected_runtime._decrypt_to_tmp(
        enc_path,
        key_bytes,
        name_hint="x",
        suffix=".bin",
    )
    try:
        assert tmp_file.exists()
        assert tmp_file.read_bytes() == plaintext
        tmp_dir = get_doctor_staging_tmp_dir()
        partials = list(tmp_dir.glob("*.partial"))
        assert partials == []
    finally:
        tmp_file.unlink(missing_ok=True)
