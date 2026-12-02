from __future__ import annotations

from pathlib import Path

from pytest import MonkeyPatch

from doctor.pro_import import ImportProgressTracker, JobState, build_plan


def test_build_plan_skips_hashes_for_preview(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    comfy_root = tmp_path / "ComfyUI"
    model_dir = comfy_root / "models" / "checkpoints"
    input_dir = comfy_root / "input"
    model_dir.mkdir(parents=True, exist_ok=True)
    input_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "model.safetensors").write_bytes(b"model")
    (input_dir / "input.png").write_bytes(b"input")

    monkeypatch.setattr(
        "doctor.pro_import.detect_comfy_root",
        lambda: {"detected": True, "path": str(comfy_root)},
    )
    monkeypatch.setattr("doctor.pro_import.run_preflight", lambda: {"ffmpeg": {"ok": True}})
    monkeypatch.setattr("doctor.pro_import.get_env_fingerprint", lambda: {})
    monkeypatch.setattr(
        "doctor.pro_import.sha256_file",
        lambda _path: (_ for _ in ()).throw(AssertionError("sha256 should not run")),
    )

    package = {
        "lockfile": {
            "artifacts": [
                {
                    "filename": "model.safetensors",
                    "target_dir": "models/checkpoints",
                    "sha256": "deadbeef",
                }
            ],
            "system_deps": [],
        },
        "inputs_manifest": [{"original_name": "input.png", "sha256": "deadbeef"}],
        "models_manifest": [
            {
                "filename": "model.safetensors",
                "target_dir": "models/checkpoints",
                "sha256": "deadbeef",
            }
        ],
        "nodes": [],
        "nodes_files_manifest": [],
        "env": {},
        "meta": {},
        "contents": {},
    }

    result = build_plan(package, verify_hashes=False)
    assert result["plan"]["models"][0]["status"] == "OK"
    assert result["plan"]["inputs"][0]["status"] == "OK"


def test_import_progress_tracker_clamps_percent() -> None:
    job = JobState(job_id="job-1", created_at=0.0)
    tracker = ImportProgressTracker(job, total_bytes=100)
    tracker.start_item("file.bin", 100)
    tracker.update_item(200)
    assert job.current_item_percent == 100
