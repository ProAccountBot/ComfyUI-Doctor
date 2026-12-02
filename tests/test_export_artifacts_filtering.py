from __future__ import annotations

from doctor.analyze import analyze_workflow
from doctor.lockfile import build_lockfile


def test_analyze_filters_catalog_model_entries() -> None:
    workflow = {
        "nodes": [
            {
                "id": 1,
                "type": "CheckpointLoaderSimple",
                "widgets_values": [
                    "unet__lucy-edit-1.1-dev-cui-fp16.safetensors",
                ],
                "properties": {
                    "models": [
                        {"name": "unet__lucy-edit-1.1-dev-cui-fp16.safetensors"},
                        {"name": "wan2.2_ti2v_5B_fp16.safetensors"},
                    ],
                },
            }
        ],
        "links": [],
    }

    report = analyze_workflow(workflow)

    assert report["artifacts"] == ["unet__lucy-edit-1.1-dev-cui-fp16.safetensors"]
    assert "wan2.2_ti2v_5B_fp16.safetensors" not in report["artifacts"]
    assert "nodes[0].widgets_values[0]" in report["artifact_sources"][
        "unet__lucy-edit-1.1-dev-cui-fp16.safetensors"
    ]


def test_build_lockfile_excludes_catalog_models() -> None:
    workflow = {
        "nodes": [
            {
                "id": 1,
                "type": "CheckpointLoaderSimple",
                "widgets_values": [
                    "unet__lucy-edit-1.1-dev-cui-fp16.safetensors",
                ],
                "properties": {
                    "models": [
                        {"name": "unet__lucy-edit-1.1-dev-cui-fp16.safetensors"},
                        {"name": "wan2.2_ti2v_5B_fp16.safetensors"},
                    ],
                },
            }
        ],
        "links": [],
    }

    lockfile = build_lockfile(workflow)
    artifacts = [item["filename"] for item in lockfile["artifacts"]]

    assert artifacts == ["unet__lucy-edit-1.1-dev-cui-fp16.safetensors"]
    assert "wan2.2_ti2v_5B_fp16.safetensors" not in artifacts


def test_input_media_paths_are_preserved() -> None:
    workflow = {
        "nodes": [
            {
                "id": 2,
                "type": "LoadImage",
                "inputs": {"image": "input/example.png"},
                "widgets_values": [],
            }
        ],
        "links": [],
    }

    report = analyze_workflow(workflow)
    assert report["inputs"] == ["example.png"]

    lockfile = build_lockfile(workflow, report)
    inputs_required = [item["filename"] for item in lockfile["inputs_required"]]
    assert inputs_required == ["example.png"]
