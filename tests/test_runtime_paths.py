from __future__ import annotations

from pathlib import Path

from pytest import MonkeyPatch

from doctor.utils.runtime_paths import (
    ensure_runtime_dirs,
    get_doctor_cache_dir,
    get_doctor_staging_root,
    mkdtemp_in_staging,
    mkstemp_in_staging,
)


def _make_plugin_root(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    plugin_root = tmp_path / "ComfyUI-Doctor"
    (plugin_root / "doctor").mkdir(parents=True, exist_ok=True)
    (plugin_root / "web").mkdir(parents=True, exist_ok=True)
    (plugin_root / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("COMFYUI_DOCTOR_ROOT", str(plugin_root))
    return plugin_root


def test_runtime_dirs_within_plugin_root(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    plugin_root = _make_plugin_root(tmp_path, monkeypatch)

    ensure_runtime_dirs()
    cache_dir = get_doctor_cache_dir()
    staging_root = get_doctor_staging_root()

    assert cache_dir.is_dir()
    assert staging_root.is_dir()
    assert cache_dir.is_relative_to(plugin_root)
    assert staging_root.is_relative_to(plugin_root)

    temp_dir = mkdtemp_in_staging(prefix="test-")
    temp_file = mkstemp_in_staging(prefix="test-", suffix=".tmp")

    assert temp_dir.is_relative_to(plugin_root)
    assert temp_file.is_relative_to(plugin_root)
