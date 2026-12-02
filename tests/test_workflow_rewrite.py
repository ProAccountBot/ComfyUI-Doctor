from __future__ import annotations

from pathlib import Path

from doctor.utils.workflow_paths import rewrite_workflow_paths


def test_rewrite_workflow_paths_windows_and_posix(tmp_path: Path) -> None:
    comfy_root = tmp_path / "ComfyUI"
    workflow = {
        "nodes": [
            {
                "id": 1,
                "inputs": {
                    "model": r"C:\ComfyUI\models\checkpoints\model.safetensors",
                    "image": "/workspace/ComfyUI/input/image.png",
                },
            }
        ]
    }

    rewritten = rewrite_workflow_paths(workflow, comfy_root=comfy_root)

    inputs = rewritten["nodes"][0]["inputs"]
    assert inputs["model"] == "models/checkpoints/model.safetensors"
    assert inputs["image"] == "input/image.png"
