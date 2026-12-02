from __future__ import annotations

import hashlib
from pathlib import Path

from pytest import MonkeyPatch

from doctor.pro_install import download_file


class DummyResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._sent = False

    def read(self, _size: int) -> bytes:
        if self._sent:
            return b""
        self._sent = True
        return self._payload

    def __enter__(self) -> "DummyResponse":
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        return None


def test_download_uses_staging(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    comfy_root = tmp_path / "ComfyUI"
    models_dir = comfy_root / "models" / "checkpoints"
    models_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COMFYUI_ROOT", str(comfy_root))
    plugin_root = tmp_path / "ComfyUI-Doctor"
    (plugin_root / "doctor").mkdir(parents=True, exist_ok=True)
    (plugin_root / "web").mkdir(parents=True, exist_ok=True)
    (plugin_root / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("COMFYUI_DOCTOR_ROOT", str(plugin_root))

    payload = b"download-data"
    expected_sha = hashlib.sha256(payload).hexdigest()

    def fake_urlopen(_request, timeout=60):  # noqa: ARG001
        return DummyResponse(payload)

    monkeypatch.setattr("doctor.pro_install.urlopen", fake_urlopen)

    target = models_dir / "model.bin"
    download_file(
        "http://example.com/model.bin",
        target,
        expected_sha256=expected_sha,
        log=lambda _msg: None,
    )

    assert target.exists()
    assert not list(models_dir.glob("*.part"))
