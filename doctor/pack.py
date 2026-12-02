from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Dict
from zipfile import ZIP_DEFLATED, ZipFile

from .analyze import analyze_workflow
from .lockfile import build_lockfile


def _load_registry() -> dict[str, str]:
    registry_path = Path(__file__).parent / "registry" / "node_registry.json"
    if not registry_path.exists():
        return {}
    try:
        return json.loads(registry_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def _install_script(custom_nodes: list[dict[str, Any]]) -> str:
    lines = [
        "Write-Host \"ComfyUI Doctor - Guided Install\"",
        "Write-Host \"1) Copy ComfyUI-Doctor into ComfyUI\\custom_nodes\\ComfyUI-Doctor\"",
        "Write-Host \"2) Ensure git is installed\"",
        "Write-Host \"3) Clone missing custom nodes (if any)\"",
        "",
    ]
    registry = _load_registry()
    for entry in custom_nodes:
        repo = None
        if entry.get("source_kind") == "cnr":
            repo = registry.get(entry.get("cnr_id", ""))
        else:
            repo = registry.get(entry.get("aux_id", ""))
        if repo:
            name = Path(repo).stem
            lines.append(
                f"git clone {repo} custom_nodes\\{name}"
            )
    if len(lines) == 5:
        lines.append("Write-Host \"No registry entries found for custom nodes.\"")
    return "\n".join(lines) + "\n"


def _verify_script() -> str:
    return """
Write-Host "ComfyUI Doctor - Verify Environment"
$ffmpeg = (Get-Command ffmpeg -ErrorAction SilentlyContinue)
if ($ffmpeg) {
    Write-Host "ffmpeg: OK"
} else {
    Write-Host "ffmpeg: MISSING"
}

$manifestPath = Join-Path $PSScriptRoot "..\\lock\\models.manifest.json"
if (-Not (Test-Path $manifestPath)) {
    Write-Host "models.manifest.json not found"
    exit 1
}

$root = Resolve-Path (Join-Path $PSScriptRoot "..\\..")
$modelsRoot = Join-Path $root "models"
$manifest = Get-Content $manifestPath | ConvertFrom-Json
$hasIssues = $false
foreach ($item in $manifest) {
    $target = Join-Path $root $item.target_path
    $filename = [System.IO.Path]::GetFileName($item.target_path)
    $foundPaths = @()
    if (Test-Path $modelsRoot) {
        $foundPaths = Get-ChildItem -Path $modelsRoot -Recurse -File -Filter $filename -ErrorAction SilentlyContinue |
            ForEach-Object { $_.FullName }
    }
    if (Test-Path $target) {
        if ($item.sha256) {
            $hash = (Get-FileHash -Algorithm SHA256 $target).Hash.ToLower()
            if ($hash -ne $item.sha256.ToLower()) {
                Write-Host "CORRUPTED/DIFFERENT FILE: $($item.target_path)"
                $hasIssues = $true
            } else {
                Write-Host "OK: $($item.target_path)"
            }
        } else {
            Write-Host "OK: $($item.target_path)"
        }
        if ($foundPaths.Count -gt 1) {
            Write-Host "DUPLICATE: $filename"
            $foundPaths | ForEach-Object { Write-Host "  - $_" }
            $hasIssues = $true
        }
    } else {
        if ($foundPaths.Count -gt 1) {
            Write-Host "DUPLICATE: $filename"
            $foundPaths | ForEach-Object { Write-Host "  - $_" }
            $hasIssues = $true
        } elseif ($foundPaths.Count -eq 1) {
            Write-Host "WRONG_PLACE: Found at $($foundPaths[0])"
            Write-Host "Move to: $target"
            $hasIssues = $true
        } else {
            if ($item.url) {
                Write-Host "MISSING (run download_models.py): $($item.target_path)"
            } else {
                Write-Host "MISSING: $($item.target_path)"
            }
            $hasIssues = $true
        }
    }
}
if ($hasIssues) {
    exit 1
}
""".lstrip()


def _download_script() -> str:
    return """
import hashlib
import json
import sys
from pathlib import Path

import requests

root = Path(__file__).resolve().parent.parent
manifest_path = root / "lock" / "models.manifest.json"
if not manifest_path.exists():
    print("models.manifest.json not found")
    sys.exit(1)

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(8 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
for item in manifest:
    url = item.get("url")
    if not url:
        continue
    target_path = root / item["target_path"]
    target_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {url} -> {target_path}")
    with requests.get(url, stream=True, timeout=60) as response:
        response.raise_for_status()
        with target_path.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    handle.write(chunk)
    print(f"Saved {target_path}")
    expected_hash = item.get("sha256")
    if expected_hash:
        actual_hash = sha256_file(target_path)
        if actual_hash.lower() != expected_hash.lower():
            print("ERROR: SHA256 mismatch after download", file=sys.stderr)
            print(f"Expected: {expected_hash}", file=sys.stderr)
            print(f"Actual:   {actual_hash}", file=sys.stderr)
            sys.exit(2)
""".lstrip()


def _pack_readme(issues: list[dict[str, Any]] | None = None) -> str:
    lines = [
        "ComfyUI Doctor Repro Pack",
        "",
        "1) Guided install (nodes)",
        "   powershell -ExecutionPolicy Bypass -File scripts\\install.ps1",
        "",
        "2) Download models",
        "   python scripts\\download_models.py",
        "",
        "3) Verify environment",
        "   powershell -ExecutionPolicy Bypass -File scripts\\verify.ps1",
        "",
        "Verification",
        "- Use scripts\\verify.ps1 to check for missing models and SHA256 mismatches.",
        "- If sha256 mismatch is reported, re-download the model or verify the source.",
        "",
        "Inputs",
        "- Place required inputs in ComfyUI\\input\\ (for example MAIN.mp4).",
        "",
    ]
    mismatch = []
    for issue in issues or []:
        if issue.get("code") == "FILENAME_MISMATCH":
            mismatch.append(issue.get("detail") or "Filename mismatch detected.")
    if mismatch:
        lines.append("Known issues")
        for detail in mismatch:
            lines.append(f"- {detail}")
        lines.append("")
    return "\n".join(lines)


def build_pack(workflow: Dict[str, Any]) -> bytes:
    report = analyze_workflow(workflow)
    lockfile = build_lockfile(workflow, report)

    models_manifest = []
    for artifact in lockfile.get("artifacts", []):
        target_path = f"{artifact['target_dir']}/{artifact['filename']}"
        models_manifest.append(
            {
                "url": artifact.get("url"),
                "target_path": target_path,
                "sha256": artifact.get("sha256"),
            }
        )

    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as zip_file:
        zip_file.writestr("repro-pack/workflows/workflow.json", json.dumps(workflow, indent=2))
        zip_file.writestr("repro-pack/lock/comfy.lock.json", json.dumps(lockfile, indent=2))
        zip_file.writestr("repro-pack/lock/models.manifest.json", json.dumps(models_manifest, indent=2))
        zip_file.writestr("repro-pack/inputs/PUT_INPUTS_HERE.txt", "Place input files here.\n")
        zip_file.writestr("repro-pack/scripts/install.ps1", _install_script(lockfile.get("custom_nodes", [])))
        zip_file.writestr("repro-pack/scripts/verify.ps1", _verify_script())
        zip_file.writestr("repro-pack/scripts/download_models.py", _download_script())
        zip_file.writestr("repro-pack/README.md", _pack_readme(lockfile.get("issues", [])))

    return buffer.getvalue()
